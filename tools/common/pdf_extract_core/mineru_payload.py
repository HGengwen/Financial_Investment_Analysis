"""MinerU 载荷形状解析：从 layout / content_list(_v2) 的嵌套结构中取字段。

只做“找字段”，不做业务判断：表格 HTML、图片路径、v2 片段文本均在此收敛，
供 ``normalizer`` 组合使用。
"""

from __future__ import annotations

from typing import Any

# v2 内容列表中正文/公式所在的子对象字段
_V2_TEXT_KEYS = (
    "paragraph_content",
    "title_content",
    "caption_content",
    "footnote_content",
    "equation_content",
    "equation",
    "math",
    "latex",
    "content",
    "text",
    "value",
)
# v2 片段中的行内公式类型
_INLINE_FORMULA_TYPES = {"inline_formula", "inline_equation"}


def search_nested(
    node: Any,
    keys: tuple[str, ...],
    *,
    depth: int,
    contains: str = "",
) -> str:
    """在嵌套结构中递归查找首个非空字符串字段。

    Args:
        node: 当前节点（字典或列表）。
        keys: 候选字段名。
        depth: 剩余递归深度。
        contains: 命中值必须包含的子串（小写比较），空串表示不限制。

    Returns:
        命中的字符串；未命中返回空串。
    """
    if depth < 0:
        return ""
    if isinstance(node, dict):
        for key in keys:
            value = node.get(key)
            if not isinstance(value, str) or not value.strip():
                continue
            if contains and contains not in value.lower():
                continue
            return value.strip()
        for child_key in ("blocks", "lines", "spans", "children"):
            child = node.get(child_key)
            if isinstance(child, list):
                for item in child:
                    found = search_nested(item, keys, depth=depth - 1, contains=contains)
                    if found:
                        return found
    elif isinstance(node, list):
        for item in node:
            found = search_nested(item, keys, depth=depth - 1, contains=contains)
            if found:
                return found
    return ""


def find_table_html(raw: dict[str, Any]) -> str:
    """递归查找表格 HTML（layout.json 会把它放在 spans 内）。

    Args:
        raw: 原始块。

    Returns:
        表格 HTML；不存在返回空串。
    """
    return search_nested(
        raw, ("table_body", "html", "table_html"), depth=4, contains="<table"
    )


def find_image_path(raw: dict[str, Any]) -> str:
    """查找图片路径，仅用于类型推断与计数。

    Args:
        raw: 原始块。

    Returns:
        图片路径；不存在返回空串。
    """
    return search_nested(raw, ("image_path", "img_path"), depth=4)


def v2_text(content: Any) -> str:
    """从 v2 ``content`` 子对象提取可读文本。

    Args:
        content: 字符串、字典或片段列表。

    Returns:
        拼接后的文本；无法识别时返回空串。
    """
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return v2_spans_text(content)
    if isinstance(content, dict):
        for key in _V2_TEXT_KEYS:
            value = content.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, list):
                joined = v2_spans_text(value)
                if joined:
                    return joined
    return ""


def v2_spans_text(items: list[Any]) -> str:
    """拼接 v2 片段列表，行内公式补 ``$...$``。

    Args:
        items: 片段列表，元素可为字符串或 ``{type, content}`` 字典。

    Returns:
        拼接后的文本。
    """
    pieces: list[str] = []
    for item in items:
        if isinstance(item, str):
            pieces.append(item)
            continue
        if not isinstance(item, dict):
            continue
        value = item.get("content")
        if not isinstance(value, str):
            value = item.get("text")
        if not isinstance(value, str) or not value:
            continue
        if str(item.get("type") or "").lower() in _INLINE_FORMULA_TYPES:
            pieces.append(f"${value.strip().strip('$')}$")
        else:
            pieces.append(value)
    return "".join(pieces).strip()


def v2_table_html(content: Any) -> str:
    """从 v2 ``content`` 子对象递归查找表格 HTML。

    Args:
        content: ``content`` 子对象。

    Returns:
        表格 HTML；不存在返回空串。
    """
    if isinstance(content, str):
        return content.strip() if "<table" in content.lower() else ""
    if isinstance(content, dict):
        for key in ("table_body", "html", "table_html"):
            value = content.get(key)
            if isinstance(value, str) and "<table" in value.lower():
                return value.strip()
        for value in content.values():
            found = v2_table_html(value)
            if found:
                return found
    elif isinstance(content, list):
        for item in content:
            found = v2_table_html(item)
            if found:
                return found
    return ""


def v2_image_path(content: Any) -> str:
    """从 v2 ``content`` 子对象提取图片路径。

    Args:
        content: ``content`` 子对象。

    Returns:
        图片路径；不存在返回空串。
    """
    if isinstance(content, str):
        return ""
    if isinstance(content, dict):
        for key in ("image_path", "img_path", "path"):
            value = content.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for value in content.values():
            found = v2_image_path(value)
            if found:
                return found
    elif isinstance(content, list):
        for item in content:
            found = v2_image_path(item)
            if found:
                return found
    return ""
