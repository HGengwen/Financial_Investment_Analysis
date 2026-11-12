"""PDF 提取缓存层单元测试（tools/common/pdf_extract_core/cache.py）。

覆盖指纹等价性与敏感性、元数据往返、命中判定各分支、并发锁与全局索引。
不接触网络与真实 PDF 内容（sha256 只对字节流计算）。

运行方式：
    python -m pytest tests/common/test_pdf_cache.py -v
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

# 将项目根目录加入 sys.path（动态计算，兼容跨平台）
_PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from tools.common.pdf_extract_core import cache  # noqa: E402
from tools.common.pdf_extract_core.config import Settings  # noqa: E402

_SHA = "a" * 64


@pytest.fixture(autouse=True)
def _isolate_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """把索引与锁目录隔离到临时目录。

    Args:
        tmp_path: 临时目录。
        monkeypatch: pytest 补丁夹具。
    """
    monkeypatch.setenv("PDF_EXTRACT_CACHE_ROOT", str(tmp_path / "cache_root"))
    monkeypatch.setenv("PDF_EXTRACT_LOCK_DIR", str(tmp_path / "locks"))


def _canonical(
    sha: str = _SHA,
    engine: str = "local",
    page_scope: str = "full",
    threshold: float = 0.3,
) -> dict:
    """构造一份缓存键字段。

    Args:
        sha: 源文件摘要。
        engine: 实引擎。
        page_scope: 规范化页范围。
        threshold: 空文本页阈值。

    Returns:
        canonical 字典。
    """
    return {
        "v": cache.CACHE_KEY_VERSION,
        "source_sha256": sha,
        "page_scope": page_scope,
        "engine": engine,
        "model_version": "vlm",
        "language": "ch",
        "enable_table": True,
        "enable_formula": True,
        "allow_chunking": True,
        "allow_reparse": True,
        "max_reparse_pages": 5,
        "empty_ratio_threshold": threshold,
        "col_consistency_threshold": 0.8,
    }


def _fingerprint(canonical: dict) -> str:
    """按实现约定计算指纹。

    Args:
        canonical: 缓存键字段。

    Returns:
        摘要串。
    """
    payload = json.dumps(canonical, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _write_package(
    target: Path,
    *,
    canonical: dict,
    status: str = "ok",
    need_json: bool = True,
    only_markdown: bool = False,
) -> dict:
    """在目标目录写入一套产物与元数据。

    Args:
        target: 产物目录。
        canonical: 缓存键字段。
        status: 元数据状态。
        need_json: 是否写结构化 JSON。
        only_markdown: 仅写正文（用于完整性失败用例）。

    Returns:
        元数据字典。
    """
    target.mkdir(parents=True, exist_ok=True)
    (target / "report.md").write_text("# 标题\n", encoding="utf-8")
    (target / "quality_report.md").write_text(
        "\n".join(f"## {index}. 章节" for index in range(1, 10)), encoding="utf-8"
    )
    artifacts = {"markdown": "report.md", "quality_report": "quality_report.md"}
    if need_json and not only_markdown:
        (target / "content_list.json").write_text('[{"page": 0}]', encoding="utf-8")
        (target / "document.json").write_text('{"blocks": []}', encoding="utf-8")
        artifacts["content_list"] = "content_list.json"
        artifacts["document_json"] = "document.json"
    context = {
        "fingerprint": _fingerprint(canonical),
        "canonical": canonical,
        "source": {
            "path": "f:/tmp/report.pdf",
            "name": "report.pdf",
            "business_key": "601899_2025_annual",
            "size_bytes": 10,
            "mtime_ns": 1,
            "sha256": canonical["source_sha256"],
            "page_count": 3,
        },
        "page_scope": canonical["page_scope"],
        "pages": None,
    }
    meta = cache.build_meta(
        context=context,
        status=status,
        degraded=status == "degraded",
        degraded_reason="云端不可用" if status == "degraded" else None,
        result_stats={
            "pdf_type": "text_based",
            "task_id": "task-1",
            "duration_ms": 12,
            "table_count": 1,
            "invalid_tables": 0,
            "review_pages": [],
            "garbled_pages": [],
        },
        artifacts=artifacts,
        page_count=3,
    )
    cache.write_meta(target, meta)
    return meta


def test_normalize_pages_equivalent_forms() -> None:
    """0 基列表与 1 基区间规范化后应完全一致。"""
    assert cache.normalize_pages(list(range(177, 212))) == "pages:178-212"
    assert cache.normalize_pages([0, 1, 2, 5, 9, 10]) == "pages:1-3,6,10-11"
    assert cache.normalize_pages([10, 0, 5, 2, 9, 1]) == "pages:1-3,6,10-11"
    assert cache.normalize_pages(None) == "full"
    assert cache.normalize_pages([]) == "full"


def test_fingerprint_stable_and_page_scope_sensitive(tmp_path: Path) -> None:
    """同源同参指纹稳定；页范围变化指纹随变。"""
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF-1.4 dummy")
    settings = Settings(engine="local")

    first = cache.build_fingerprint(pdf, settings, None)
    second = cache.build_fingerprint(pdf, settings, None)
    sampled = cache.build_fingerprint(pdf, settings, [0, 1])

    assert first["fingerprint"] == second["fingerprint"]
    assert first["fingerprint"] != sampled["fingerprint"]
    assert first["page_scope"] == "full"
    assert sampled["page_scope"] == "pages:1-2"
    assert first["source"]["sha256"] == cache.file_sha256(pdf)
    assert first["source"]["business_key"] is None


def test_fingerprint_sensitive_to_params(tmp_path: Path) -> None:
    """引擎与阈值变化必须改变指纹。"""
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF-1.4 dummy")

    base = cache.build_fingerprint(pdf, Settings(engine="local"), None)
    other_engine = cache.build_fingerprint(pdf, Settings(engine="mineru"), None)
    other_threshold = cache.build_fingerprint(
        pdf, Settings(engine="local").with_overrides(empty_ratio_threshold=0.5), None
    )

    assert base["canonical"]["engine"] == "local"
    assert other_engine["canonical"]["engine"] == "mineru"
    assert len(
        {base["fingerprint"], other_engine["fingerprint"], other_threshold["fingerprint"]}
    ) == 3


def test_resolve_target_dir_uses_fingerprint_prefix(tmp_path: Path) -> None:
    """目录名为 ``{stem}__{fingerprint[:12]}``。"""
    fingerprint = "0123456789abcdef"
    target = cache.resolve_target_dir(tmp_path, "601899_2025_annual", fingerprint, "full")

    assert target == tmp_path / "601899_2025_annual__0123456789ab"


def test_meta_roundtrip_and_request_fields(tmp_path: Path) -> None:
    """元数据可原样读回，request.page_scope 与业务键落盘。"""
    target = tmp_path / "pkg"
    canonical = _canonical(page_scope="pages:178-212")
    meta = _write_package(target, canonical=canonical)

    loaded = cache.read_meta(target)

    assert loaded == meta
    assert loaded["request"]["page_scope"] == "pages:178-212"
    assert loaded["source"]["business_key"] == "601899_2025_annual"
    assert loaded["schema_version"] == cache.SCHEMA_VERSION


def test_check_hit_ok(tmp_path: Path) -> None:
    """产物齐备且元数据匹配时命中。"""
    target = tmp_path / "pkg"
    canonical = _canonical()
    _write_package(target, canonical=canonical)

    hit, reason = cache.check_hit(target, _fingerprint(canonical), canonical, True)

    assert (hit, reason) == (True, "hit")


def test_check_hit_no_meta(tmp_path: Path) -> None:
    """缺元数据即 miss(no_meta)。"""
    canonical = _canonical()
    hit, reason = cache.check_hit(tmp_path / "missing", _fingerprint(canonical), canonical, True)

    assert (hit, reason) == (False, "no_meta")


def test_check_hit_param_drift_and_source_changed(tmp_path: Path) -> None:
    """同源不同参 → param_drift；同参不同源 → source_changed。"""
    target = tmp_path / "pkg"
    stored = _canonical()
    _write_package(target, canonical=stored)

    drifted = _canonical(threshold=0.5)
    hit_drift, reason_drift = cache.check_hit(target, _fingerprint(drifted), drifted, True)

    changed = _canonical(sha="b" * 64)
    hit_source, reason_source = cache.check_hit(target, _fingerprint(changed), changed, True)

    assert (hit_drift, reason_drift) == (False, "param_drift")
    assert (hit_source, reason_source) == (False, "source_changed")

    both = _canonical(sha="c" * 64, threshold=0.5)
    hit_both, reason_both = cache.check_hit(target, _fingerprint(both), both, True)

    assert (hit_both, reason_both) == (False, "param_drift"), "参数与源同时变化时按 §4.2 顺序先报 param_drift"


def test_check_hit_artifact_broken(tmp_path: Path) -> None:
    """要求结构化 JSON 但产物缺失 → artifact_broken。"""
    target = tmp_path / "pkg"
    canonical = _canonical()
    _write_package(target, canonical=canonical, need_json=False)

    hit, reason = cache.check_hit(target, _fingerprint(canonical), canonical, True)

    assert (hit, reason) == (False, "artifact_broken")


def test_check_hit_artifact_modified(tmp_path: Path) -> None:
    """产物 mtime 晚于 created_at → artifact_modified。"""
    target = tmp_path / "pkg"
    canonical = _canonical()
    _write_package(target, canonical=canonical)
    later = time.time() + 3600
    os.utime(target / "report.md", (later, later))

    hit, reason = cache.check_hit(target, _fingerprint(canonical), canonical, True)

    assert (hit, reason) == (False, "artifact_modified")


def test_check_hit_degraded_only_for_local(tmp_path: Path) -> None:
    """degraded 产物仅本地请求可命中，云端请求一律 miss(status)。"""
    target = tmp_path / "pkg"
    canonical = _canonical(engine="local")
    _write_package(target, canonical=canonical, status="degraded")

    hit_local, reason_local = cache.check_hit(target, _fingerprint(canonical), canonical, True)

    cloud = _canonical(engine="mineru")
    hit_cloud, reason_cloud = cache.check_hit(target, _fingerprint(cloud), cloud, True)

    assert (hit_local, reason_local) == (True, "hit")
    assert (hit_cloud, reason_cloud) == (False, "status")


def test_check_hit_ttl_expired(tmp_path: Path) -> None:
    """TTL 超期判 miss(expired)。"""
    target = tmp_path / "pkg"
    canonical = _canonical()
    meta = _write_package(target, canonical=canonical)
    meta["created_at"] = "2020-01-01T00:00:00+08:00"
    cache.write_meta(target, meta)

    hit, reason = cache.check_hit(
        target, _fingerprint(canonical), canonical, True, ttl_days=1
    )

    assert (hit, reason) == (False, "expired")


def test_acquire_lock_is_exclusive(tmp_path: Path) -> None:
    """同键锁互斥：持锁期间第二个调用超时抛 CacheLocked。"""
    key = "pdf_extract_lock_test"
    holder_ready = threading.Event()
    entered: list[str] = []

    def holder() -> None:
        """先取锁并占用 0.6 秒。"""
        with cache.acquire_lock(key, 5):
            holder_ready.set()
            time.sleep(0.6)

    thread = threading.Thread(target=holder)
    thread.start()
    assert holder_ready.wait(2)

    with pytest.raises(cache.CacheLocked):
        with cache.acquire_lock(key, 0.2):
            entered.append("unexpected")
    thread.join()

    assert entered == []


def test_upsert_index_writes_entry(tmp_path: Path) -> None:
    """索引按 fingerprint 归并写入，可重复更新。"""
    cache.upsert_index({"fingerprint": "abc", "target_dir": "f:/out", "status": "ok"})
    cache.upsert_index({"fingerprint": "abc", "target_dir": "f:/out2", "status": "ok"})

    index = json.loads(cache.extract_index_path().read_text(encoding="utf-8"))

    assert list(index) == ["abc"]
    assert index["abc"]["target_dir"] == "f:/out2"
    assert "updated_at" in index["abc"]


def test_resolve_business_key_from_download_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """下载索引可反查业务键，未登记则返回 None。"""
    pdf = tmp_path / "1212345678.pdf"
    pdf.write_bytes(b"%PDF-1.4 dummy")
    monkeypatch.setenv("PDF_EXTRACT_CACHE_ROOT", str(tmp_path / "cache_root"))
    index_path = cache.download_index_path()
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(
        json.dumps({"601899|2025|annual": {"path": str(pdf)}}), encoding="utf-8"
    )

    assert cache.resolve_business_key(pdf) == "601899_2025_annual"
    assert cache.resolve_business_key(tmp_path / "other.pdf") is None


def test_hit_rejects_schema_mismatch(tmp_path: Path) -> None:
    """schema_version 与实现常量不等 → miss(schema_mismatch)。"""
    target = tmp_path / "pkg"
    canonical = _canonical()
    meta = _write_package(target, canonical=canonical)
    meta["schema_version"] = cache.SCHEMA_VERSION + 1
    cache.write_meta(target, meta)

    hit, reason = cache.check_hit(target, _fingerprint(canonical), canonical, True)

    assert (hit, reason) == (False, "schema_mismatch")


def test_ignores_unfingerprinted_dir(tmp_path: Path) -> None:
    """仅有旧布局 ``{stem}`` 目录（无指纹、无 meta）时视为 no_meta。"""
    legacy = tmp_path / "601899_2025_annual"
    legacy.mkdir()
    (legacy / "601899_2025_annual.md").write_text("# 旧产物\n", encoding="utf-8")

    canonical = _canonical()
    hit, reason = cache.check_hit(legacy, _fingerprint(canonical), canonical, True)

    assert (hit, reason) == (False, "no_meta")
