"""本地引擎：PyMuPDF 文本层 + 表格识别（无 OCR）。

定位是云端不可用时的降级路径：
- 不渲染页面、不导出图片、不做 OCR；
- 页面无文本层时明确告警，提示改用云端引擎；
- 表格使用 PyMuPDF ``find_tables`` 还原为单元格数组。
"""

from __future__ import annotations

import re
import statistics
import time
from pathlib import Path
from typing import Any

from ..config import Settings
from ..models import Block, Classification, Document, ExtractionResult, PageInfo
from ..quality import detect_garbled
from .base import EngineError, EngineProtocol, EngineUnavailable
from .table_detect import collect_tables

# 判定页面存在文本层的最小字符数
_TEXT_LAYER_MIN_CHARS = 20
# 表格与文本块重叠面积占比阈值，超过则丢弃文本块避免重复
_TABLE_OVERLAP_RATIO = 0.5
# 标题编号形式：第X章 / 一、 / 1.2.3
_HEADING_NO_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百零〇]+[章节]|[一二三四五六七八九十]+、|\d+(?:\.\d+){1,3}\s)"
)


def _load_fitz() -> Any:
    """延迟导入 PyMuPDF，缺失时给出可执行提示。

    Returns:
        ``fitz`` 模块。

    Raises:
        EngineUnavailable: 未安装 PyMuPDF。
    """
    try:
        import fitz  # noqa: PLC0415  # 延迟导入，避免无依赖时模块级失败
    except ImportError as exc:
        raise EngineUnavailable(
            "缺少 PyMuPDF，请执行 pip install pymupdf",
            fallback_cmd="pip install pymupdf",
        ) from exc
    return fitz


def _open_document(pdf_path: Path) -> Any:
    """打开 PDF 并校验存在性与加密状态。

    Args:
        pdf_path: PDF 路径。

    Returns:
        PyMuPDF Document 对象。

    Raises:
        FileNotFoundError: 文件不存在。
        EngineError: 文件加密或无法打开。
    """
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF 文件不存在: {path}")
    fitz = _load_fitz()
    try:
        doc = fitz.open(str(path))
    except Exception as exc:  # noqa: BLE001  PyMuPDF 异常类型不稳定
        raise EngineError(f"无法打开 PDF: {exc}") from exc
    if doc.needs_pass:
        doc.close()
        raise EngineError("PDF 已加密，无法提取；请先解除密码保护")
    return doc


def _iter_selected(page_count: int, pages: list[int] | None) -> list[int]:
    """规范化页码选择。

    Args:
        page_count: 总页数。
        pages: 0 索引页码列表或 ``None``。

    Returns:
        升序去重后的合法页码列表。
    """
    if pages is None:
        return list(range(page_count))
    return sorted({index for index in pages if 0 <= index < page_count})


def _block_text(block: dict[str, Any]) -> str:
    """拼接文本块的各 span 内容。

    Args:
        block: ``get_text("dict")`` 中的文本块。

    Returns:
        以换行分隔的块文本。
    """
    lines: list[str] = []
    for line in block.get("lines", []):
        text = "".join(span.get("text", "") for span in line.get("spans", []))
        if text.strip():
            lines.append(text)
    return "\n".join(lines)


def _median_font_size(blocks: list[dict[str, Any]]) -> float:
    """计算页面字符尺寸中位数，用于推断标题层级。

    Args:
        blocks: ``get_text("dict")`` 的块列表。

    Returns:
        字号中位数，无法计算时返回 0。
    """
    sizes = [
        float(span.get("size", 0))
        for block in blocks
        if block.get("type") == 0
        for line in block.get("lines", [])
        for span in line.get("spans", [])
        if span.get("text", "").strip()
    ]
    return statistics.median(sizes) if sizes else 0.0


def _heading_level(block: dict[str, Any], text: str, median: float) -> int:
    """推断文本块是否标题及其层级。

    Args:
        block: 文本块。
        text: 块文本。
        median: 页面字号中位数。

    Returns:
        标题层级（1/2/3），非标题返回 0。
    """
    sizes = [
        float(span.get("size", 0))
        for line in block.get("lines", [])
        for span in line.get("spans", [])
        if span.get("text", "").strip()
    ]
    max_size = max(sizes) if sizes else 0.0
    if len(text) <= 60 and median > 0:
        if max_size >= median * 1.35:
            return 1
        if max_size >= median * 1.18:
            return 2
    if len(text) <= 40 and _HEADING_NO_RE.match(text):
        return 3
    return 0


def _rect_overlap_ratio(inner: Any, outer: Any) -> float:
    """计算矩形交集占 ``inner`` 面积的比例。

    Args:
        inner: 文本块矩形。
        outer: 表格矩形。

    Returns:
        0~1 的比例。
    """
    import fitz  # noqa: PLC0415  局部导入，避免模块级依赖

    overlap = fitz.Rect(inner) & fitz.Rect(outer)
    if overlap.is_empty:
        return 0.0
    area = abs(fitz.Rect(inner).get_area())
    return abs(overlap.get_area()) / area if area else 0.0


def _detect_multi_column(rects: list[Any], page_width: float) -> bool:
    """基于左右分栏块簇判断多栏排版。

    仅当页面左右两侧各存在至少 3 个文本块、且两簇水平分离并纵向重叠时，
    才判定为多栏，避免相邻文本块造成大面积误报。

    Args:
        rects: 文本块矩形列表。
        page_width: 页面宽度。

    Returns:
        是否检测到多栏。
    """
    if len(rects) < 6:
        return False
    middle = page_width / 2
    left = [rect for rect in rects if rect[2] <= middle]
    right = [rect for rect in rects if rect[0] >= middle]
    if len(left) < 3 or len(right) < 3:
        return False
    if min(rect[0] for rect in right) - max(rect[2] for rect in left) < page_width * 0.05:
        return False
    left_top, left_bottom = min(rect[1] for rect in left), max(rect[3] for rect in left)
    right_top, right_bottom = min(rect[1] for rect in right), max(rect[3] for rect in right)
    return min(left_bottom, right_bottom) - max(left_top, right_top) > 0


def _page_blocks(
    page: Any,
    page_index: int,
    enable_table: bool,
) -> tuple[list[Block], int, bool]:
    """解析单页内容块。

    Args:
        page: PyMuPDF 页面对象。
        page_index: 0 索引页号。
        enable_table: 是否启用表格识别。

    Returns:
        ``(内容块列表, 表格数量, 是否多栏)``。
    """
    raw = page.get_text("dict")
    raw_blocks = raw.get("blocks", [])
    median = _median_font_size(raw_blocks)
    page_width = float(page.rect.width)
    # 页面旋转（0/90/180/270）用于"旋转表格"统计
    rotated = int(getattr(page, "rotation", 0) or 0) % 360 != 0

    table_blocks: list[Block] = []
    table_rects: list[Any] = []
    if enable_table:
        for bbox, rows in collect_tables(page):
            table_blocks.append(
                Block(type="table", page=page_index, rows=rows, bbox=bbox, rotated=rotated)
            )
            table_rects.append(bbox)

    text_blocks: list[Block] = []
    rects: list[Any] = []
    for block in raw_blocks:
        if block.get("type") != 0:
            continue
        text = _block_text(block).strip()
        if not text:
            continue
        bbox = tuple(float(value) for value in block.get("bbox", (0, 0, 0, 0)))
        if any(_rect_overlap_ratio(bbox, table_rect) > _TABLE_OVERLAP_RATIO for table_rect in table_rects):
            continue
        level = _heading_level(block, text, median)
        block_type = "title" if level else "text"
        text_blocks.append(Block(type=block_type, page=page_index, text=text, level=level, bbox=bbox))
        rects.append(bbox)

    multi_column = _detect_multi_column(rects, page_width)
    blocks = sorted(text_blocks + table_blocks, key=lambda item: (round(item.bbox[1], 1), item.bbox[0]))
    return blocks, len(table_blocks), multi_column


def classify(pdf_path: Path) -> Classification:
    """对 PDF 做轻量分类，不解析表格。

    Args:
        pdf_path: PDF 路径。

    Returns:
        分类结果。
    """
    try:
        doc = _open_document(pdf_path)
    except EngineError as exc:
        if "加密" in str(exc):
            return Classification(pdf_type="scanned", page_count=0, encrypted=True)
        raise
    try:
        page_count = doc.page_count
        text_pages: list[int] = []
        needing: list[int] = []
        garbled: list[int] = []
        for index in range(page_count):
            page = doc[index]
            text = page.get_text("text").strip()
            image_count = len(page.get_images(full=True))
            if len(text) >= _TEXT_LAYER_MIN_CHARS:
                text_pages.append(index)
                is_garbled, _ = detect_garbled(text)
                if is_garbled:
                    garbled.append(index)
            elif image_count > 0:
                needing.append(index)
    finally:
        doc.close()

    ratio = len(text_pages) / page_count if page_count else 0.0
    if ratio < 0.1:
        pdf_type, confidence = "scanned", 0.85
    elif ratio < 0.9:
        pdf_type, confidence = "mixed", 0.8
    else:
        pdf_type, confidence = "text_based", 0.95

    return Classification(
        pdf_type=pdf_type,
        page_count=page_count,
        pages_needing_ocr=needing,
        confidence=confidence,
        encrypted=False,
        garbled_pages=garbled,
        text_pages=text_pages,
    )


def extract_text_layer(pdf_path: Path, pages: list[int] | None = None) -> str:
    """直接读取文本层（不做表格识别），用于纯文本场景。

    Args:
        pdf_path: PDF 路径。
        pages: 0 索引页码列表或 ``None``。

    Returns:
        以空行分隔的文本。
    """
    doc = _open_document(pdf_path)
    try:
        selected = _iter_selected(doc.page_count, pages)
        chunks = [doc[index].get_text("text").strip() for index in selected]
    finally:
        doc.close()
    return "\n\n".join(chunk for chunk in chunks if chunk)


def _format_pages(pages: list[int], limit: int = 10) -> str:
    """格式化页码列表为可读字符串。

    Args:
        pages: 0 索引页码列表。
        limit: 最多展示的页数。

    Returns:
        形如 ``第 1、3、5 页`` 或 ``第 1、2、3 等 17 页`` 的字符串。
    """
    human = "、".join(str(index + 1) for index in pages[:limit])
    if len(pages) > limit:
        return f"第 {human} 等 {len(pages)} 页"
    return f"第 {human} 页"


class LocalEngine(EngineProtocol):
    """基于 PyMuPDF 的本地引擎。"""

    name = "local"

    def extract(
        self,
        pdf_path: Path,
        settings: Settings,
        pages: list[int] | None = None,
        profile: dict[str, Any] | None = None,
    ) -> ExtractionResult:
        """提取结构化内容。

        本地降级路径不读取 ``profile``，也不判断 ``allow_chunking`` /
        ``allow_reparse``：这三项仅在云端真实链路（``engine=mineru``）生效。

        Args:
            pdf_path: PDF 路径。
            settings: 运行配置。
            pages: 0 索引页码列表或 ``None``。
            profile: 阶段一预检档案（本地引擎忽略）。

        Returns:
            结构化提取结果。

        Raises:
            EngineError: PDF 加密或无法解析。
        """
        del profile  # 本地路径明确不消费预检档案
        started = time.perf_counter()
        doc = _open_document(pdf_path)
        try:
            selected = _iter_selected(doc.page_count, pages)
            blocks: list[Block] = []
            infos: list[PageInfo] = []

            for index in selected:
                page = doc[index]
                text = page.get_text("text").strip()
                image_count = len(page.get_images(full=True))
                page_blocks, table_count, multi_column = _page_blocks(
                    page, index, settings.enable_table
                )
                garbled, flags = detect_garbled(text, settings.language)
                has_text_layer = len(text) >= _TEXT_LAYER_MIN_CHARS
                infos.append(
                    PageInfo(
                        page=index,
                        char_count=len(text),
                        text_layer=has_text_layer,
                        image_count=image_count,
                        table_count=table_count,
                        multi_column=multi_column,
                        garbled=garbled,
                        garble_flags=flags,
                        needs_manual_review=garbled or (not has_text_layer and image_count > 0),
                    )
                )
                blocks.extend(page_blocks)

            page_count = doc.page_count
            metadata_title = (doc.metadata or {}).get("title") or ""
        finally:
            doc.close()

        text_pages = [info.page for info in infos if info.text_layer]
        ratio = len(text_pages) / len(infos) if infos else 0.0
        if ratio < 0.1:
            pdf_type = "scanned"
        elif ratio < 0.9:
            pdf_type = "mixed"
        else:
            pdf_type = "text_based"

        title = re.sub(r"\s+", " ", metadata_title).strip()
        if not title:
            # 元数据无标题时回退到首个标题块，同样归一空白避免标题含换行
            fallback = next(
                (block.text for block in blocks if block.type == "title" and block.text.strip()),
                Path(pdf_path).stem,
            )
            title = re.sub(r"\s+", " ", fallback).strip()

        warnings: list[str] = []
        no_layer = [info.page for info in infos if not info.text_layer and info.image_count > 0]
        garbled_pages = [info.page for info in infos if info.garbled]
        if no_layer:
            warnings.append(
                f"{_format_pages(no_layer)}无文本层，本地引擎无法还原，建议改用 --engine mineru"
            )
        if garbled_pages:
            warnings.append(
                f"{_format_pages(garbled_pages)}疑似乱码，建议改用 --engine mineru 复核"
            )

        document = Document(
            source=Path(pdf_path),
            page_count=page_count,
            pages=infos,
            blocks=blocks,
            title=title,
            pdf_type=pdf_type,
            warnings=warnings,
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return ExtractionResult(
            doc=document,
            engine=self.name,
            elapsed_ms=elapsed_ms,
            settings_snapshot={
                "language": settings.language,
                "enable_table": settings.enable_table,
                "enable_formula": settings.enable_formula,
            },
        )
