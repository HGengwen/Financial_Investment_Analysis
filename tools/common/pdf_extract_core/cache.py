"""PDF 提取缓存层：指纹、元数据、命中判定、全局索引与并发锁。

设计依据 ``docs/dev_docs/PDF下载与提取统一缓存管理方案.md``（v8）：

- 产物即缓存：``reports/pdf/{stem}__{fingerprint[:12]}/`` 目录本身就是缓存体；
- 元数据是唯一事实来源：同目录 ``extract_meta.json`` 为准，全局索引
  ``data/pdf/extract_index.json`` 只是可重建的加速表；
- 本模块只依赖标准库（``hashlib`` / ``json`` / ``os`` / ``time`` / ``pathlib``），
  不导入任何引擎，保证 ``--cache-status`` 在断网环境可用。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from .config import Settings

#: 仓库根目录：本文件位于 tools/common/pdf_extract_core/cache.py
REPO_ROOT: Path = Path(__file__).resolve().parents[3]

#: 元数据文件名（与产物同目录）
META_NAME: str = "extract_meta.json"

#: 元数据结构版本：读取时与实现常量不等即 miss(schema_mismatch)
SCHEMA_VERSION: int = 1

#: 缓存键版本：参与指纹的字段集合变化时 +1，旧产物自然失效
CACHE_KEY_VERSION: int = 1

#: 工具版本：代码行为变化时递增
TOOL_VERSION: str = "pdf_extract/2.0"

#: 质量报告章节数（产物完整性校验用）
QUALITY_SECTION_COUNT: int = 9

#: 锁文件轮询间隔（秒）
_LOCK_POLL_INTERVAL: float = 0.2


class CacheMiss(Exception):
    """``--cache-only`` 未命中。

    Attributes:
        reason: 未命中原因（``no_meta`` / ``param_drift`` 等）。
        cache: 可直接回填 JSON 的 ``cache`` 对象。
    """

    def __init__(self, reason: str, cache: dict[str, Any] | None = None) -> None:
        """初始化未命中异常。

        Args:
            reason: 未命中原因。
            cache: ``cache`` 对象（可选）。
        """
        super().__init__(f"缓存未命中: {reason}")
        self.reason = reason
        self.cache = cache or {}


class CacheLocked(Exception):
    """同 fingerprint 的提取锁在超时内未取得。"""

    def __init__(self, message: str, cache: dict[str, Any] | None = None) -> None:
        """初始化锁超时异常。

        Args:
            message: 提示信息。
            cache: ``cache`` 对象（可选）。
        """
        super().__init__(message)
        self.cache = cache or {}


# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------
def cache_root() -> Path:
    """返回全局缓存根目录（``data/pdf``）。

    可用环境变量 ``PDF_EXTRACT_CACHE_ROOT`` 覆盖，便于测试隔离。

    Returns:
        缓存根目录。
    """
    override = os.getenv("PDF_EXTRACT_CACHE_ROOT")
    root = Path(override) if override else REPO_ROOT / "data" / "pdf"
    return root if root.is_absolute() else (REPO_ROOT / root).resolve()


def extract_index_path() -> Path:
    """返回提取索引文件路径。"""
    return cache_root() / "extract_index.json"


def download_index_path() -> Path:
    """返回下载索引文件路径。"""
    return cache_root() / "download_index.json"


def lock_dir() -> Path:
    """返回锁文件目录（``data/.locks``）。

    可用环境变量 ``PDF_EXTRACT_LOCK_DIR`` 覆盖，便于测试隔离。

    Returns:
        锁目录。
    """
    override = os.getenv("PDF_EXTRACT_LOCK_DIR")
    root = Path(override) if override else REPO_ROOT / "data" / ".locks"
    return root if root.is_absolute() else (REPO_ROOT / root).resolve()


def resolve_target_dir(
    base: Path, stem: str, fingerprint: str, page_scope: str | None = None
) -> Path:
    """计算产物目录：``{base}/{stem}__{fingerprint[:12]}``。

    全量与默认参数同样带指纹，不存在"默认参数省略指纹"的特例。

    Args:
        base: 输出根目录（默认 ``reports/pdf``）。
        stem: 业务键或文件名（不含扩展名）。
        fingerprint: 缓存指纹。
        page_scope: 页范围串，仅用于日志/调试，不参与目录名。

    Returns:
        产物目录路径。
    """
    del page_scope  # 目录名只由 stem + 指纹决定
    return Path(base) / f"{stem}__{fingerprint[:12]}"


def locate_meta(target_dir: Path) -> Path:
    """返回产物目录下的元数据文件路径（不判断是否存在）。

    Args:
        target_dir: 产物目录。

    Returns:
        ``extract_meta.json`` 路径。
    """
    return Path(target_dir) / META_NAME


# ---------------------------------------------------------------------------
# 指纹
# ---------------------------------------------------------------------------
def file_sha256(pdf_path: Path, chunk_size: int = 1 << 20) -> str:
    """计算文件 SHA256。

    Args:
        pdf_path: 文件路径。
        chunk_size: 分块大小（字节）。

    Returns:
        64 位十六进制摘要。

    Raises:
        OSError: 文件不可读。
    """
    digest = hashlib.sha256()
    with open(pdf_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_pages(pages: list[int] | None) -> str:
    """把 0 基页码列表规范化为 ``full`` 或 ``pages:1-3,5``。

    排序去重并合并连续区间，保证 ``--pages 177-211`` 与
    ``--page-range 178-212`` 得到同一字符串（区间按 1 基展示）。

    Args:
        pages: 0 基页码列表，``None`` 或空列表表示全部页。

    Returns:
        规范化页范围串。
    """
    if not pages:
        return "full"
    ordered = sorted({int(page) for page in pages})
    ranges: list[str] = []
    start = prev = ordered[0]
    for page in ordered[1:]:
        if page == prev + 1:
            prev = page
            continue
        ranges.append(_format_range(start, prev))
        start = prev = page
    ranges.append(_format_range(start, prev))
    return "pages:" + ",".join(ranges)


def _format_range(start: int, end: int) -> str:
    """把 0 基闭区间格式化为 1 基展示串。

    Args:
        start: 起始页（0 基）。
        end: 结束页（0 基，含）。

    Returns:
        ``"3"`` 或 ``"1-3"``。
    """
    if start == end:
        return str(start + 1)
    return f"{start + 1}-{end + 1}"


def _resolve_engine(settings: Settings) -> str:
    """解析实际使用的引擎（``auto`` 解析为 ``mineru`` / ``local``）。

    显式指定云端但缺 Key 等前置条件不满足时，退回配置值本身，
    以便 ``--cache-status`` 仍能给出指纹而不抛错。

    Args:
        settings: 运行配置。

    Returns:
        ``mineru`` 或 ``local``。
    """
    from .router import decide  # noqa: PLC0415  延迟导入，保持模块轻量

    try:
        return decide(settings).engine
    except Exception:  # noqa: BLE001  前置条件不满足时不阻断纯查询
        return settings.engine.lower()


def build_fingerprint(
    pdf_path: Path, settings: Settings, pages: list[int] | None
) -> dict[str, Any]:
    """计算缓存指纹与来源事实。

    Args:
        pdf_path: 源 PDF 路径。
        settings: 运行配置。
        pages: 0 基页码列表或 ``None``。

    Returns:
        ``{"fingerprint", "canonical", "source", "page_scope"}``。

    Raises:
        OSError: PDF 不可读（含 sha256 计算失败）。
    """
    pdf_path = Path(pdf_path)
    stat = pdf_path.stat()
    source_sha256 = file_sha256(pdf_path)
    page_scope = normalize_pages(pages)
    canonical: dict[str, Any] = {
        "v": CACHE_KEY_VERSION,
        "source_sha256": source_sha256,
        "page_scope": page_scope,
        "engine": _resolve_engine(settings),
        "model_version": settings.resolved_model_version,
        "language": settings.language,
        "enable_table": bool(settings.enable_table),
        "enable_formula": bool(settings.enable_formula),
        "allow_chunking": bool(settings.allow_chunking),
        "allow_reparse": bool(settings.allow_reparse),
        "max_reparse_pages": int(settings.max_reparse_pages),
        "empty_ratio_threshold": float(settings.empty_ratio_threshold),
        "col_consistency_threshold": float(settings.col_consistency_threshold),
    }
    payload = json.dumps(canonical, sort_keys=True, ensure_ascii=False)
    fingerprint = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    source = {
        "path": _display_path(pdf_path),
        "name": pdf_path.name,
        "business_key": None,
        "size_bytes": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "sha256": source_sha256,
        "page_count": None,
    }
    return {
        "fingerprint": fingerprint,
        "canonical": canonical,
        "source": source,
        "page_scope": page_scope,
    }


def resolve_business_key(pdf_path: Path) -> str | None:
    """由下载索引反查业务键 ``{code}_{year}_{report_type}``。

    索引缺失、路径不匹配或键格式异常时返回 ``None``（视为无业务键）。

    Args:
        pdf_path: 源 PDF 路径。

    Returns:
        业务键或 ``None``。
    """
    index = _read_json(download_index_path())
    if not isinstance(index, dict):
        return None
    target = _normalize_path(pdf_path)
    for key, entry in index.items():
        if not isinstance(entry, dict):
            continue
        if _normalize_path(entry.get("path")) != target:
            continue
        parts = str(key).split("|")
        if len(parts) != 3 or not all(parts):
            return None
        return "_".join(parts)
    return None


# ---------------------------------------------------------------------------
# 元数据读写
# ---------------------------------------------------------------------------
def build_meta(
    *,
    context: dict[str, Any],
    status: str,
    degraded: bool,
    degraded_reason: str | None,
    result_stats: dict[str, Any],
    artifacts: dict[str, str],
    page_count: int | None = None,
) -> dict[str, Any]:
    """组装 ``extract_meta.json`` 内容。

    Args:
        context: ``build_fingerprint`` 的返回值（含 canonical/source）。
        status: ``ok`` / ``degraded`` / ``failed``。
        degraded: 是否降级。
        degraded_reason: 降级原因。
        result_stats: 提取结果统计（task_id/duration_ms/...）。
        artifacts: 产物文件名映射（相对产物目录）。
        page_count: 源 PDF 页数。

    Returns:
        元数据字典。
    """
    source = dict(context.get("source") or {})
    if page_count:
        source["page_count"] = int(page_count)
    canonical = context.get("canonical") or {}
    request = {
        "page_scope": canonical.get("page_scope"),
        "pages": context.get("pages"),
        "engine": canonical.get("engine"),
        "model_version": canonical.get("model_version"),
        "language": canonical.get("language"),
        "enable_table": canonical.get("enable_table"),
        "enable_formula": canonical.get("enable_formula"),
        "allow_chunking": canonical.get("allow_chunking"),
        "allow_reparse": canonical.get("allow_reparse"),
        "max_reparse_pages": canonical.get("max_reparse_pages"),
        "empty_ratio_threshold": canonical.get("empty_ratio_threshold"),
        "col_consistency_threshold": canonical.get("col_consistency_threshold"),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "status": status,
        "degraded": bool(degraded),
        "degraded_reason": degraded_reason or None,
        "fingerprint": context.get("fingerprint"),
        "source": source,
        "request": request,
        "result": dict(result_stats),
        "artifacts": dict(artifacts),
        "tool_version": TOOL_VERSION,
    }


def read_meta(target_dir: Path) -> dict[str, Any] | None:
    """读取产物目录下的元数据。

    Args:
        target_dir: 产物目录。

    Returns:
        元数据字典；文件缺失或非法时返回 ``None``。
    """
    path = locate_meta(target_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_meta(target_dir: Path, meta: dict[str, Any]) -> None:
    """原子写元数据（``.tmp`` → ``os.replace``）。

    Args:
        target_dir: 产物目录。
        meta: 元数据字典。
    """
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    path = locate_meta(target_dir)
    _atomic_write_text(path, json.dumps(meta, ensure_ascii=False, indent=2) + "\n")


# ---------------------------------------------------------------------------
# 命中判定
# ---------------------------------------------------------------------------
_REQUEST_KEYS = (
    "page_scope",
    "engine",
    "model_version",
    "language",
    "enable_table",
    "enable_formula",
    "allow_chunking",
    "allow_reparse",
    "max_reparse_pages",
    "empty_ratio_threshold",
    "col_consistency_threshold",
)


def _request_drift(meta: dict[str, Any], canonical: dict[str, Any]) -> bool:
    """判断元数据记录的请求参数是否与当前请求不一致。

    Args:
        meta: 产物元数据。
        canonical: 当前请求的缓存键字段。

    Returns:
        任一请求参数不一致（或 ``request`` 缺失）返回 ``True``。
    """
    request = meta.get("request")
    if not isinstance(request, dict):
        return True
    return any(request.get(key) != canonical.get(key) for key in _REQUEST_KEYS)


def check_hit(
    target_dir: Path,
    fingerprint: str,
    canonical: dict[str, Any],
    need_json: bool,
    *,
    ttl_days: int = 0,
) -> tuple[bool, str]:
    """判定产物是否可复用。

    Args:
        target_dir: 产物目录。
        fingerprint: 当前请求的指纹。
        canonical: 当前请求的缓存键字段。
        need_json: 是否要求 ``content_list.json`` / ``document.json``。
        ttl_days: 按时间失效天数，``0`` 表示不按时间失效。

    Returns:
        ``(是否命中, 原因)``；原因为 ``hit`` 或 miss 原因。
    """
    meta = read_meta(target_dir)
    if meta is None:
        return False, "no_meta"
    if int(meta.get("schema_version", -1)) != SCHEMA_VERSION:
        return False, "schema_mismatch"
    status = str(meta.get("status") or "")
    if status != "ok" and not _degraded_acceptable(meta, canonical):
        return False, "status"
    if meta.get("fingerprint") != fingerprint:
        # 方案 §4.2 判定顺序：先判请求参数漂移，再判源文件变化
        if _request_drift(meta, canonical):
            return False, "param_drift"
        if (meta.get("source") or {}).get("sha256") != canonical.get("source_sha256"):
            return False, "source_changed"
        return False, "param_drift"
    if ttl_days > 0 and _is_expired(meta.get("created_at"), ttl_days):
        return False, "expired"
    if not artifacts_ok(target_dir, meta, need_json):
        return False, "artifact_broken"
    if artifacts_modified(target_dir, meta):
        return False, "artifact_modified"
    return True, "hit"


def artifacts_ok(target_dir: Path, meta: dict[str, Any], need_json: bool) -> bool:
    """校验产物完整性。

    Args:
        target_dir: 产物目录。
        meta: 元数据字典。
        need_json: 是否要求结构化 JSON。

    Returns:
        完整性通过返回 ``True``。
    """
    target_dir = Path(target_dir)
    artifacts = meta.get("artifacts") or {}

    markdown = artifacts.get("markdown")
    if not markdown or not _non_empty(target_dir / markdown):
        return False

    report = artifacts.get("quality_report")
    if not report:
        return False
    report_path = target_dir / report
    if not _non_empty(report_path):
        return False
    try:
        text = report_path.read_text(encoding="utf-8")
    except OSError:
        return False
    for index in range(1, QUALITY_SECTION_COUNT + 1):
        if f"## {index}." not in text:
            return False

    if need_json:
        for name in ("content_list", "document_json"):
            filename = artifacts.get(name)
            if not filename or not _json_ok(target_dir / filename):
                return False
    return True


def artifacts_modified(target_dir: Path, meta: dict[str, Any]) -> bool:
    """判断产物是否在元数据生成之后被手工改动。

    Args:
        target_dir: 产物目录。
        meta: 元数据字典。

    Returns:
        任一产物 ``mtime`` 晚于 ``created_at``（留 1 s 容差）返回 ``True``。
    """
    created = _parse_iso(meta.get("created_at"))
    if created is None:
        return False
    tolerance = created.timestamp() + 1.0
    artifacts = meta.get("artifacts") or {}
    for filename in artifacts.values():
        if not filename:
            continue
        path = Path(target_dir) / filename
        try:
            if path.stat().st_mtime > tolerance:
                return True
        except OSError:
            continue
    return False


def _degraded_acceptable(meta: dict[str, Any], canonical: dict[str, Any]) -> bool:
    """判断 ``degraded`` 产物能否命中当前请求（仅本地↔本地）。

    Args:
        meta: 元数据字典。
        canonical: 当前请求缓存键。

    Returns:
        允许命中返回 ``True``。
    """
    if str(meta.get("status")) != "degraded":
        return False
    meta_engine = (meta.get("request") or {}).get("engine")
    return meta_engine == "local" and canonical.get("engine") == "local"


def _is_expired(created_at: Any, ttl_days: int) -> bool:
    """判断元数据是否超过 TTL。

    Args:
        created_at: ISO 时间串。
        ttl_days: 天数。

    Returns:
        超期返回 ``True``。
    """
    created = _parse_iso(created_at)
    if created is None:
        return False
    return datetime.now(timezone.utc) - created > timedelta(days=ttl_days)


def _parse_iso(value: Any) -> datetime | None:
    """解析 ISO 时间串（兼容无时区与带时区）。

    Args:
        value: 时间串。

    Returns:
        UTC ``datetime``；解析失败返回 ``None``。
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _non_empty(path: Path) -> bool:
    """判断文件存在且体积大于 0。

    Args:
        path: 文件路径。

    Returns:
        存在且非空返回 ``True``。
    """
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _json_ok(path: Path) -> bool:
    """判断 JSON 文件可解析且非空。

    Args:
        path: 文件路径。

    Returns:
        合法且非空返回 ``True``。
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(data)


# ---------------------------------------------------------------------------
# 全局索引
# ---------------------------------------------------------------------------
def upsert_index(entry: dict[str, Any], root: Path | None = None) -> None:
    """写入/更新提取索引（``data/pdf/extract_index.json``）。

    索引只是可重建的加速表，写入失败不应影响主流程。

    Args:
        entry: 索引条目，需含 ``fingerprint``。
        root: 覆盖索引所在目录（默认 ``cache_root()``）。
    """
    fingerprint = entry.get("fingerprint")
    if not fingerprint:
        return
    path = (Path(root) / "extract_index.json") if root else extract_index_path()
    index = _read_json(path)
    if not isinstance(index, dict):
        index = {}
    record = {key: value for key, value in entry.items() if key != "fingerprint"}
    record["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    index[str(fingerprint)] = record
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(path, json.dumps(index, ensure_ascii=False, indent=2) + "\n")
    except OSError:
        # 加速表写失败不影响正确性：下次 read_meta 仍可判定
        return


# ---------------------------------------------------------------------------
# 并发锁
# ---------------------------------------------------------------------------
@contextmanager
def acquire_lock(key: str, timeout: float) -> Iterator[Path]:
    """按 key 获取跨进程互斥锁（``O_CREAT|O_EXCL`` 建锁文件）。

    超时抛 ``CacheLocked``；锁文件年龄超过 ``timeout`` 视为陈旧锁并回收。

    Args:
        key: 锁键（如 ``pdf_extract_<fingerprint>``）。
        timeout: 最长等待秒数。

    Yields:
        锁文件路径。

    Raises:
        CacheLocked: 超时未取得锁。
    """
    directory = lock_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{key}.lock"
    deadline = time.monotonic() + max(0.0, float(timeout))
    acquired = False
    while True:
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if _reclaim_stale_lock(path, timeout):
                continue
            if time.monotonic() >= deadline:
                raise CacheLocked(
                    f"等待提取锁超时（{timeout}s）：{key}；"
                    "如确认无并发任务，可删除 data/.locks 下的同名锁后重试"
                )
            time.sleep(_LOCK_POLL_INTERVAL)
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(f"{os.getpid()} {time.time():.3f}\n")
        acquired = True
        break

    try:
        yield path
    finally:
        if acquired:
            try:
                os.unlink(path)
            except OSError:
                pass


def _reclaim_stale_lock(path: Path, timeout: float) -> bool:
    """回收陈旧锁（年龄超过 timeout）。

    Args:
        path: 锁文件路径。
        timeout: 提取锁超时秒数。

    Returns:
        已回收返回 ``True``。
    """
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return False
    if age <= max(60.0, float(timeout)):
        return False
    try:
        os.unlink(path)
    except OSError:
        return False
    return True


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------
def _atomic_write_text(path: Path, text: str) -> None:
    """原子写文本文件：先写 ``.tmp`` 再 ``os.replace``。

    Args:
        path: 目标路径。
        text: 文本内容。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _read_json(path: Path) -> Any:
    """读取 JSON 文件，失败返回 ``None``。

    Args:
        path: 文件路径。

    Returns:
        解析结果或 ``None``。
    """
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _display_path(path: Path) -> str:
    """输出统一的正斜杠绝对路径（Windows 下也使用 ``/``）。

    Args:
        path: 文件路径。

    Returns:
        正斜杠绝对路径。
    """
    try:
        resolved = Path(path).resolve()
    except OSError:
        resolved = Path(path)
    return str(resolved).replace("\\", "/")


def _normalize_path(value: Any) -> str:
    """把路径规范化为可比较的字符串。

    Args:
        value: 路径或字符串。

    Returns:
        小写正斜杠绝对路径；空值返回空串。
    """
    if not value:
        return ""
    return _display_path(Path(str(value))).lower()
