"""本地表格识别：线条策略 + 残余区域文本策略，按 bbox 去重。

线条策略（``strategy="lines"``）对有框线的表格准确，但会漏掉只有横线或无框线
的表格；文本策略（``strategy="text"``）会把整页版面聚合成一张布局表，直接整页
调用会与线条策略结果重复。因此本模块只在表格之间的空白带内补做文本策略，
再按 bbox 去重，兼顾召回与整洁。
"""

from __future__ import annotations

from typing import Any

from ..models import BBox

# 表格候选去重：bbox IoU 阈值
_TABLE_DUP_IOU = 0.6
# 文本策略表格的最小非空占比、多单元格行占比，以及散文单元格占比上限
_TABLE_MIN_FILL = 0.5
_TABLE_MIN_MULTI_CELL_ROW = 0.6
_PROSE_CELL_LEN = 20
_PROSE_CELL_RATIO = 0.35
# 文本策略区域：纵向间隔达该值即视为不同表格区域（point）
_GROUP_GAP = 12.0
# 单个区域最小高度（point）与单页最多扫描区域数（控制大文档耗时）
_MIN_BAND_HEIGHT = 25.0
_MAX_TEXT_BANDS = 6
# 区域文本形态预判：最少文本块数、短行阈值与短行占比
_MIN_BAND_BLOCKS = 3
_MAX_LABEL_LINE = 25
_MIN_SHORT_BLOCK_RATIO = 0.6
# 包含判定的边界容差（point）
_CONTAIN_TOL = 2.0
# 区域内矢量绘图数量上限：超过视为图表区，不做表格识别
_MAX_BAND_DRAWINGS = 20


def clean_rows(raw_rows: list[list[str | None]]) -> list[list[str]]:
    """清洗表格单元格并去除全空行列。

    Args:
        raw_rows: ``Table.extract()`` 的原始结果。

    Returns:
        规整后的二维数组；不满足最小表格规模（≥2 行 ≥2 列）时返回空列表。
    """
    rows: list[list[str]] = []
    for raw in raw_rows:
        cells = [("" if cell is None else str(cell).strip()) for cell in raw]
        if any(cells):
            rows.append(cells)
    if len(rows) < 2:
        return []

    width = max(len(row) for row in rows)
    if width < 2:
        return []
    rows = [row + [""] * (width - len(row)) for row in rows]

    keep = [index for index in range(width) if any(row[index] for row in rows)]
    if len(keep) < 2:
        return []
    return [[row[index] for index in keep] for row in rows]


def _filled_cells(rows: list[list[str]]) -> list[str]:
    """取表格中的非空单元格。

    Args:
        rows: 单元格二维数组。

    Returns:
        非空单元格文本列表。
    """
    return [cell for row in rows for cell in row if cell]


def _bbox_iou(left: BBox, right: BBox) -> float:
    """计算两个坐标框的交并比。

    Args:
        left: 坐标框 A。
        right: 坐标框 B。

    Returns:
        IoU；无交集时为 0。
    """
    width = min(left[2], right[2]) - max(left[0], right[0])
    height = min(left[3], right[3]) - max(left[1], right[1])
    if width <= 0 or height <= 0:
        return 0.0
    inter = width * height
    union = (
        (left[2] - left[0]) * (left[3] - left[1])
        + (right[2] - right[0]) * (right[3] - right[1])
        - inter
    )
    return inter / union if union > 0 else 0.0


def _is_duplicate(left: BBox, right: BBox) -> bool:
    """判断两个表格候选是否指向同一表格区域。

    IoU 达阈值，或任一方完全包含另一方（带容差）即视为重复。

    Args:
        left: 坐标框 A。
        right: 坐标框 B。

    Returns:
        重复时为 True。
    """
    contained = any(
        outer[0] - _CONTAIN_TOL <= inner[0]
        and outer[1] - _CONTAIN_TOL <= inner[1]
        and inner[2] <= outer[2] + _CONTAIN_TOL
        and inner[3] <= outer[3] + _CONTAIN_TOL
        for outer, inner in ((left, right), (right, left))
    )
    return contained or _bbox_iou(left, right) >= _TABLE_DUP_IOU


def is_low_quality(rows: list[list[str]]) -> bool:
    """判断表格是否属于版面噪声（过稀疏、散行或散文列）。

    Args:
        rows: 清洗后的单元格二维数组。

    Returns:
        非空占比低于阈值、多单元格行不足六成、或长文本单元格占比过高时为 True。
    """
    cells = _filled_cells(rows)
    total = sum(len(row) for row in rows)
    if not total or len(cells) / total < _TABLE_MIN_FILL:
        return True
    multi_cell_rows = sum(1 for row in rows if sum(1 for cell in row if cell) >= 2)
    if multi_cell_rows / len(rows) < _TABLE_MIN_MULTI_CELL_ROW:
        return True
    prose = sum(1 for cell in cells if len(cell) > _PROSE_CELL_LEN)
    return prose / len(cells) > _PROSE_CELL_RATIO


def _find_tables(page: Any, **kwargs: Any) -> list[Any]:
    """安全调用 ``page.find_tables``，异常时返回空列表，避免中断整页解析。

    Args:
        page: PyMuPDF 页面对象。
        **kwargs: ``strategy`` / ``clip`` 等识别参数。

    Returns:
        表格对象列表。
    """
    try:
        return list(page.find_tables(**kwargs).tables)
    except Exception:  # noqa: BLE001  PyMuPDF 表格识别异常类型不稳定
        return []


def _block_inside(y0: float, y1: float, rects: list[BBox]) -> bool:
    """判断文本块中心是否落在已识别表格内。

    Args:
        y0: 块上边界。
        y1: 块下边界。
        rects: 已识别表格的坐标框列表。

    Returns:
        中心落在任一表格纵向范围内时为 True。
    """
    center = (y0 + y1) / 2
    return any(rect[1] - _CONTAIN_TOL <= center <= rect[3] + _CONTAIN_TOL for rect in rects)


def _looks_tabular(blocks: list[tuple[float, float, int]]) -> bool:
    """粗略判断一组文本块是否呈标签式（而非成段正文）。

    成段正文下文本策略只会产出错位的"布局表"，因此仅当区域内以短行文本块为主
    时才继续识别，避免大文档耗时膨胀。

    Args:
        blocks: ``(y0, y1, 最长行字符数)`` 列表。

    Returns:
        判定为疑似表格区域时为 True。
    """
    if len(blocks) < _MIN_BAND_BLOCKS:
        return False
    short = sum(1 for item in blocks if item[2] <= _MAX_LABEL_LINE)
    return short / len(blocks) >= _MIN_SHORT_BLOCK_RATIO


def _drawing_count(page: Any, band: Any) -> int:
    """统计与区域相交的矢量绘图数量。

    图表（柱状/折线/饼图）由大量矢量路径构成，其标签文本易被误识别为表格。
    用绘图密度作为图表区判据，比图片计数更可靠——财报图表多为矢量绘制。

    Args:
        page: PyMuPDF 页面对象。
        band: 裁剪矩形。

    Returns:
        与区域相交的绘图数量；接口异常时返回 0（不阻断识别）。
    """
    import fitz  # noqa: PLC0415  局部导入，避免模块级依赖

    try:
        rects = [fitz.Rect(item["rect"]) for item in page.get_drawings()]
    except Exception:  # noqa: BLE001  PyMuPDF 绘图接口异常类型不稳定
        return 0
    return sum(1 for rect in rects if abs((rect & band).get_area()) > 0)


def _text_bands(page: Any, rects: list[BBox]) -> list[Any]:
    """按纵向空白带切分文本块，得到表格候选区域。

    整页版面一次性交给文本策略会合并成一张大表（如"公司信息"页的 5 张小表被
    合并为 1 张 36 行表），因此先按文本块之间的纵向间隔切段，再逐段识别；
    已由线条策略覆盖的区域与图表区直接跳过。

    Args:
        page: PyMuPDF 页面对象。
        rects: 已识别表格的坐标框列表。

    Returns:
        按自上而下排列、至多 ``_MAX_TEXT_BANDS`` 个裁剪矩形。
    """
    import fitz  # noqa: PLC0415  局部导入，避免模块级依赖

    width = float(page.rect.width)
    blocks = [
        item for item in _text_blocks(page) if not _block_inside(item[0], item[1], rects)
    ]
    if not blocks:
        return []

    groups: list[list[tuple[float, float, int]]] = []
    for block in sorted(blocks, key=lambda item: item[0]):
        if groups and block[0] - groups[-1][-1][1] < _GROUP_GAP:
            groups[-1].append(block)
        else:
            groups.append([block])

    bands: list[Any] = []
    for group in groups:
        top = min(item[0] for item in group)
        bottom = max(item[1] for item in group)
        if bottom - top < _MIN_BAND_HEIGHT or not _looks_tabular(group):
            continue
        band = fitz.Rect(0.0, top - 2.0, width, bottom + 2.0)
        if _drawing_count(page, band) >= _MAX_BAND_DRAWINGS:
            continue
        bands.append(band)
    return bands[:_MAX_TEXT_BANDS]


def _text_blocks(page: Any) -> list[tuple[float, float, int]]:
    """提取页面文本块的位置与最长行长度，供表格形态预判。

    Args:
        page: PyMuPDF 页面对象。

    Returns:
        ``(y0, y1, 最长行字符数)`` 列表。
    """
    blocks: list[tuple[float, float, int]] = []
    for block in page.get_text("blocks"):
        if block[6] != 0:
            continue
        longest = max(
            (len(line.strip()) for line in block[4].splitlines() if line.strip()), default=0
        )
        blocks.append((float(block[1]), float(block[3]), longest))
    return blocks


def collect_tables(page: Any) -> list[tuple[BBox, list[list[str]]]]:
    """识别单页表格：线条策略 + 残余区域文本策略，按 bbox 去重并排序。

    Args:
        page: PyMuPDF 页面对象。

    Returns:
        ``(bbox, 单元格数组)`` 列表，已去重并按自上而下、自左而右排序。
    """
    candidates: list[tuple[BBox, list[list[str]]]] = []
    for table in _find_tables(page):
        cleaned = clean_rows(table.extract())
        if cleaned:
            candidates.append((tuple(float(value) for value in table.bbox), cleaned))

    bands = _text_bands(page, [bbox for bbox, _ in candidates])
    for band in bands:
        for table in _find_tables(page, clip=band, strategy="text"):
            cleaned = clean_rows(table.extract())
            if cleaned and not is_low_quality(cleaned):
                candidates.append((tuple(float(value) for value in table.bbox), cleaned))

    kept: list[tuple[BBox, list[list[str]]]] = []
    for bbox, rows in candidates:
        for index, (other_bbox, other_rows) in enumerate(kept):
            if _is_duplicate(bbox, other_bbox):
                # 同一区域的重复识别，保留单元格更多的一张
                if len(_filled_cells(rows)) > len(_filled_cells(other_rows)):
                    kept[index] = (bbox, rows)
                break
        else:
            kept.append((bbox, rows))
    return sorted(kept, key=lambda item: (item[0][1], item[0][0]))
