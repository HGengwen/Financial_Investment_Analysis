"""PDF 提取的数据模型。

本模块只定义纯数据结构，不含解析逻辑，供引擎、合并器与导出器共享，
避免各层之间通过裸字典传递字段而导致契约漂移。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# 页面坐标框：(x0, y0, x1, y1)，单位为 PDF point
BBox = tuple[float, float, float, float]


@dataclass(slots=True)
class Block:
    """文档中的一个内容块。

    Attributes:
        type: 块类型，取值 ``text`` / ``title`` / ``table`` / ``equation``。
        page: 块所在页的 0 索引页号。
        text: 文本内容（表格块为空）。
        level: 标题层级，从 1 开始；非标题块为 0。
        rows: 表格单元格二维数组（表格块专用）。
        table_html: 表格原始 HTML（表格块专用，优先用于渲染）。
        bbox: 块在页面上的坐标框。
        rotated: 所在页是否带页面旋转（用于"旋转表格"统计）。
    """

    type: str
    page: int
    text: str = ""
    level: int = 0
    rows: list[list[str]] = field(default_factory=list)
    table_html: str = ""
    bbox: BBox = (0.0, 0.0, 0.0, 0.0)
    rotated: bool = False

    @property
    def is_table(self) -> bool:
        """是否为表格块。"""
        return self.type == "table"


@dataclass(slots=True)
class PageInfo:
    """单页的解析与质量信息。

    Attributes:
        page: 0 索引页号。
        char_count: 文本层字符数。
        text_layer: 是否存在文本层（字符数达到阈值）。
        image_count: 页面图片数量（仅统计，不导出像素）。
        table_count: 识别到的表格数量。
        multi_column: 是否检测到多栏排版。
        garbled: 页面文本是否疑似乱码。
        garble_flags: 乱码判据命中项。
        needs_manual_review: 是否需要人工复核（乱码或纯图片页）。
    """

    page: int
    char_count: int = 0
    text_layer: bool = False
    image_count: int = 0
    table_count: int = 0
    multi_column: bool = False
    garbled: bool = False
    garble_flags: list[str] = field(default_factory=list)
    needs_manual_review: bool = False


@dataclass(slots=True)
class Document:
    """一次提取得到的结构化文档。

    Attributes:
        source: 源 PDF 路径。
        page_count: PDF 总页数。
        pages: 参与本次提取的页级信息。
        blocks: 按页序排列的内容块。
        title: 文档标题（优先取 PDF 元数据，其次取首个一级标题）。
        pdf_type: 分类结果，``text_based`` / ``mixed`` / ``scanned``。
        warnings: 提取过程中的告警信息。
        merges: 跨页表格合并记录，每项形如
            ``{"pages": [p, p+1], "rows": 行数, "cols": 列数}``（页码 0 索引）。
    """

    source: Path
    page_count: int
    pages: list[PageInfo] = field(default_factory=list)
    blocks: list[Block] = field(default_factory=list)
    title: str = ""
    pdf_type: str = "text_based"
    warnings: list[str] = field(default_factory=list)
    merges: list[dict] = field(default_factory=list)

    def text_content(self) -> str:
        """按块顺序拼接纯文本（表格块以单元格文本占位）。

        Returns:
            以空行分隔的文档纯文本。
        """
        parts: list[str] = []
        for block in self.blocks:
            if block.is_table:
                parts.append("\n".join(" | ".join(row) for row in block.rows))
            elif block.text:
                parts.append(block.text)
        return "\n\n".join(parts)

    def pages_with_tables(self) -> list[int]:
        """返回包含表格的页码列表（升序）。"""
        return sorted({block.page for block in self.blocks if block.is_table})

    def pages_with_columns(self) -> list[int]:
        """返回检测到多栏排版的页码列表（升序）。"""
        return sorted({info.page for info in self.pages if info.multi_column})

    def garble_pages(self) -> list[int]:
        """返回疑似乱码的页码列表（升序）。"""
        return sorted({info.page for info in self.pages if info.garbled})


@dataclass(slots=True)
class Classification:
    """轻量分类结果，兼容旧版 ``PdfClassification`` 字段。

    Attributes:
        pdf_type: ``text_based`` / ``mixed`` / ``scanned``。
        page_count: 总页数。
        pages_needing_ocr: 建议改用云端解析的页码（扫描页 / 无可信文本层页）。
        confidence: 分类置信度，0~1。
        encrypted: 是否加密。
        garbled_pages: 疑似乱码页码。
        text_pages: 有文本层的页码。
    """

    pdf_type: str
    page_count: int
    pages_needing_ocr: list[int] = field(default_factory=list)
    confidence: float = 0.0
    encrypted: bool = False
    garbled_pages: list[int] = field(default_factory=list)
    text_pages: list[int] = field(default_factory=list)


@dataclass(slots=True)
class TableMetrics:
    """单个表格的结构指标。

    Attributes:
        rows: 行数。
        cols: 众数列数。
        col_consistency: 列一致性（列数等于众数列数的行占比），0~1。
        empty_ratio: 空单元格占比，0~1。
        numeric_ratio: 数值型单元格占非空单元格的比例，0~1。
        merged_cells: 合并单元格数量（来自 HTML 的 rowspan/colspan ≥2）。
        valid: 是否通过质量门槛（列一致性达标且空值率未超阈值）。
    """

    rows: int = 0
    cols: int = 0
    col_consistency: float = 1.0
    empty_ratio: float = 0.0
    numeric_ratio: float = 0.0
    merged_cells: int = 0
    valid: bool = True


@dataclass(slots=True)
class PageQuality:
    """单页的质量度量与复核路由。

    Attributes:
        page: 0 索引页号。
        chars: 文本层字符数。
        images: 页面图片数量（仅统计）。
        tables: 本页表格数量。
        empty_ratio: 本页表格平均空值率。
        col_consistency: 本页表格平均列一致性。
        route: 路由结果，``keep`` / ``review`` / ``reparse``。
        note: 路由说明。
    """

    page: int
    chars: int = 0
    images: int = 0
    tables: int = 0
    empty_ratio: float = 0.0
    col_consistency: float = 1.0
    route: str = "keep"
    note: str = ""


@dataclass(slots=True)
class RawParseResult:
    """引擎返回的原始解析结果（归一化前的中间态）。

    Attributes:
        payload_kind: 命中的结构类型，``layout`` / ``middle_json`` /
            ``content_list_v2`` / ``content_list`` / ``local``。
        blocks: 归一化后的内容块。
        page_count: 本次解析覆盖的页数。
        warnings: 解析过程中的告警。
    """

    payload_kind: str = ""
    blocks: list[Block] = field(default_factory=list)
    page_count: int = 0
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ExtractionResult:
    """引擎提取结果，携带引擎与降级元信息。

    Attributes:
        doc: 结构化文档。
        engine: 实际使用的引擎名（``local`` / ``mineru``）。
        degraded: 是否发生降级。
        degraded_reason: 降级原因。
        elapsed_ms: 提取耗时（毫秒）。
        settings_snapshot: 关键配置快照，便于质量报告记录。
        task_id: 云端任务 ID（本地引擎为空串）。
        reparse_pages: 页级重解析记录，每项形如
            ``{"page": 0 索引页号, "reason": 说明}``；本地降级恒为空。
        retries: 云端请求重试记录，每项形如
            ``{"stage", "attempt", "status", "delay_s", "error"}``；本地引擎为空。
    """

    doc: Document
    engine: str
    degraded: bool = False
    degraded_reason: str = ""
    elapsed_ms: int = 0
    settings_snapshot: dict[str, object] = field(default_factory=dict)
    task_id: str = ""
    reparse_pages: list[dict] = field(default_factory=list)
    retries: list[dict] = field(default_factory=list)


@dataclass(slots=True)
class MarkdownResult:
    """Markdown 提取结果，兼容旧版 ``PdfResult`` 字段。"""

    markdown: str
    title: str | None
    pages_with_tables: list[int] = field(default_factory=list)
    pages_with_columns: list[int] = field(default_factory=list)
    processing_time_ms: int = 0
    confidence: float = 1.0
    engine: str = "local"
    degraded: bool = False
