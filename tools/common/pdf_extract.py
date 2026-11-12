"""PDF 结构化提取工具（云端 VLM 为主，本地 PyMuPDF 降级，无 OCR）。

用法示例::

    python tools/common/pdf_extract.py detect  reports/xx.pdf
    python tools/common/pdf_extract.py text    reports/xx.pdf
    python tools/common/pdf_extract.py markdown reports/xx.pdf --bundle --emit-json
    python tools/common/pdf_extract.py extract reports/xx.pdf --emit-json
    python tools/common/pdf_extract.py diagnose reports/xx.pdf
    python tools/common/pdf_extract.py usage

缓存（默认开启，见 docs/dev_docs/PDF下载与提取统一缓存管理方案.md）::

    python tools/common/pdf_extract.py markdown reports/xx.pdf --cache-status
    python tools/common/pdf_extract.py markdown reports/xx.pdf --cache-only
    python tools/common/pdf_extract.py markdown reports/xx.pdf --bundle --emit-json --force
    python tools/common/pdf_extract.py markdown reports/xx.pdf --bundle --no-cache

输出约定见 ``docs/dev_docs/PDF提取模块重构方案-云端VLM与本地降级.md`` 第 8 章。
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

# 保证以脚本方式运行时也能导入 tools 包
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.common.pdf_extract_core import (  # noqa: E402
    CacheLocked,
    CacheMiss,
    Classification,
    EngineError,
    EngineUnavailable,
    ExtractionResult,
    MarkdownResult,
    Settings,
    acquire_lock,
    build_fingerprint,
    check_hit,
    classify,
    decide,
    engine_status,
    extract_text_layer,
    invalid_table_count,
    load_settings,
    locate_meta,
    plan_chunks,
    profile_pdf,
    read_meta,
    render_markdown,
    resolve_business_key,
    resolve_target_dir,
    run,
    subset_document,
    usage_info,
    write_outputs,
)

TOOL_NAME = "pdf_extract"
OUTPUT_DIR: Path = REPO_ROOT / "reports" / "pdf"


# ---------------------------------------------------------------------------
# 通用工具函数（保留旧接口，供测试与外部调用）
# ---------------------------------------------------------------------------
def _ensure_output_dir(out_dir: Path) -> Path:
    """确保输出目录存在。

    Args:
        out_dir: 输出目录。

    Returns:
        已确保存在的输出目录。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def _output_path(pdf_path: Path, suffix: str, out_dir: Path) -> Path:
    """生成 Markdown 输出路径（旧接口兼容）。

    Args:
        pdf_path: 源 PDF 路径。
        suffix: 功能后缀，空串表示不加后缀。
        out_dir: 输出目录。

    Returns:
        形如 ``{stem}.md`` 或 ``{stem}_{suffix}.md`` 的路径。
    """
    if suffix:
        return out_dir / f"{pdf_path.stem}_{suffix}.md"
    return out_dir / f"{pdf_path.stem}.md"


def _parse_pages(spec: Optional[str]) -> Optional[list[int]]:
    """解析页码表达式。

    支持 ``0,1,2``、``0-39`` 与混合写法 ``0-5,10``。

    Args:
        spec: 页码表达式，空值表示全部页。

    Returns:
        0 索引页码列表或 ``None``。

    Raises:
        ValueError: 表达式非法。
    """
    if not spec:
        return None
    pages: list[int] = []
    for token in spec.split(","):
        token = token.strip()
        if not token:
            continue
        if "-" in token:
            parts = token.split("-", 1)
            if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
                raise ValueError(f"范围格式错误: '{token}'，应为 'start-end'")
            start, end = int(parts[0].strip()), int(parts[1].strip())
            if start > end:
                raise ValueError(f"范围起始不能大于结束: {start} > {end}")
            pages.extend(range(start, end + 1))
        else:
            pages.append(int(token))
    return pages


def _resolve_pages(args: argparse.Namespace) -> Optional[list[int]]:
    """把 CLI 页码参数统一转换为 0 索引列表。

    ``--pages`` 直接按 0 基解析；``--page-range`` 按 1 基区间解析后减 1。

    Args:
        args: 已解析参数。

    Returns:
        0 索引页码列表或 ``None``（全部页）。

    Raises:
        ValueError: 页码表达式非法或 ``--page-range`` 出现 0 基页码。
    """
    page_range = getattr(args, "page_range", None)
    if page_range:
        parsed = _parse_pages(page_range)
        if parsed and min(parsed) < 1:
            raise ValueError("--page-range 使用 1 基页码，最小值为 1；0 基请用 --pages")
        return [page - 1 for page in parsed] if parsed else None
    return _parse_pages(getattr(args, "pages", None))


def _check_exists(pdf_path: Path) -> None:
    """校验 PDF 是否存在。

    Args:
        pdf_path: PDF 路径。

    Raises:
        FileNotFoundError: 文件不存在。
    """
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF 文件不存在: {pdf_path}")


def _build_meta(tool: str, command: str, pdf_path: Path | None) -> dict[str, Any]:
    """构建统一响应 meta。

    Args:
        tool: 工具名。
        command: 子命令名。
        pdf_path: PDF 路径，可为 None。

    Returns:
        含 tool / command / pdf / timestamp 的字典。
    """
    return {
        "tool": tool,
        "command": command,
        "pdf": str(pdf_path) if pdf_path else None,
        "timestamp": datetime.now().isoformat(),
    }


def _scan_flag(cls: Classification) -> dict[str, Any]:
    """构造扫描样式标志（字段名兼容旧版）。

    Args:
        cls: 分类结果。

    Returns:
        ``{"scanned": bool, "note": str}``。
    """
    is_scanned = cls.pdf_type in ("scanned", "mixed") or bool(cls.pages_needing_ocr)
    flag: dict[str, Any] = {"scanned": is_scanned}
    if is_scanned:
        flag["note"] = (
            "检测到无文本层页面（页码: {}），本地引擎无法还原，"
            "建议改用 --engine mineru 云端解析。".format(list(cls.pages_needing_ocr))
        )
    return flag


# ---------------------------------------------------------------------------
# 缓存：指纹、命中判定、并发锁（方案 §4 / §6 / §8）
# ---------------------------------------------------------------------------
@dataclasses.dataclass(slots=True)
class CacheProbe:
    """一次缓存探测的结果。

    Attributes:
        context: ``build_fingerprint`` 返回的上下文（含 fingerprint/canonical/source）。
        target_dir: 产物目录（带指纹）。
        stem: 产物文件名主体（业务键优先，其次源文件名）。
        hit: 是否命中。
        reason: 命中原因或未命中原因。
        meta: 命中时的元数据。
        locked: 是否因并发锁超时未能提取。
    """

    context: dict[str, Any] | None = None
    target_dir: Path | None = None
    stem: str = ""
    hit: bool = False
    reason: str = "disabled"
    meta: dict[str, Any] | None = None
    locked: bool = False

    def payload(self, settings: Settings) -> dict[str, Any]:
        """构造 JSON 中的 ``cache`` 对象。

        Args:
            settings: 运行配置。

        Returns:
            缓存状态字典。
        """
        canonical = (self.context or {}).get("canonical") or {}
        meta_path = locate_meta(self.target_dir) if self.target_dir else None
        payload: dict[str, Any] = {
            "enabled": bool(settings.cache_enabled),
            "hit": bool(self.hit),
            "reason": self.reason,
            "fingerprint": (self.context or {}).get("fingerprint"),
            "target_dir": str(self.target_dir) if self.target_dir else None,
            "meta_path": str(meta_path) if meta_path else None,
            "created_at": (self.meta or {}).get("created_at"),
            "source_sha256": canonical.get("source_sha256"),
        }
        if self.locked:
            payload["locked"] = True
        return payload


def _cache_stem(pdf_path: Path, context: dict[str, Any] | None) -> str:
    """计算产物文件名主体。

    下载索引可反查业务键时用 ``{code}_{year}_{report_type}``，否则退回源文件名。

    Args:
        pdf_path: 源 PDF 路径。
        context: 缓存上下文。

    Returns:
        文件名主体（不含扩展名）。
    """
    business_key = ((context or {}).get("source") or {}).get("business_key")
    return str(business_key) if business_key else Path(pdf_path).stem


def _probe_cache(
    pdf_path: Path,
    settings: Settings,
    pages: list[int] | None,
    *,
    need_json: bool,
    force: bool,
) -> CacheProbe:
    """计算指纹并做一次命中判定（不发网络请求）。

    Args:
        pdf_path: PDF 路径。
        settings: 运行配置。
        pages: 0 基页码列表或 ``None``。
        need_json: 是否要求结构化 JSON 产物。
        force: 是否强制重跑（不看命中）。

    Returns:
        ``CacheProbe``。
    """
    if not settings.cache_enabled:
        return CacheProbe(stem=Path(pdf_path).stem, reason="disabled")

    context = build_fingerprint(Path(pdf_path), settings, pages)
    context["pages"] = None if pages is None else list(pages)
    context["source"]["business_key"] = resolve_business_key(Path(pdf_path))
    stem = _cache_stem(pdf_path, context)
    target_dir = resolve_target_dir(
        settings.output_dir, stem, context["fingerprint"], context["page_scope"]
    )
    probe = CacheProbe(context=context, target_dir=target_dir, stem=stem)
    if force:
        probe.reason = "forced"
        return probe
    _refresh_hit(probe, settings, need_json)
    return probe


def _refresh_hit(probe: CacheProbe, settings: Settings, need_json: bool) -> None:
    """就地刷新命中状态（等锁后二次判定）。

    Args:
        probe: 缓存探测结果。
        settings: 运行配置。
        need_json: 是否要求结构化 JSON 产物。
    """
    if probe.context is None or probe.target_dir is None:
        return
    hit, reason = check_hit(
        probe.target_dir,
        probe.context["fingerprint"],
        probe.context["canonical"],
        need_json,
        ttl_days=settings.cache_ttl_days,
    )
    probe.hit = hit
    probe.reason = reason
    probe.meta = read_meta(probe.target_dir) if hit else None


@contextlib.contextmanager
def _cache_lock(probe: CacheProbe, settings: Settings):
    """按指纹获取提取锁；未启用缓存时直接放行。

    Args:
        probe: 缓存探测结果。
        settings: 运行配置。

    Yields:
        ``None``。

    Raises:
        CacheLocked: 锁超时。
    """
    if probe.context is None or not settings.cache_enabled:
        yield
        return
    key = f"pdf_extract_{probe.context['fingerprint']}"
    with acquire_lock(key, settings.lock_timeout):
        yield


def _artifact_path(probe: CacheProbe, name: str) -> Path | None:
    """按元数据中的产物名解析绝对路径。

    Args:
        probe: 缓存探测结果。
        name: ``artifacts`` 键名。

    Returns:
        产物路径；未记录时返回 ``None``。
    """
    filename = ((probe.meta or {}).get("artifacts") or {}).get(name)
    if not filename or probe.target_dir is None:
        return None
    return probe.target_dir / filename


def _data_from_cache(probe: CacheProbe, settings: Settings, started: float) -> dict[str, Any]:
    """命中时按元数据回填 ``data``。

    Args:
        probe: 缓存探测结果。
        settings: 运行配置。
        started: 本次调用起始时刻（``time.perf_counter()``）。

    Returns:
        响应 ``data``。
    """
    meta = probe.meta or {}
    source = meta.get("source") or {}
    result = meta.get("result") or {}
    markdown_path = _artifact_path(probe, "markdown")
    content = ""
    if markdown_path and markdown_path.is_file():
        content = markdown_path.read_text(encoding="utf-8")
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return {
        "page_count": source.get("page_count") or 0,
        "pdf_type": result.get("pdf_type", ""),
        "title": None,
        "pages_with_tables": [],
        "pages_with_columns": [],
        "garbled_pages": list(result.get("garbled_pages") or []),
        "review_pages": list(result.get("review_pages") or []),
        "table_count": result.get("table_count", 0),
        "invalid_tables": result.get("invalid_tables", 0),
        "warnings": [],
        "engine": (meta.get("request") or {}).get("engine"),
        "degraded": bool(meta.get("degraded")),
        "degraded_reason": meta.get("degraded_reason"),
        "model_version": (meta.get("request") or {}).get("model_version", ""),
        "task_id": result.get("task_id", ""),
        "reparse_pages": [],
        "retry_count": 0,
        "retries": [],
        "processing_time_ms": elapsed_ms,
        "duration_ms": elapsed_ms,
        "cached_duration_ms": result.get("duration_ms", 0),
        "length": len(content),
        "content": content,
        "file": str(markdown_path) if markdown_path else None,
        "quality_report": str(path) if (path := _artifact_path(probe, "quality_report")) else None,
        "content_list": str(path) if (path := _artifact_path(probe, "content_list")) else None,
        "document_json": str(path) if (path := _artifact_path(probe, "document_json")) else None,
        "cache": probe.payload(settings),
    }


def _all_data_from_cache(probe: CacheProbe, settings: Settings, started: float) -> dict[str, Any]:
    """``all`` 子命令命中时按元数据回填三段结构。

    ``all`` 的纯文本段落不入缓存，命中时返回空串并注明原因。

    Args:
        probe: 缓存探测结果。
        settings: 运行配置。
        started: 本次调用起始时刻。

    Returns:
        响应 ``data``。
    """
    flat = _data_from_cache(probe, settings, started)
    payload = dict(flat)
    payload.update(
        {
            "classify": {
                "pdf_type": flat["pdf_type"],
                "page_count": flat["page_count"],
                "pages_needing_ocr": [],
                "confidence": None,
                "garbled_pages": flat["garbled_pages"],
            },
            "text": {
                "length": 0,
                "content": "",
                "note": "缓存命中：未重新提取纯文本，正文见 markdown 产物",
            },
            "markdown": {
                "title": None,
                "pages_with_tables": [],
                "pages_with_columns": [],
                "processing_time_ms": flat["cached_duration_ms"],
                "length": flat["length"],
                "content": flat["content"],
                "file": flat["file"],
                "quality_report": flat["quality_report"],
                "content_list": flat["content_list"],
                "document_json": flat["document_json"],
            },
        }
    )
    return payload


def _cached_command(
    args: argparse.Namespace,
    pdf_path: Path,
    *,
    need_json: bool,
    extract: Callable[[Settings, Optional[list[int]], Optional[dict[str, Any]]], dict[str, Any]],
    hit_builder: Callable[[CacheProbe, Settings, float], dict[str, Any]] = _data_from_cache,
) -> dict[str, Any]:
    """带缓存的子命令执行骨架（``markdown`` / ``all`` / ``extract`` 共用）。

    流程：探测缓存 → ``--cache-status`` 直接返回 → 命中直接返回 →
    ``--cache-only`` 未命中抛 ``CacheMiss`` → 取锁 → 二次探测 → 提取。

    Args:
        args: 已解析参数。
        pdf_path: PDF 路径。
        need_json: 是否要求结构化 JSON 产物。
        extract: 未命中时的提取回调，返回 ``data``。
        hit_builder: 命中时的 ``data`` 构造器。

    Returns:
        响应 ``data``。

    Raises:
        CacheMiss: ``--cache-only`` 未命中。
        CacheLocked: 提取锁超时。
    """
    started = time.perf_counter()
    settings = _settings_from_args(args)
    pages = _resolve_pages(args)
    force = bool(getattr(args, "force", False))
    probe = _probe_cache(
        pdf_path,
        settings,
        pages,
        need_json=need_json,
        force=force,
    )

    if getattr(args, "cache_status", False):
        return {"cache": probe.payload(settings), "meta": probe.meta}
    if probe.hit:
        return hit_builder(probe, settings, started)
    if getattr(args, "cache_only", False):
        raise CacheMiss(probe.reason, probe.payload(settings))

    try:
        with _cache_lock(probe, settings):
            if not force:  # --force 不允许二次探测把请求改回命中
                _refresh_hit(probe, settings, need_json)
            if probe.hit:
                return hit_builder(probe, settings, started)
            cache_context = probe.context if settings.cache_enabled else None
            data = extract(settings, pages, cache_context)
    except CacheLocked as exc:
        probe.locked = True
        probe.reason = "locked"
        exc.cache = probe.payload(settings)
        raise

    data["cache"] = probe.payload(settings)
    return data


# ---------------------------------------------------------------------------
# 旧版业务函数（签名保持兼容，内部切换到新管线）
# ---------------------------------------------------------------------------
def classify_pdf_doc(pdf_path: Path) -> Classification:
    """对 PDF 做轻量分类。

    Args:
        pdf_path: PDF 路径。

    Returns:
        ``Classification``。

    Raises:
        FileNotFoundError: 文件不存在。
    """
    _check_exists(Path(pdf_path))
    return classify(Path(pdf_path))


def extract_plain_text(pdf_path: Path) -> str:
    """提取纯文本（不含表格结构）。

    Args:
        pdf_path: PDF 路径。

    Returns:
        纯文本字符串。

    Raises:
        FileNotFoundError: 文件不存在。
    """
    _check_exists(Path(pdf_path))
    return extract_text_layer(Path(pdf_path))


def extract_markdown(
    pdf_path: Path, pages: Optional[list[int]] = None
) -> MarkdownResult:
    """提取 Markdown 及文档元数据。

    Args:
        pdf_path: PDF 路径。
        pages: 0 索引页码列表或 ``None``。

    Returns:
        ``MarkdownResult``。
    """
    _check_exists(Path(pdf_path))
    result = run(Path(pdf_path), load_settings(), pages)
    markdown = render_markdown(result.doc)
    return MarkdownResult(
        markdown=markdown,
        title=result.doc.title or None,
        pages_with_tables=result.doc.pages_with_tables(),
        pages_with_columns=result.doc.pages_with_columns(),
        processing_time_ms=result.elapsed_ms,
        confidence=1.0 if result.doc.pdf_type == "text_based" else 0.8,
        engine=result.engine,
        degraded=result.degraded,
    )


def run_all(
    pdf_path: Path,
    pages: Optional[list[int]] = None,
    save_md: bool = False,
    out_dir: Path = OUTPUT_DIR,
    *,
    bundle: bool = False,
    emit_json: bool = False,
    quality_report: bool = False,
    settings: Optional[Settings] = None,
    cache_context: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """执行分类、纯文本与 Markdown 全流程。

    Args:
        pdf_path: PDF 路径。
        pages: 仅作用于 Markdown 步骤的页码列表。
        save_md: 是否写盘 Markdown。
        out_dir: 输出目录。
        bundle: 是否写入目录包。
        emit_json: 是否输出结构化 JSON（隐含 ``bundle``）。
        quality_report: 是否写质量报告。
        settings: 覆盖默认配置（已含 CLI 参数）。
        cache_context: 缓存上下文；``None`` 表示不写缓存元数据。

    Returns:
        汇总字典。

    Raises:
        FileNotFoundError: 文件不存在。
    """
    pdf_path = Path(pdf_path)
    _check_exists(pdf_path)
    cls = classify_pdf_doc(pdf_path)
    base_settings = (settings or load_settings()).with_overrides(output_dir=Path(out_dir))
    result = run(pdf_path, base_settings)

    md_doc = subset_document(result.doc, pages)
    md_result = dataclasses.replace(result, doc=md_doc)
    markdown = render_markdown(md_doc)

    bundle = bundle or emit_json
    md_file: str | None = None
    report_file: str | None = None
    content_list: str | None = None
    document_json: str | None = None
    if save_md or bundle or quality_report:
        paths = write_outputs(
            md_result,
            base_settings,
            out_dir=Path(out_dir),
            bundle=bundle,
            write_md=save_md or bundle or quality_report,
            quality_report=quality_report,
            emit_json=emit_json,
            cache_context=cache_context,
        )
        md_file = str(paths.markdown) if paths.markdown else None
        report_file = str(paths.quality_report) if paths.quality_report else None
        content_list = str(paths.content_list) if paths.content_list else None
        document_json = str(paths.document_json) if paths.document_json else None

    data: dict[str, Any] = {
        "classify": {
            "pdf_type": cls.pdf_type,
            "page_count": cls.page_count,
            "pages_needing_ocr": list(cls.pages_needing_ocr),
            "confidence": cls.confidence,
            "garbled_pages": list(cls.garbled_pages),
        },
        "text": {"length": len(result.doc.text_content()), "content": result.doc.text_content()},
        "markdown": {
            "title": md_doc.title,
            "pages_with_tables": md_doc.pages_with_tables(),
            "pages_with_columns": md_doc.pages_with_columns(),
            "processing_time_ms": result.elapsed_ms,
            "length": len(markdown),
            "content": markdown,
            "file": md_file,
            "quality_report": report_file,
            "content_list": content_list,
            "document_json": document_json,
        },
        "engine": result.engine,
        "degraded": result.degraded,
        "warnings": list(result.doc.warnings),
        "table_count": sum(1 for block in result.doc.blocks if block.is_table),
        "invalid_tables": invalid_table_count(result.doc),
        "review_pages": [info.page for info in result.doc.pages if info.needs_manual_review],
        "garbled_pages": result.doc.garble_pages(),
        "quality_report": report_file,
        "model_version": result.settings_snapshot.get("model_version", ""),
        "task_id": result.task_id,
        "duration_ms": result.elapsed_ms,
    }
    scan = _scan_flag(cls)
    if scan["scanned"]:
        data["scanned"] = scan
    return data


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------
def _settings_from_args(args: argparse.Namespace) -> Settings:
    """从命令行参数构造配置。

    Args:
        args: 已解析参数。

    Returns:
        合并 CLI 覆盖后的配置。
    """
    overrides: dict[str, Any] = {}
    if getattr(args, "engine", None):
        overrides["engine"] = args.engine
    if getattr(args, "ack_upload", False):
        overrides["upload_ack"] = True
    if getattr(args, "out_dir", None):
        overrides["output_dir"] = Path(args.out_dir)
    if getattr(args, "language", None):
        overrides["language"] = args.language
    if getattr(args, "model_version", None):
        overrides["model_version"] = args.model_version
    if getattr(args, "tier", None):
        overrides["tier"] = args.tier
    if getattr(args, "allow_chunking", False):
        overrides["allow_chunking"] = True
    if getattr(args, "no_chunking", False):
        overrides["allow_chunking"] = False
    if getattr(args, "no_reparse", False):
        overrides["allow_reparse"] = False
    if getattr(args, "no_retry", False):
        overrides["retry_max_attempts"] = 0
    elif getattr(args, "retry_attempts", None) is not None:
        overrides["retry_max_attempts"] = max(0, args.retry_attempts)
    if getattr(args, "retry_base_delay", None) is not None:
        overrides["retry_base_delay"] = max(0.0, args.retry_base_delay)
    if getattr(args, "no_cache", False):
        overrides["cache_enabled"] = False
    return load_settings().with_overrides(**overrides)


def _add_cache_args(parser: argparse.ArgumentParser) -> None:
    """为子命令挂载缓存控制参数。

    Args:
        parser: 子命令解析器。
    """
    parser.add_argument(
        "--force",
        action="store_true",
        help="忽略命中强制重跑（覆盖同一指纹目录）",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="本次既不读也不写缓存（不生成元数据与索引）",
    )
    parser.add_argument(
        "--cache-status",
        action="store_true",
        help="只输出缓存命中信息（hit/reason/meta），不提取、不落盘",
    )
    parser.add_argument(
        "--cache-only",
        action="store_true",
        help="只查缓存；未命中时退出码 3",
    )


def _add_engine_args(parser: argparse.ArgumentParser) -> None:
    """为子命令挂载引擎相关参数。

    Args:
        parser: 子命令解析器。
    """
    parser.add_argument(
        "--engine",
        choices=["auto", "mineru", "local"],
        default=None,
        help="引擎选择：auto（默认）/ mineru / local",
    )
    parser.add_argument(
        "--ack-upload",
        action="store_true",
        help="确认允许把 PDF 上传到第三方（等价 PDF_EXTRACT_UPLOAD_ACK=true）",
    )


def _add_pages_arg(parser: argparse.ArgumentParser) -> None:
    """为子命令挂载页码参数。

    ``--pages`` 使用 0 基索引，``--page-range`` 使用 1 基区间，两者互斥。

    Args:
        parser: 子命令解析器。
    """
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--pages",
        dest="pages",
        default=None,
        help="仅处理指定页（0 索引，如 0-5,10）；默认全部页",
    )
    group.add_argument(
        "--page-range",
        dest="page_range",
        default=None,
        help="仅处理指定页（1 基区间，如 1-3,5）；与 --pages 互斥",
    )


def _add_cloud_args(parser: argparse.ArgumentParser) -> None:
    """为子命令挂载云端解析参数（分段、重解析、语言与模型档位）。

    这些参数仅影响云端真实链路；本地降级路径不读取（方案 §5.1.1）。

    Args:
        parser: 子命令解析器。
    """
    parser.add_argument(
        "--language",
        choices=["ch", "en", "ch_tra"],
        default=None,
        help="文档语言（仅云端生效）",
    )
    parser.add_argument(
        "--model-version",
        choices=["auto", "pipeline", "vlm"],
        default=None,
        help="云端模型版本（仅云端生效）",
    )
    parser.add_argument(
        "--tier",
        choices=["flash", "basic", "standard", "advanced"],
        default=None,
        help="解析档位：flash/basic→pipeline，standard/advanced→vlm",
    )
    chunk_group = parser.add_mutually_exclusive_group()
    chunk_group.add_argument(
        "--allow-chunking",
        action="store_true",
        help="超单文件页数上限时按章节边界分段（仅云端生效）",
    )
    chunk_group.add_argument(
        "--no-chunking",
        action="store_true",
        help="禁用分段；超限时直接报错（仅云端生效）",
    )
    parser.add_argument(
        "--no-reparse",
        action="store_true",
        help="关闭页级重解析（仅云端生效）",
    )
    retry_group = parser.add_mutually_exclusive_group()
    retry_group.add_argument(
        "--retry-attempts",
        type=int,
        default=None,
        help="覆盖云端请求重试次数（仅云端生效，默认取 PDF_EXTRACT_RETRY_MAX_ATTEMPTS）",
    )
    retry_group.add_argument(
        "--no-retry",
        action="store_true",
        help="关闭重试（等价 --retry-attempts 0，仅云端生效）",
    )
    parser.add_argument(
        "--retry-base-delay",
        type=float,
        default=None,
        help="覆盖首次退避基数（秒，仅云端生效）",
    )


def _add_output_args(parser: argparse.ArgumentParser, *, full: bool) -> None:
    """为子命令挂载产物输出参数。

    Args:
        parser: 子命令解析器。
        full: 是否挂载目录包与 JSON 相关参数（``markdown`` / ``all`` 使用）。
    """
    parser.add_argument("--save-md", action="store_true", help="写盘为 md 文件")
    parser.add_argument("--out-dir", default=None, help="输出根目录，默认 reports/pdf")
    if not full:
        return
    parser.add_argument("--bundle", action="store_true", help="写入目录包（含质量报告）")
    parser.add_argument(
        "--emit-json", action="store_true", help="输出 content_list/document JSON（隐含 --bundle）"
    )
    parser.add_argument("--quality-report", action="store_true", help="额外输出质量报告")


def _add_input_args(parser: argparse.ArgumentParser) -> None:
    """为子命令挂载 ``pdf`` 位置参数与 ``--input`` 别名。

    Args:
        parser: 子命令解析器。
    """
    parser.add_argument("pdf", nargs="?", help="PDF 文件路径（也可用 --input）")
    parser.add_argument("--input", dest="input", default=None, help="PDF 文件路径（与位置参数等价）")


def _add_quiet_args(parser: argparse.ArgumentParser) -> None:
    """为子命令挂载静默开关。

    Args:
        parser: 子命令解析器。
    """
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="JSON 中不回显正文内容（仅保留长度与路径）",
    )
    parser.add_argument(
        "--no-print",
        action="store_true",
        help="不回显正文内容（与 --quiet 等价）",
    )


def build_parser() -> argparse.ArgumentParser:
    """构建命令行解析器。

    Returns:
        ``ArgumentParser``。
    """
    parser = argparse.ArgumentParser(
        prog="pdf_extract",
        description="PDF 结构化提取：云端 VLM 为主，本地 PyMuPDF 降级，无 OCR",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_detect = sub.add_parser("detect", help="检测/分类 PDF（快速，不提取内容）")
    p_detect.add_argument("pdf", help="PDF 文件路径")
    _add_engine_args(p_detect)

    p_text = sub.add_parser("text", help="提取纯文本（仅输出 JSON）")
    p_text.add_argument("pdf", help="PDF 文件路径")
    _add_pages_arg(p_text)
    _add_engine_args(p_text)

    p_md = sub.add_parser("markdown", help="提取含附表的 Markdown")
    p_md.add_argument("pdf", help="PDF 文件路径")
    _add_pages_arg(p_md)
    _add_output_args(p_md, full=True)
    _add_cloud_args(p_md)
    _add_engine_args(p_md)
    _add_cache_args(p_md)

    p_all = sub.add_parser("all", help="执行分类 + 纯文本 + Markdown 全流程")
    p_all.add_argument("pdf", help="PDF 文件路径")
    _add_pages_arg(p_all)
    _add_output_args(p_all, full=True)
    _add_cloud_args(p_all)
    _add_engine_args(p_all)
    _add_cache_args(p_all)

    p_extract = sub.add_parser("extract", help="提取并输出目录包（正文 + 质量报告）")
    _add_input_args(p_extract)
    _add_pages_arg(p_extract)
    p_extract.add_argument("--emit-json", action="store_true", help="额外输出结构化 JSON")
    p_extract.add_argument("--out-dir", default=None, help="输出根目录，默认 reports/pdf")
    _add_quiet_args(p_extract)
    _add_cloud_args(p_extract)
    _add_engine_args(p_extract)
    _add_cache_args(p_extract)

    p_diag = sub.add_parser("diagnose", help="诊断引擎路由与前置条件")
    _add_input_args(p_diag)
    _add_engine_args(p_diag)

    sub.add_parser("usage", help="查询云端配额/可用性")
    return parser


def _base_data(result: ExtractionResult) -> dict[str, Any]:
    """抽取结果中可复用的公共字段。

    Args:
        result: 提取结果。

    Returns:
        公共字段字典。
    """
    doc = result.doc
    return {
        "page_count": doc.page_count,
        "pdf_type": doc.pdf_type,
        "title": doc.title,
        "pages_with_tables": doc.pages_with_tables(),
        "pages_with_columns": doc.pages_with_columns(),
        "garbled_pages": doc.garble_pages(),
        "review_pages": [info.page for info in doc.pages if info.needs_manual_review],
        "table_count": sum(1 for block in doc.blocks if block.is_table),
        "invalid_tables": invalid_table_count(doc),
        "warnings": list(doc.warnings),
        "engine": result.engine,
        "degraded": result.degraded,
        "degraded_reason": result.degraded_reason,
        "model_version": result.settings_snapshot.get("model_version", ""),
        "task_id": result.task_id,
        "reparse_pages": list(result.reparse_pages),
        "retry_count": len(result.retries),
        "retries": list(result.retries),
        "processing_time_ms": result.elapsed_ms,
        "duration_ms": result.elapsed_ms,
    }


def _run_extract(pdf_path: Path, args: argparse.Namespace) -> dict[str, Any]:
    """执行 ``extract`` 子命令并落盘（带缓存）。

    Args:
        pdf_path: PDF 路径。
        args: 已解析参数。

    Returns:
        响应 data 字段。
    """

    def _extract(
        settings: Settings,
        pages: Optional[list[int]],
        cache_context: Optional[dict[str, Any]],
    ) -> dict[str, Any]:
        """未命中时的真实提取。"""
        result = run(pdf_path, settings, pages)
        paths = write_outputs(
            result,
            settings,
            out_dir=Path(args.out_dir) if args.out_dir else None,
            bundle=True,
            write_md=True,
            quality_report=True,
            emit_json=args.emit_json,
            cache_context=cache_context,
        )
        markdown = render_markdown(result.doc)
        data = _base_data(result)
        data.update(
            {
                "length": len(markdown),
                "content": "" if _quiet(args) else markdown,
                "file": str(paths.markdown) if paths.markdown else None,
                "quality_report": str(paths.quality_report) if paths.quality_report else None,
                "content_list": str(paths.content_list) if paths.content_list else None,
                "document_json": str(paths.document_json) if paths.document_json else None,
            }
        )
        return data

    return _cached_command(args, pdf_path, need_json=args.emit_json, extract=_extract)


def _run_markdown(pdf_path: Path, args: argparse.Namespace) -> dict[str, Any]:
    """执行 ``markdown`` 子命令并落盘（带缓存）。

    Args:
        pdf_path: PDF 路径。
        args: 已解析参数。

    Returns:
        响应 data 字段。
    """

    def _extract(
        settings: Settings,
        pages: Optional[list[int]],
        cache_context: Optional[dict[str, Any]],
    ) -> dict[str, Any]:
        """未命中时的真实提取。"""
        result = run(pdf_path, settings, pages)
        markdown = render_markdown(result.doc)
        bundle = args.bundle or args.emit_json
        paths = write_outputs(
            result,
            settings,
            out_dir=Path(args.out_dir) if args.out_dir else None,
            bundle=bundle,
            write_md=args.save_md or bundle or args.quality_report,
            quality_report=args.quality_report,
            emit_json=args.emit_json,
            cache_context=cache_context,
        )
        cls = Classification(
            pdf_type=result.doc.pdf_type,
            page_count=result.doc.page_count,
            pages_needing_ocr=[info.page for info in result.doc.pages if not info.text_layer],
        )
        data = _base_data(result)
        data.update(
            {
                "scanned": _scan_flag(cls)["scanned"],
                "length": len(markdown),
                "content": markdown,
                "file": str(paths.markdown) if paths.markdown else None,
                "quality_report": str(paths.quality_report) if paths.quality_report else None,
                "content_list": str(paths.content_list) if paths.content_list else None,
                "document_json": str(paths.document_json) if paths.document_json else None,
            }
        )
        return data

    return _cached_command(args, pdf_path, need_json=args.emit_json, extract=_extract)


def _run_all(pdf_path: Path, args: argparse.Namespace) -> dict[str, Any]:
    """执行 ``all`` 子命令（带缓存）。

    Args:
        pdf_path: PDF 路径。
        args: 已解析参数。

    Returns:
        响应 data 字段。
    """

    def _extract(
        settings: Settings,
        pages: Optional[list[int]],
        cache_context: Optional[dict[str, Any]],
    ) -> dict[str, Any]:
        """未命中时的全流程提取。"""
        return run_all(
            pdf_path,
            pages=pages,
            save_md=args.save_md,
            out_dir=Path(args.out_dir) if args.out_dir else OUTPUT_DIR,
            bundle=args.bundle,
            emit_json=args.emit_json,
            quality_report=args.quality_report,
            settings=settings,
            cache_context=cache_context,
        )

    return _cached_command(
        args,
        pdf_path,
        need_json=args.emit_json,
        extract=_extract,
        hit_builder=_all_data_from_cache,
    )


def _quiet(args: argparse.Namespace) -> bool:
    """判断是否要求不回显正文。

    Args:
        args: 已解析参数。

    Returns:
        ``--quiet`` 或 ``--no-print`` 任一成立即为 True。
    """
    return bool(getattr(args, "quiet", False) or getattr(args, "no_print", False))


def _safe_profile(pdf_path: Path) -> dict[str, Any]:
    """调用 ``profile_pdf``，对损坏/不可读 PDF 降级为空预检结果。

    Args:
        pdf_path: PDF 路径。

    Returns:
        预检字典；解析失败时含 ``profile_error`` 且结构字段为空。
    """
    try:
        return profile_pdf(pdf_path)
    except Exception as exc:  # noqa: BLE001  预检失败不应阻断 detect/diagnose
        return {
            "page_count": 0,
            "size_bytes": pdf_path.stat().st_size if pdf_path.exists() else 0,
            "scanned_pages": [],
            "header_footer_candidates": [],
            "repeated_lines_count": 0,
            "section_source": "none",
            "section_count": 0,
            "section_boundaries": [],
            "profile_error": f"{type(exc).__name__}: {exc}",
        }


def plan_chunk_preview(profile: dict[str, Any], settings: Settings) -> list[dict[str, Any]]:
    """预览云端分段规划，不上传、不消耗额度。

    Args:
        profile: ``profile_pdf`` 的返回值。
        settings: 运行配置。

    Returns:
        分段列表；无页数时返回空列表。
    """
    page_count = int(profile.get("page_count") or 0)
    if page_count <= 0:
        return []
    return plan_chunks(
        page_count,
        profile.get("section_boundaries") or [],
        settings.max_pages_per_chunk,
    )


def main(argv: Optional[list[str]] = None) -> int:
    """命令行入口。

    Args:
        argv: 参数列表，默认取 ``sys.argv``。

    Returns:
        退出码：0 成功；1 处理失败；2 文件不存在；3 缓存未命中（``--cache-only``）。
    """
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    parser = build_parser()
    args = parser.parse_args(argv)
    raw_input = getattr(args, "input", None) or getattr(args, "pdf", None)
    pdf_path: Path | None = Path(raw_input) if raw_input else None

    try:
        if args.command == "usage":
            data = usage_info(load_settings())
        elif pdf_path is None:
            raise FileNotFoundError("缺少 PDF 路径：请提供位置参数或 --input")
        elif args.command == "diagnose":
            _check_exists(pdf_path)  # type: ignore[arg-type]
            cls = classify_pdf_doc(pdf_path)  # type: ignore[arg-type]
            profile = _safe_profile(pdf_path)  # type: ignore[arg-type]
            settings = _settings_from_args(args)
            data = engine_status(settings)
            data.update(
                {
                    "pdf": str(pdf_path),
                    "pdf_type": cls.pdf_type,
                    "page_count": cls.page_count,
                    "pages_needing_ocr": list(cls.pages_needing_ocr),
                    "garbled_pages": list(cls.garbled_pages),
                    "section_source": profile["section_source"],
                    "section_count": profile["section_count"],
                    "repeated_lines_count": profile["repeated_lines_count"],
                    "scanned_pages": profile["scanned_pages"],
                    "size_bytes": profile["size_bytes"],
                    "planned_chunks": plan_chunk_preview(profile, settings),
                }
            )
        elif args.command == "detect":
            _check_exists(pdf_path)  # type: ignore[arg-type]
            cls = classify_pdf_doc(pdf_path)  # type: ignore[arg-type]
            profile = _safe_profile(pdf_path)  # type: ignore[arg-type]
            scan = _scan_flag(cls)
            decision = decide(_settings_from_args(args))
            data = dataclasses.asdict(cls)
            data.update(
                {
                    "scanned": scan["scanned"],
                    "note": scan.get("note"),
                    "engine": decision.engine,
                    "degraded": decision.degraded,
                    "section_source": profile["section_source"],
                    "repeated_lines_count": profile["repeated_lines_count"],
                }
            )
        elif args.command == "text":
            settings = _settings_from_args(args).with_overrides(enable_table=False)
            result = run(pdf_path, settings, _resolve_pages(args))  # type: ignore[arg-type]
            content = result.doc.text_content()
            cls = Classification(
                pdf_type=result.doc.pdf_type,
                page_count=result.doc.page_count,
                pages_needing_ocr=[info.page for info in result.doc.pages if not info.text_layer],
                garbled_pages=result.doc.garble_pages(),
            )
            data = _base_data(result)
            data.update(
                {
                    "scanned": _scan_flag(cls)["scanned"],
                    "length": len(content),
                    "content": content,
                }
            )
        elif args.command == "markdown":
            data = _run_markdown(pdf_path, args)  # type: ignore[arg-type]
        elif args.command == "all":
            data = _run_all(pdf_path, args)  # type: ignore[arg-type]
        elif args.command == "extract":
            data = _run_extract(pdf_path, args)  # type: ignore[arg-type]
        else:  # pragma: no cover   argparse 已限制取值
            raise ValueError(f"未知子命令: {args.command}")

        print(
            json.dumps(
                {
                    "success": True,
                    "command": args.command,
                    "data": data,
                    "meta": _build_meta(TOOL_NAME, args.command, pdf_path),
                },
                ensure_ascii=False,
            )
        )
    except FileNotFoundError as exc:
        _print_error(str(exc), args.command, pdf_path)
        return 2
    except CacheMiss as exc:
        _print_error(str(exc), args.command, pdf_path, cache=exc.cache)
        return 3
    except CacheLocked as exc:
        _print_error(str(exc), args.command, pdf_path, cache=exc.cache)
        return 1
    except EngineUnavailable as exc:
        _print_error(str(exc), args.command, pdf_path, fallback_cmd=exc.fallback_cmd)
        return 1
    except (EngineError, ValueError) as exc:
        _print_error(f"处理失败: {exc}", args.command, pdf_path)
        return 1
    except Exception as exc:  # noqa: BLE001  命令行入口统一兜底
        _print_error(f"处理失败: {exc}", args.command, pdf_path)
        return 1
    return 0


def _print_error(
    message: str,
    command: str,
    pdf_path: Path | None,
    *,
    fallback_cmd: str | None = None,
    cache: dict[str, Any] | None = None,
) -> None:
    """输出错误 JSON 到 stderr。

    Args:
        message: 错误信息。
        command: 子命令名。
        pdf_path: PDF 路径。
        fallback_cmd: 可执行的降级命令片段。
        cache: 缓存状态对象（``--cache-only`` 未命中 / 锁超时时回填）。
    """
    payload: dict[str, Any] = {
        "success": False,
        "error": message,
        "meta": _build_meta(TOOL_NAME, command, pdf_path),
    }
    if fallback_cmd:
        payload["fallback_cmd"] = fallback_cmd
    if cache:
        payload["cache"] = cache
    print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
