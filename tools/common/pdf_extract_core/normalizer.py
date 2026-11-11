"""MinerU 原始结果归一化：layout / middle_json / content_list(_v2) → 统一块模型。

设计约定：

1. 页码统一为 0 基 ``page``，``page_offset`` 用于分段解析后的页码校正；
2. 图片块（``image`` / ``figure`` / ``chart``）一律丢弃，仅在
   ``PageInfo.image_count`` 中计数，不保存任何图片路径；
3. 表格同时保留原始 HTML（``Block.table_html``）与展开后的矩形单元格数组
   （``Block.rows``），前者用于渲染，后者用于质量度量；
4. 页眉页脚与页码的清理交给 ``merger.cleanup_blocks``，此处不做重复过滤。
"""

from __future__ import annotations

from typing import Any

from .mineru_payload import (
    find_image_path,
    find_table_html,
    v2_image_path,
    v2_table_html,
    v2_text,
)
from .models import Block, PageInfo
from .table_html import table_html_to_rows

# 页面存在文本层的最小字符数，与本地引擎保持一致
_TEXT_LAYER_MIN_CHARS = 20

# 官方块类型到内部类型的映射；未列出的类型按内容兜底
_TYPE_MAP: dict[str, str] = {
    "text": "text",
    "paragraph": "text",
    "title": "title",
    "heading": "title",
    "table": "table",
    "image": "image",
    "figure": "image",
    "chart": "image",
    "interline_equation": "equation",
    "equation": "equation",
    "inline_formula": "text",
    "inline_equation": "text",
    "list": "text",
    "header": "text",
    "footer": "text",
    "page_number": "text",
    "page_footnote": "text",
    "table_caption": "text",
    "image_caption": "text",
    "table_footnote": "text",
    "reference": "text",
}

# 参与页面字符统计的块类型
_TEXT_KINDS = {"text", "title", "equation"}


def normalize(
    payload: dict[str, Any],
    *,
    page_offset: int = 0,
) -> tuple[list[Block], list[PageInfo]]:
    """把引擎原始结果转换为统一块与页面信息。

    支持四种载荷：``layout.json`` / ``middle_json``（``pdf_info`` / ``pages`` /
    ``page_info``）、包裹形态的 ``content_list`` 与按页分组的 ``content_list_v2``。

    Args:
        payload: 引擎返回的 JSON 字典。
        page_offset: 分段解析时的 0 基页码偏移。

    Returns:
        ``(blocks, pages)``；块按页序与原始阅读顺序排列。

    Raises:
        TypeError: 载荷不是字典。
    """
    if not isinstance(payload, dict):
        raise TypeError(f"归一化载荷必须是字典，实际为 {type(payload).__name__}")

    v2_groups = payload.get("content_list_v2")
    if isinstance(v2_groups, list):
        return _normalize_content_list_v2(v2_groups, page_offset=page_offset)

    items = payload.get("content_list")
    if isinstance(items, list):
        return _normalize_content_list(items, page_offset=page_offset)

    raw_pages = (
        payload.get("pdf_info")
        or payload.get("pages")
        or payload.get("page_info")
        or []
    )
    return _normalize_pages(raw_pages, page_offset=page_offset)


def _normalize_pages(
    raw_pages: list[Any],
    *,
    page_offset: int,
) -> tuple[list[Block], list[PageInfo]]:
    """处理 layout / middle_json 形态（页面级块列表）。

    Args:
        raw_pages: 页面数组。
        page_offset: 页码偏移。

    Returns:
        ``(blocks, pages)``。
    """
    blocks: list[Block] = []
    pages: list[PageInfo] = []

    for fallback_index, raw_page in enumerate(raw_pages):
        if not isinstance(raw_page, dict):
            continue
        page_index = _page_index(raw_page, fallback_index) + page_offset
        raw_blocks = (
            raw_page.get("para_blocks")
            or raw_page.get("preproc_blocks")
            or raw_page.get("blocks")
            or []
        )

        page_blocks: list[Block] = []
        # 页面级 images 列表与图片块可能指向同一批图片，取较大值避免重复计数
        page_images = _page_level_image_count(raw_page)
        dropped_images = 0
        seen_tables: set[str] = set()

        for raw_block in raw_blocks:
            if not isinstance(raw_block, dict):
                continue
            block, is_image = _convert_block(raw_block, page_index=page_index)
            if is_image:
                dropped_images += 1
                continue
            if block is None:
                continue
            if block.is_table:
                seen_tables.add(block.table_html.strip())
            page_blocks.append(block)

        # 少数结果把表格放在页面级列表中，需要补入且避免重复
        page_blocks.extend(_page_level_tables(raw_page, page_index, seen_tables))
        page_blocks.sort(key=lambda item: item.bbox[1] if item.bbox else 0.0)

        blocks.extend(page_blocks)
        pages.append(
            _build_page_info(page_index, page_blocks, max(page_images, dropped_images))
        )

    blocks.sort(key=lambda item: (item.page, item.bbox[1] if item.bbox else 0.0))
    return blocks, pages


def _normalize_content_list(
    items: list[Any],
    *,
    page_offset: int,
) -> tuple[list[Block], list[PageInfo]]:
    """处理 ``content_list.json`` 形态（扁平块数组）。

    Args:
        items: 块数组。
        page_offset: 页码偏移。

    Returns:
        ``(blocks, pages)``。
    """
    blocks: list[Block] = []
    page_blocks: dict[int, list[Block]] = {}
    image_counts: dict[int, int] = {}

    for item in items:
        if not isinstance(item, dict):
            continue
        page_index = _safe_int(item.get("page_idx"), 0) + page_offset
        block, is_image = _convert_block(item, page_index=page_index)
        if is_image:
            image_counts[page_index] = image_counts.get(page_index, 0) + 1
            continue
        if block is None:
            continue
        blocks.append(block)
        page_blocks.setdefault(page_index, []).append(block)

    pages = [
        _build_page_info(index, page_blocks.get(index, []), image_counts.get(index, 0))
        for index in sorted(set(page_blocks) | set(image_counts))
    ]
    return blocks, pages


def _normalize_content_list_v2(
    groups: list[Any],
    *,
    page_offset: int,
) -> tuple[list[Block], list[PageInfo]]:
    """处理按页分组的 ``content_list_v2.json`` 形态。

    Args:
        groups: 外层为页、内层为块的二维数组。
        page_offset: 页码偏移。

    Returns:
        ``(blocks, pages)``。
    """
    blocks: list[Block] = []
    page_blocks: dict[int, list[Block]] = {}
    image_counts: dict[int, int] = {}

    for group_index, group in enumerate(groups):
        if not isinstance(group, list):
            continue
        page_index = group_index + page_offset
        for item in group:
            if not isinstance(item, dict):
                continue
            # 少数版本在块内重复给出 page_idx，优先采用
            if isinstance(item.get("page_idx"), int):
                page_index = item["page_idx"] + page_offset
            block, is_image = _convert_v2_block(item, page_index=page_index)
            if is_image:
                image_counts[page_index] = image_counts.get(page_index, 0) + 1
                continue
            if block is None:
                continue
            blocks.append(block)
            page_blocks.setdefault(page_index, []).append(block)

    pages = [
        _build_page_info(index, page_blocks.get(index, []), image_counts.get(index, 0))
        for index in sorted(set(page_blocks) | set(image_counts))
    ]
    return blocks, pages


def _build_page_info(
    page_index: int,
    page_blocks: list[Block],
    image_count: int,
) -> PageInfo:
    """根据页面块列表构造页级统计。

    Args:
        page_index: 0 基页码。
        page_blocks: 该页内容块。
        image_count: 该页图片数量（已丢弃的图片块计入）。

    Returns:
        ``PageInfo``。
    """
    char_count = sum(len(block.text) for block in page_blocks if block.type in _TEXT_KINDS)
    table_count = sum(1 for block in page_blocks if block.is_table)
    text_layer = char_count >= _TEXT_LAYER_MIN_CHARS
    return PageInfo(
        page=page_index,
        char_count=char_count,
        text_layer=text_layer,
        image_count=image_count,
        table_count=table_count,
        multi_column=False,
        garbled=False,
        garble_flags=[],
        needs_manual_review=not text_layer and image_count > 0,
    )


def _convert_block(
    raw: dict[str, Any],
    *,
    page_index: int,
) -> tuple[Block | None, bool]:
    """把单个原始块转换为 ``Block``。

    Args:
        raw: 原始块字典。
        page_index: 0 基页码。

    Returns:
        ``(块或 None, 是否为图片块)``。
    """
    raw_type = str(raw.get("type") or raw.get("block_type") or "").lower()
    text = _block_text(raw)
    table_html = find_table_html(raw)
    image_path = find_image_path(raw)
    kind = _resolve_kind(raw_type, text=text, table_html=table_html, image_path=image_path)
    return _make_block(raw, kind, text, table_html, page_index=page_index)


def _convert_v2_block(
    raw: dict[str, Any],
    *,
    page_index: int,
) -> tuple[Block | None, bool]:
    """把 ``content_list_v2`` 单个块转换为 ``Block``。

    v2 块形如 ``{type, content: {...}, bbox}``，正文、公式与表格信息位于
    ``content`` 子对象中。

    Args:
        raw: 原始块。
        page_index: 0 基页码。

    Returns:
        ``(块或 None, 是否为图片块)``。
    """
    raw_type = str(raw.get("type") or raw.get("block_type") or "").lower()
    content = raw.get("content")
    text = v2_text(content)
    table_html = v2_table_html(content)
    image_path = v2_image_path(content)
    kind = _resolve_kind(raw_type, text=text, table_html=table_html, image_path=image_path)
    return _make_block(raw, kind, text, table_html, page_index=page_index)


def _make_block(
    raw: dict[str, Any],
    kind: str,
    text: str,
    table_html: str,
    *,
    page_index: int,
) -> tuple[Block | None, bool]:
    """按块类型组装 ``Block``，图片与空块返回 None。

    Args:
        raw: 原始块。
        kind: 已判定的块类型。
        text: 块文本。
        table_html: 表格 HTML。
        page_index: 0 基页码。

    Returns:
        ``(块或 None, 是否为图片块)``。
    """
    if kind == "image":
        return None, True
    if not kind:
        return None, False

    if kind == "table":
        if table_html:
            return (
                Block(
                    type="table",
                    page=page_index,
                    rows=table_html_to_rows(table_html),
                    table_html=table_html,
                    bbox=_bbox(raw),
                ),
                False,
            )
        # 表格结构缺失时保留可读文本，避免内容丢失
        if not text:
            return None, False
        kind = "text"

    if not text:
        return None, False
    level = _title_level(raw) if kind == "title" else 0
    return Block(type=kind, page=page_index, text=text, level=level, bbox=_bbox(raw)), False


def _resolve_kind(
    raw_type: str,
    *,
    text: str,
    table_html: str,
    image_path: str,
) -> str:
    """确定块类型，类型缺失时按内容兜底。

    Args:
        raw_type: 官方块类型（小写）。
        text: 块文本。
        table_html: 表格 HTML。
        image_path: 图片路径（仅用于类型推断，不保存）。

    Returns:
        内部块类型；无法判定时返回空串。
    """
    kind = _TYPE_MAP.get(raw_type, "")
    if kind:
        return kind
    if table_html:
        return "table"
    if image_path:
        return "image"
    if text:
        return "text"
    return ""


def _block_text(raw: dict[str, Any]) -> str:
    """提取块文本：优先 ``text``，其次拼接 ``lines`` / ``spans``。

    Args:
        raw: 原始块。

    Returns:
        去除首尾空白的文本。
    """
    direct = raw.get("text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()

    pieces: list[str] = []
    for line in raw.get("lines") or []:
        if not isinstance(line, dict):
            continue
        piece = "".join(
            str(span.get("content") or span.get("text") or "")
            for span in line.get("spans") or []
            if isinstance(span, dict)
        ).strip()
        if piece:
            pieces.append(piece)
    return "\n".join(pieces).strip()


def _page_level_tables(
    raw_page: dict[str, Any],
    page_index: int,
    seen: set[str],
) -> list[Block]:
    """补入页面级表格列表，避免与块内表格重复。

    Args:
        raw_page: 原始页面。
        page_index: 0 基页码。
        seen: 已存在的表格 HTML 集合。

    Returns:
        新表格块列表。
    """
    blocks: list[Block] = []
    for item in raw_page.get("tables") or []:
        if not isinstance(item, dict):
            continue
        html = find_table_html(item)
        if not html or html.strip() in seen:
            continue
        seen.add(html.strip())
        blocks.append(
            Block(
                type="table",
                page=page_index,
                rows=table_html_to_rows(html),
                table_html=html,
                bbox=_bbox(item),
            )
        )
    return blocks


def _page_level_image_count(raw_page: dict[str, Any]) -> int:
    """统计页面级图片列表长度。

    Args:
        raw_page: 原始页面。

    Returns:
        图片个数。
    """
    items = raw_page.get("images")
    return len(items) if isinstance(items, list) else 0


def _page_index(raw_page: dict[str, Any], fallback: int) -> int:
    """读取页面索引，兼容多种命名。

    Args:
        raw_page: 原始页面。
        fallback: 缺失时的兜底序号。

    Returns:
        0 基页码。
    """
    for key in ("page_idx", "page_no", "page_num", "index"):
        value = raw_page.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return fallback


def _safe_int(value: Any, default: int) -> int:
    """安全转换整数，失败时回退默认值。

    Args:
        value: 待转换值。
        default: 兜底值。

    Returns:
        整数值。
    """
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _bbox(raw: dict[str, Any]) -> tuple[float, float, float, float]:
    """读取并校验 bbox。

    Args:
        raw: 原始块。

    Returns:
        四元组；缺失或非法时为全零。
    """
    bbox = raw.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) >= 4:
        try:
            values = tuple(float(value) for value in bbox[:4])
        except (TypeError, ValueError):
            return (0.0, 0.0, 0.0, 0.0)
        return values  # type: ignore[return-value]
    return (0.0, 0.0, 0.0, 0.0)


def _title_level(raw: dict[str, Any]) -> int:
    """读取并约束标题层级。

    Args:
        raw: 原始块。

    Returns:
        1~6 的层级。
    """
    try:
        level = int(raw.get("level") or raw.get("text_level") or 1)
    except (TypeError, ValueError):
        level = 1
    return max(1, min(level, 6))
