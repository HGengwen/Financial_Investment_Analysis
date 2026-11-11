"""块级清理、块排序与跨页表格合并。

顺序约定：``cleanup_blocks`` → ``deduplicate_tables`` → ``sort_blocks`` →
``merge_cross_page_tables``。``cleanup_blocks`` 只处理文本块（表格块原样保留），
因此不会误删续页表格所需的表头行；合并阶段统一使用页码 + bbox 判断"页尾接页首"。
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict

from .models import Block

# 纯页码行：第 5 页 / 5-12 / 5/12 / 单独数字
_PAGE_NO_RE = re.compile(
    r"^\s*(?:第\s*\d+\s*页(?:\s*[/，,]?\s*共\s*\d+\s*页)?|[-—–]\s*\d+\s*[-—–]|\d{1,3}\s*/\s*\d{1,3}|\d{1,4})\s*$"
)
# 参与重复行统计的最大行长度，过长视为正文
_MAX_LINE_LEN = 40
_MIN_PAGES = 4
# 续页表头相似度下限，低于该值视为新表而非续表
_HEADER_SIMILARITY = 0.8
# 参与表头归一化时剔除的标点与空白
_HEADER_STRIP_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def _normalize(line: str) -> str:
    """折叠空白，作为重复行比较键。"""
    return re.sub(r"\s+", " ", line).strip()


def cleanup_blocks(blocks: list[Block], page_count: int) -> list[Block]:
    """清理重复页眉页脚与页码行。

    Args:
        blocks: 原始内容块。
        page_count: 文档总页数。

    Returns:
        清理后的内容块列表（表格块原样保留）。
    """
    if page_count < _MIN_PAGES:
        return blocks

    # 统计短行出现在多少个不同页面上
    line_pages: dict[str, set[int]] = defaultdict(set)
    for block in blocks:
        if block.is_table or not block.text:
            continue
        for line in block.text.splitlines():
            normalized = _normalize(line)
            if normalized and len(normalized) <= _MAX_LINE_LEN:
                line_pages[normalized].add(block.page)

    threshold = max(3, math.ceil(page_count * 0.5))
    repeated = {line for line, pages in line_pages.items() if len(pages) >= threshold}

    cleaned: list[Block] = []
    for block in blocks:
        if block.is_table or not block.text:
            cleaned.append(block)
            continue
        kept = [
            line
            for line in block.text.splitlines()
            if not _PAGE_NO_RE.match(line) and _normalize(line) not in repeated
        ]
        text = "\n".join(kept).strip()
        if text:
            block.text = text
            cleaned.append(block)
    return cleaned


_TABLE_WS_RE = re.compile(r"\s+")


def _table_key(block: Block) -> tuple[int, str]:
    """构造同页表格去重键。

    HTML 优先（仅忽略空白差异）；无 HTML 时退化为行数据序列化，
    保证本地引擎产出的纯 rows 表格同样可去重。

    Args:
        block: 表格块。

    Returns:
        ``(页码, 规范化内容)``。
    """
    if block.table_html:
        payload = _TABLE_WS_RE.sub("", block.table_html)
    else:
        payload = repr([list(row) for row in block.rows])
    return block.page, payload


def deduplicate_tables(blocks: list[Block]) -> tuple[list[Block], dict[int, int]]:
    """剔除同一页内完全相同的表格块。

    云端引擎偶发把同一张表重复输出（同页、内容逐字相同），若不剔除会
    导致表格计数与 Markdown 内容重复。仅比较同页，避免误删跨页续表；
    规范化后完全相等才判定为重复，保留首次出现的一张。

    Args:
        blocks: 内容块列表。

    Returns:
        ``(去重后的块列表, 各页剔除数量)``；无重复时返回原列表与空字典。
    """
    seen: set[tuple[int, str]] = set()
    kept: list[Block] = []
    dropped: dict[int, int] = defaultdict(int)
    for block in blocks:
        if block.is_table:
            key = _table_key(block)
            if key in seen:
                dropped[block.page] += 1
                continue
            seen.add(key)
        kept.append(block)
    if not dropped:
        return blocks, {}
    return kept, dict(dropped)


def sort_blocks(blocks: list[Block]) -> list[Block]:
    """按页、纵坐标、横坐标排序，恢复阅读顺序。

    无 bbox（全零）的块排序键取 ``0``，在稳定排序下保持彼此相对顺序。

    Args:
        blocks: 内容块列表。

    Returns:
        排序后的新列表（稳定排序，不修改入参）。
    """
    return sorted(blocks, key=lambda block: (block.page, block.bbox[1], block.bbox[0]))


def apply_page_reparse(
    blocks: list[Block],
    replacements: dict[int, list[Block]],
) -> list[Block]:
    """页级重解析回填：用新块替换指定页的旧块并重排。

    仅替换命中页；未命中页的块保持原样。空替换集直接返回原列表。

    Args:
        blocks: 首轮解析得到的块列表。
        replacements: 页码（0 基）到该页新块列表的映射。

    Returns:
        回填并排序后的块列表。
    """
    if not replacements:
        return blocks
    kept = [block for block in blocks if block.page not in replacements]
    for new_blocks in replacements.values():
        kept.extend(new_blocks)
    return sort_blocks(kept)


def _header_key(cell: str) -> str:
    """归一化表头单元格：全角转半角、去空白与标点、统一大小写。

    Args:
        cell: 原始单元格文本。

    Returns:
        归一化后的比较键。
    """
    text = unicodedata.normalize("NFKC", str(cell))
    return _HEADER_STRIP_RE.sub("", text).casefold()


def _mode_columns(rows: list[list[str]]) -> int:
    """取表格的众数列数，兼容表头存在合并单元格的情况。

    Args:
        rows: 单元格二维数组。

    Returns:
        众数列数；空表返回 0。
    """
    lengths = [len(row) for row in rows if row]
    return Counter(lengths).most_common(1)[0][0] if lengths else 0


def _header_similarity(left: list[str], right: list[str]) -> float:
    """计算两行表头的相同列占比。

    Args:
        left: 上表首行。
        right: 下表首行。

    Returns:
        0~1 的占比；列数不一致或任一侧为空时返回 0（保守不合并）。
    """
    if not left or not right or len(left) != len(right):
        return 0.0
    matched = sum(1 for a, b in zip(left, right) if _header_key(a) == _header_key(b))
    return matched / len(left)


def _page_boundaries(blocks: list[Block]) -> tuple[dict[int, int], dict[int, int]]:
    """记录每页首个与最后一个块在列表中的下标。

    Args:
        blocks: 按阅读顺序排列的块列表。

    Returns:
        ``(首页下标映射, 末页下标映射)``。
    """
    first: dict[int, int] = {}
    last: dict[int, int] = {}
    for index, block in enumerate(blocks):
        first.setdefault(block.page, index)
        last[block.page] = index
    return first, last


def merge_cross_page_tables(blocks: list[Block]) -> tuple[list[Block], list[dict]]:
    """合并跨页续表。

    判定条件：前一块是第 p 页最后一个块（表格）、后一块是第 p+1 页第一个块
    （表格）、两表列数一致且表头相似度不低于阈值。条件不充分时保守跳过。

    Args:
        blocks: 已按阅读顺序排序的块列表。

    Returns:
        ``(合并后的块列表, 合并记录列表)``；记录形如
        ``{"pages": [p, p+1], "rows": 行数, "cols": 列数}``（页码为 0 索引）。
    """
    first, last = _page_boundaries(blocks)
    result: list[Block] = []
    merges: list[dict] = []
    prev_index: int | None = None

    for index, block in enumerate(blocks):
        previous = result[-1] if result else None
        if (
            previous is not None
            and prev_index is not None
            and previous.is_table
            and block.is_table
            and previous.page + 1 == block.page
            and last.get(previous.page) == prev_index
            and first.get(block.page) == index
        ):
            cols = _mode_columns(previous.rows)
            same_cols = cols >= 2 and cols == _mode_columns(block.rows)
            header_match = (
                _header_similarity(previous.rows[0], block.rows[0]) >= _HEADER_SIMILARITY
                if previous.rows and block.rows
                else False
            )
            if same_cols and header_match and len(block.rows) >= 2:
                previous.rows.extend(block.rows[1:])
                merges.append(
                    {
                        "pages": [previous.page, block.page],
                        "rows": len(previous.rows),
                        "cols": cols,
                    }
                )
                continue
        result.append(block)
        prev_index = index

    return result, merges

