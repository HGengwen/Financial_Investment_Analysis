"""表格 HTML 解析：把 MinerU 返回的表格还原为矩形单元格数组。

仅负责结构展开，不改写原始 HTML；渲染时仍以原始 HTML 为准。
"""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup

# 单元格合并跨度的合理上限，防止异常 HTML 撑爆内存
_MAX_SPAN = 1000


def table_html_to_rows(html: str) -> list[list[str]]:
    """把表格 HTML 解析为矩形单元格数组。

    ``<br>`` 转为空格、``&nbsp;`` 归一为普通空格；``rowspan`` / ``colspan``
    会把合并区域逐格展开，同一合并单元格的文本在各覆盖格中重复，
    以保证行宽一致且信息不丢失。

    Args:
        html: 表格 HTML 片段。

    Returns:
        矩形二维数组；无法解析时返回空列表。
    """
    if not isinstance(html, str) or "<table" not in html.lower():
        return []

    soup = BeautifulSoup(html, "html.parser")
    occupied: dict[tuple[int, int], str] = {}

    for row_index, row in enumerate(soup.find_all("tr")):
        column = 0
        cells = row.find_all(["td", "th"], recursive=False)
        if not cells:
            cells = row.find_all(["td", "th"])
        for cell in cells:
            # 跳过已被上方 rowspan 占用的列
            while (row_index, column) in occupied:
                column += 1
            text = cell_text(cell)
            rowspan = _span_value(cell.get("rowspan"))
            colspan = _span_value(cell.get("colspan"))
            for delta_row in range(rowspan):
                for delta_col in range(colspan):
                    occupied[(row_index + delta_row, column + delta_col)] = text
            column += colspan

    if not occupied:
        return []

    max_row = max(row for row, _ in occupied) + 1
    max_col = max(col for _, col in occupied) + 1
    return [
        [occupied.get((row, col), "") for col in range(max_col)]
        for row in range(max_row)
    ]


def cell_text(cell: Any) -> str:
    """提取单元格纯文本。

    Args:
        cell: BeautifulSoup 的 ``td`` / ``th`` 节点。

    Returns:
        折叠空白后的文本。
    """
    for br in cell.find_all("br"):
        br.replace_with(" ")
    text = cell.get_text(" ", strip=False)
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def _span_value(value: Any) -> int:
    """解析并约束单元格合并跨度。

    Args:
        value: ``rowspan`` / ``colspan`` 属性值。

    Returns:
        1~``_MAX_SPAN`` 之间的整数，非法值回退 1。
    """
    try:
        span = int(str(value).strip())
    except (TypeError, ValueError):
        return 1
    return max(1, min(span, _MAX_SPAN))
