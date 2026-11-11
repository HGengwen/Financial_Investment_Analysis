"""预检与能力查询：为 ``diagnose`` / ``usage`` 子命令提供数据。

``profile_pdf`` 只做零成本本地扫描：页数、体积、扫描页、页眉页脚候选、
章节边界；``plan_chunks`` 依据章节边界规划云端分段，二者都**不触发上传**。
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from .config import Settings
from .engines.base import EngineUnavailable
from .router import decide

# 页面有效文本层的最小字符数（与 normalizer / local 保持一致）
_TEXT_LAYER_MIN_CHARS = 20
# 页眉页脚候选：同一行文本至少在这么多页出现
_MIN_REPEAT_PAGES = 3
# 页眉页脚候选：出现页占比下限
_MIN_REPEAT_RATIO = 0.2
# 无 TOC 时从每页前几行识别章节标题
_HEADING_SCAN_LINES = 3
# 章节标题候选的最大长度
_MAX_HEADING_CHARS = 40

# 章节标题候选正则：第X章/节/篇、X、罗马数字、数字编号（1 / 1.2 / 1.2.3）
_HEADING_RE = re.compile(
    r"^(?:"
    r"第[一二三四五六七八九十百零〇\d]+[章节篇部分]"
    r"|[一二三四五六七八九十]+[、.]"
    r"|\d+(?:\.\d+){0,3}[\s、.]"
    r"|[IVXLC]+\.\s"
    r")\S"
)


def _local_version() -> str:
    """返回本地引擎依赖版本，缺失时返回说明。

    Returns:
        PyMuPDF 版本字符串。
    """
    try:
        import fitz  # noqa: PLC0415

        return str(fitz.version[0])
    except ImportError:
        return "未安装 pymupdf"


def engine_status(settings: Settings) -> dict[str, Any]:
    """汇总引擎选择与前置条件状态。

    Args:
        settings: 运行配置。

    Returns:
        诊断信息字典。
    """
    info: dict[str, Any] = {
        "engine_requested": settings.engine,
        "api_key_configured": settings.api_key_configured,
        "upload_ack": settings.upload_ack,
        "base_url": settings.base_url,
        "model_version": settings.model_version,
        "language": settings.language,
        "output_dir": str(settings.output_dir),
        "local_engine": {
            "available": _local_version() != "未安装 pymupdf",
            "version": _local_version(),
        },
        "cloud_engine": {
            "available": settings.api_key_configured and settings.upload_ack,
            "api_key_configured": settings.api_key_configured,
            "upload_ack": settings.upload_ack,
        },
    }
    try:
        decision = decide(settings)
        info.update(
            {
                "engine_resolved": decision.engine,
                "degraded": decision.degraded,
                "reason": decision.reason,
            }
        )
    except EngineUnavailable as exc:
        info.update(
            {
                "engine_resolved": None,
                "degraded": False,
                "reason": str(exc),
                "fallback_cmd": exc.fallback_cmd,
            }
        )
    return info


def usage_info(settings: Settings) -> dict[str, Any]:
    """查询云端引擎配额与可用性。

    Key 未配置或网络失败时返回 ``available=False`` 与原因，不抛异常。

    Args:
        settings: 运行配置。

    Returns:
        配额与可用性信息。
    """
    try:
        from .engines.mineru_api import MineruEngine  # noqa: PLC0415  避免循环导入
    except ImportError as exc:
        return {
            "engine": "mineru",
            "available": False,
            "quota": None,
            "limits": {},
            "reason": f"缺少 httpx，请执行 pip install httpx（{exc}）",
        }

    return MineruEngine().usage(settings)


def profile_pdf(pdf_path: Path) -> dict[str, Any]:
    """本地预检 PDF 结构，不联网、不上传。

    仅做零成本扫描：页数、体积、扫描页（无文本层）、页眉页脚候选行、
    章节边界（优先 TOC，其次标题正则）。

    Args:
        pdf_path: PDF 路径。

    Returns:
        含 ``page_count`` / ``size_bytes`` / ``scanned_pages`` /
        ``header_footer_candidates`` / ``repeated_lines_count`` /
        ``section_source`` / ``section_count`` / ``section_boundaries`` 的字典。

    Raises:
        EngineUnavailable: 未安装 PyMuPDF。
        FileNotFoundError: PDF 不存在。
    """
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF 文件不存在: {path}")
    try:
        import fitz  # noqa: PLC0415  延迟导入，避免无依赖时模块级失败
    except ImportError as exc:
        raise EngineUnavailable(
            "缺少 PyMuPDF，请执行 pip install pymupdf",
            fallback_cmd="pip install pymupdf",
        ) from exc

    with fitz.open(str(path)) as document:
        page_count = int(document.page_count)
        toc = _read_toc(document)
        scanned_pages: list[int] = []
        edge_lines: list[tuple[str, str]] = []
        heading_hits: list[dict[str, Any]] = []
        for index in range(page_count):
            text = document.load_page(index).get_text("text")
            if len(text.strip()) < _TEXT_LAYER_MIN_CHARS:
                scanned_pages.append(index)
            head, tail = _edge_lines_of(text)
            edge_lines.append((head, tail))
            heading = _page_heading(text)
            if heading:
                heading_hits.append({"page": index, "title": heading, "level": 1})

    candidates = _repeated_lines(edge_lines, page_count)
    if toc:
        source = "toc"
        boundaries = toc
    elif heading_hits:
        source = "heading"
        boundaries = heading_hits
    else:
        source = "none"
        boundaries = []

    return {
        "page_count": page_count,
        "size_bytes": path.stat().st_size,
        "scanned_pages": scanned_pages,
        "header_footer_candidates": candidates,
        "repeated_lines_count": len(candidates),
        "section_source": source,
        "section_count": len(boundaries),
        "section_boundaries": boundaries,
    }


def plan_chunks(
    total_pages: int,
    boundaries: list[dict[str, Any]],
    max_pages: int,
) -> list[dict[str, Any]]:
    """按章节边界把页区间切成不超过 ``max_pages`` 的连续段。

    优先在章节起始页断开；单章节长度超过上限时才按页数硬切，
    以保证每段都不超过服务端单文件页数限制。

    Args:
        total_pages: PDF 总页数。
        boundaries: 章节边界，每项含 ``page``（0 基）。
        max_pages: 单段最大页数，非正数按 200 处理。

    Returns:
        段列表，每项为 ``{"start", "end", "pages", "title"}``，
        ``start`` 含、``end`` 不含，均为 0 基。
    """
    if total_pages <= 0:
        return []
    limit = max_pages if max_pages > 0 else 200

    starts = sorted(
        {
            int(item.get("page", 0))
            for item in boundaries
            if isinstance(item, dict) and 0 <= int(item.get("page", 0)) < total_pages
        }
    )
    if not starts or starts[0] != 0:
        starts.insert(0, 0)
    titles = {
        int(item.get("page", 0)): str(item.get("title") or "")
        for item in boundaries
        if isinstance(item, dict)
    }

    spans = [
        (starts[index], starts[index + 1] if index + 1 < len(starts) else total_pages)
        for index in range(len(starts))
    ]

    chunks: list[dict[str, Any]] = []
    cur_start, cur_end = spans[0]
    for next_start, next_end in spans[1:]:
        if max(cur_end, next_end) - cur_start <= limit:
            cur_end = next_end
        else:
            chunks.extend(_split_long(cur_start, cur_end, limit, titles))
            cur_start, cur_end = next_start, next_end
    chunks.extend(_split_long(cur_start, cur_end, limit, titles))
    return chunks


def _split_long(
    start: int,
    end: int,
    limit: int,
    titles: dict[int, str],
) -> list[dict[str, Any]]:
    """把单个超长章节按 ``limit`` 页硬切为多段。

    Args:
        start: 起始页（0 基，含）。
        end: 结束页（0 基，不含）。
        limit: 单段最大页数。
        titles: 章节起始页到标题的映射。

    Returns:
        分段列表。
    """
    chunks: list[dict[str, Any]] = []
    cursor = start
    while end - cursor > limit:
        chunks.append(
            {
                "start": cursor,
                "end": cursor + limit,
                "pages": limit,
                "title": titles.get(cursor, ""),
            }
        )
        cursor += limit
    if end > cursor:
        chunks.append(
            {
                "start": cursor,
                "end": end,
                "pages": end - cursor,
                "title": titles.get(cursor, ""),
            }
        )
    return chunks


def _read_toc(document: Any) -> list[dict[str, Any]]:
    """读取 PDF 目录树并转换为 0 基章节边界。

    Args:
        document: PyMuPDF 文档对象。

    Returns:
        章节边界列表，每项含 ``page`` / ``title`` / ``level``。
    """
    try:
        entries = document.get_toc(simple=True) or []
    except Exception:  # noqa: BLE001  PyMuPDF 对损坏 TOC 会抛非标准异常
        return []
    boundaries: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, (list, tuple)) or len(entry) < 3:
            continue
        level, title, page = entry[0], str(entry[1] or "").strip(), entry[2]
        try:
            page_index = int(page) - 1
        except (TypeError, ValueError):
            continue
        if page_index < 0 or not title:
            continue
        boundaries.append({"page": page_index, "title": title, "level": int(level)})
    return boundaries


def _edge_lines_of(text: str) -> tuple[str, str]:
    """取页面首行与尾行（各取若干行内首条非空行）。

    Args:
        text: 页面纯文本。

    Returns:
        ``(首行, 尾行)``，缺失侧为空串。
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return "", ""
    return lines[0], lines[-1]


def _page_heading(text: str) -> str:
    """从页面前几行识别章节标题。

    Args:
        text: 页面纯文本。

    Returns:
        命中的标题文本；无命中返回空串。
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines[:_HEADING_SCAN_LINES]:
        if len(line) > _MAX_HEADING_CHARS:
            continue
        if _HEADING_RE.match(line):
            return line
    return ""


def _repeated_lines(
    edge_lines: list[tuple[str, str]],
    page_count: int,
) -> list[dict[str, Any]]:
    """统计跨页重复的首尾行，作为页眉页脚候选。

    Args:
        edge_lines: 每页的 ``(首行, 尾行)`` 列表。
        page_count: 总页数。

    Returns:
        每项含 ``text`` / ``count`` / ``position``，按出现次数降序，最多 10 项。
    """
    counts: dict[tuple[str, str], int] = {}
    for head, tail in edge_lines:
        if head:
            key = ("head", head)
            counts[key] = counts.get(key, 0) + 1
        if tail:
            key = ("tail", tail)
            counts[key] = counts.get(key, 0) + 1

    minimum = max(_MIN_REPEAT_PAGES, math.ceil(page_count * _MIN_REPEAT_RATIO))
    hits = [
        {"position": position, "text": text, "count": count}
        for (position, text), count in counts.items()
        if count >= minimum
    ]
    hits.sort(key=lambda item: -int(item["count"]))
    return hits[:10]
