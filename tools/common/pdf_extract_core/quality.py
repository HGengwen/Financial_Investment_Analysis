"""页级质量度量、表格指标与质量报告生成（仅告警，不做修复）。

设计要点：
1. 乱码判据只看单页，避免英文/数字密集页被全文比例摊薄或误判；
2. 判定结果只写入质量报告与 ``warnings``，不触发任何 OCR 或改写；
3. 表格指标用于评估结构还原度，供验收与云端结果对比；
4. 质量报告固定 9 个章节，顺序与方案 §8.6 一致。
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from .config import Settings
from .models import Document, ExtractionResult, PageQuality, TableMetrics

# 非常见语系字符：藏文 / 埃塞俄比亚文 / 阿拉伯文 / 西里尔文
# Adobe-CNS1 缺映射时典型会把中文错吐成这些语系的字形
_FOREIGN_SCRIPT_RE = re.compile(
    r"[\u0f00-\u0fff"      # 藏文
    r"\u1200-\u137f"       # 埃塞俄比亚文
    r"\u0600-\u06ff"       # 阿拉伯文
    r"\u0750-\u077f"       # 阿拉伯文补充
    r"\u0400-\u04ff]"      # 西里尔文
)
# HTML 表格合并单元格标记：rowspan/colspan 的跨度值
_SPAN_RE = re.compile(r"(?:rowspan|colspan)\s*=\s*[\"']?(\d+)", re.IGNORECASE)
# Unicode 私用区（字体私有映射的典型症状）
_PUA_RE = re.compile(r"[\ue000-\uf8ff]")
# 常见 UTF-8 被按 Latin-1 解码后的乱码片段
_MOJIBAKE_RE = re.compile(r"(?:Ã[\x80-\xbf]|Â[\x80-\xbf]|â€|ã€|å[\x80-\xbf]|ä[\x80-\xbf])")

# 判定阈值
_MIN_TEXT_LEN = 20           # 少于此长度视为无有效文本，不判乱码
_REPLACEMENT_RATIO = 0.005   # 替换符占比阈值
_FOREIGN_RATIO = 0.05        # 外语系字符占比阈值（方案 §4.3 判据 3）
_PUA_RATIO = 0.05            # 私用区字符占比阈值（图标字形如 U+F06C 不应误报）
_MOJIBAKE_HITS = 3           # 编码错位片段命中次数阈值

# 缺省质量阈值（与 Settings 默认值保持一致）
_DEFAULT_EMPTY_RATIO = 0.30
_DEFAULT_COL_CONSISTENCY = 0.80


def detect_garbled(text: str, language: str = "ch") -> tuple[bool, list[str]]:
    """检测单页文本是否疑似乱码。

    Args:
        text: 页面文本。
        language: 文档语言，``ch`` 时启用中文字符占比判据。

    Returns:
        ``(是否乱码, 命中判据列表)``。
    """
    stripped = text.strip()
    if len(stripped) < _MIN_TEXT_LEN:
        return False, []

    flags: list[str] = []

    # 判据 1：Unicode 替换字符
    replacements = stripped.count("\ufffd")
    if replacements >= 3 and replacements / len(stripped) > _REPLACEMENT_RATIO:
        flags.append(f"替换字符 {replacements} 个")

    # 判据 2：私用区字符（占比达阈值才判乱码，避免图标字形误报）
    private_use = len(_PUA_RE.findall(stripped))
    if private_use / len(stripped) >= _PUA_RATIO:
        flags.append(f"私用区字符占比 {private_use / len(stripped):.1%}（{private_use} 个）")

    # 判据 3：语系异常（藏文/埃塞俄比亚文/阿拉伯文/西里尔文占比 ≥5%）
    # 对应 Adobe-CNS1 错映射的典型症状，仅对中文/英文文档生效
    if language.lower().startswith(("ch", "en")):
        foreign = len(_FOREIGN_SCRIPT_RE.findall(stripped))
        if foreign / len(stripped) >= _FOREIGN_RATIO:
            flags.append(f"外语系字符占比异常 {foreign / len(stripped):.1%}（{foreign} 个）")

    # 判据 4：典型编码错位片段
    mojibake = len(_MOJIBAKE_RE.findall(stripped))
    if mojibake >= _MOJIBAKE_HITS:
        flags.append(f"编码错位片段 {mojibake} 处")

    return bool(flags), flags


def table_metrics(rows: list[list[str]], table_html: str = "") -> TableMetrics:
    """计算单个表格的结构指标。

    Args:
        rows: 表格单元格二维数组。
        table_html: 表格原始 HTML（用于统计合并单元格），可为空。

    Returns:
        表格结构指标。
    """
    if not rows:
        return TableMetrics(merged_cells=_count_merged(table_html))

    lengths = [len(row) for row in rows]
    mode_cols = Counter(lengths).most_common(1)[0][0]
    consistent = sum(1 for length in lengths if length == mode_cols) / len(lengths)

    total_cells = sum(lengths)
    empty_cells = sum(1 for row in rows for cell in row if not str(cell).strip())
    empty_ratio = empty_cells / total_cells if total_cells else 1.0

    filled = [cell for row in rows for cell in row if str(cell).strip()]
    numeric = sum(1 for cell in filled if _is_numeric_cell(cell))
    numeric_ratio = numeric / len(filled) if filled else 0.0

    return TableMetrics(
        rows=len(rows),
        cols=mode_cols,
        col_consistency=round(consistent, 4),
        empty_ratio=round(empty_ratio, 4),
        numeric_ratio=round(numeric_ratio, 4),
        merged_cells=_count_merged(table_html),
    )


def _is_numeric_cell(cell: object) -> bool:
    """判断单元格是否为数值型（含千分位、百分号、货币符号与负号括号）。

    Args:
        cell: 单元格内容。

    Returns:
        可解析为数字时为 True。
    """
    text = str(cell).strip().replace(" ", "").replace("\u3000", "")
    if not text:
        return False
    text = text.strip("()（）").replace(",", "").replace("，", "")
    text = text.lstrip("¥$€£").rstrip("%")
    try:
        float(text)
    except ValueError:
        return False
    return True


def _count_merged(table_html: str) -> int:
    """统计 HTML 表格中跨越 ≥2 行/列的合并单元格数量。

    Args:
        table_html: 表格 HTML。

    Returns:
        合并单元格数量。
    """
    if not table_html:
        return 0
    return sum(1 for value in _SPAN_RE.findall(table_html) if int(value) >= 2)


def _thresholds(settings: Settings | None) -> tuple[float, float]:
    """取质量阈值。

    Args:
        settings: 运行配置，缺省时使用内置默认值。

    Returns:
        ``(空值率阈值, 列一致性阈值)``。
    """
    if settings is None:
        return _DEFAULT_EMPTY_RATIO, _DEFAULT_COL_CONSISTENCY
    return settings.empty_ratio_threshold, settings.col_consistency_threshold


def table_records(doc: Document, settings: Settings | None = None) -> list[dict]:
    """汇总文档内所有表格的指标。

    Args:
        doc: 结构化文档。
        settings: 运行配置（用于判定有效性）。

    Returns:
        每张表格一条记录，字段为 ``page`` / ``rows`` / ``cols`` /
        ``col_consistency`` / ``empty_ratio`` / ``numeric_ratio`` /
        ``merged_cells`` / ``valid`` / ``reason``。
    """
    empty_limit, consistency_limit = _thresholds(settings)
    records: list[dict] = []
    for block in doc.blocks:
        if not block.is_table:
            continue
        metrics = table_metrics(block.rows, block.table_html)
        reasons: list[str] = []
        if metrics.col_consistency < consistency_limit:
            reasons.append("列一致性不足")
        if metrics.empty_ratio > empty_limit:
            reasons.append("空值率过高")
        records.append(
            {
                "page": block.page,
                "rows": metrics.rows,
                "cols": metrics.cols,
                "col_consistency": metrics.col_consistency,
                "empty_ratio": metrics.empty_ratio,
                "numeric_ratio": metrics.numeric_ratio,
                "merged_cells": metrics.merged_cells,
                "valid": not reasons,
                "reason": "；".join(reasons),
            }
        )
    return records


def invalid_table_count(doc: Document, settings: Settings | None = None) -> int:
    """统计未通过质量门槛的表格数量。

    Args:
        doc: 结构化文档。
        settings: 运行配置。

    Returns:
        无效表格数量。
    """
    return sum(1 for record in table_records(doc, settings) if not record["valid"])


def page_metrics(doc: Document, settings: Settings | None = None) -> list[PageQuality]:
    """计算每页的结构质量指标与复核路由。

    路由规则：``needs_manual_review`` 页判 ``review``；含表格且平均列一致性低于
    阈值或空值率高于阈值判 ``reparse``；其余判 ``keep``。

    Args:
        doc: 已完成合并的文档。
        settings: 运行配置（用于取阈值）。

    Returns:
        每页一条质量记录。
    """
    empty_limit, consistency_limit = _thresholds(settings)
    by_page: dict[int, list[TableMetrics]] = {}
    for block in doc.blocks:
        if block.is_table:
            by_page.setdefault(block.page, []).append(
                table_metrics(block.rows, block.table_html)
            )

    from .router import route_page  # noqa: PLC0415  延迟导入避免模块环

    metrics: list[PageQuality] = []
    for info in doc.pages:
        tables = by_page.get(info.page, [])
        empty_ratio = (
            round(sum(item.empty_ratio for item in tables) / len(tables), 4) if tables else 0.0
        )
        consistency = (
            round(sum(item.col_consistency for item in tables) / len(tables), 4)
            if tables
            else 1.0
        )
        route, note = route_page(info, tables, empty_limit, consistency_limit)
        metrics.append(
            PageQuality(
                page=info.page,
                chars=info.char_count,
                images=info.image_count,
                tables=len(tables),
                empty_ratio=empty_ratio,
                col_consistency=consistency,
                route=route,
                note=note,
            )
        )
    return metrics


def _format_pages(pages: list[int]) -> str:
    """把 0 索引页号列表格式化为 1 基中文页码串。

    Args:
        pages: 0 索引页号列表。

    Returns:
        形如"第 3、5、9 页"的文本；空列表返回 ``-``。
    """
    if not pages:
        return "-"
    return "第 " + "、".join(str(page + 1) for page in pages) + " 页"


def _format_size(path: Path) -> str:
    """把源文件体积格式化为可读字符串。

    Args:
        path: 源文件路径。

    Returns:
        形如 ``80.3 MB``；文件不可访问时返回 ``-``。
    """
    try:
        size = float(Path(path).stat().st_size)
    except OSError:
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return "-"


def _format_tier(settings: Settings | None) -> str:
    """格式化解析档位与模型版本映射。

    Args:
        settings: 运行配置。

    Returns:
        形如 ``advanced→vlm``；未设置档位时返回"默认（按模型版本）"。
    """
    if settings is None or not settings.tier:
        return "默认（按模型版本）"
    return f"{settings.tier}→{settings.resolved_model_version}"


def _format_limits(limits: object) -> str:
    """格式化服务端限额快照。

    Args:
        limits: 引擎记录的限额字典。

    Returns:
        形如 ``单文件 ≤200 页 / ≤200 MB``；缺失时返回 ``-``。
    """
    if not isinstance(limits, dict) or not limits:
        return "-"
    parts: list[str] = []
    pages = limits.get("max_pages_per_file")
    size = limits.get("max_file_size_bytes")
    if pages:
        parts.append(f"单文件 ≤{int(pages)} 页")
    if size:
        parts.append(f"≤{float(size) / 1024 / 1024:.0f} MB")
    return " / ".join(parts) if parts else "-"


def _format_chunks(snapshot: dict[str, object], is_local: bool) -> str:
    """格式化分段策略。

    Args:
        snapshot: 引擎配置快照。
        is_local: 是否为本地引擎。

    Returns:
        分段策略文本。
    """
    if is_local:
        return "不适用（本地整篇读取）"
    chunks = int(snapshot.get("chunks") or 1)
    text = f"{chunks} 段（按章节边界）" if chunks > 1 else "单段（未超限）"
    allow = snapshot.get("allow_chunking")
    if allow is not None:
        text += f"，allow_chunking={str(bool(allow)).lower()}"
    return text


def _format_retries(records: list[dict]) -> str:
    """格式化云端重试明细。

    Args:
        records: 重试记录列表，每项含 stage/attempt/status/delay_s/error。

    Returns:
        形如 ``#1 轮询任务 HTTP 503 等待 2.0 s`` 的单行文本；无记录时为 ``-``。
    """
    if not records:
        return "-（无重试）"
    parts = [
        f"#{item.get('attempt')} {item.get('stage')} HTTP {item.get('status')}"
        f" 等待 {item.get('delay_s')} s"
        for item in records
    ]
    return "；".join(parts)


def build_quality_report(result: ExtractionResult, settings: Settings | None = None) -> str:
    """生成 Markdown 格式的质量报告（9 章节）。

    Args:
        result: 引擎提取结果。
        settings: 运行配置，缺省时使用内置阈值。

    Returns:
        质量报告文本。
    """
    doc = result.doc
    empty_limit, consistency_limit = _thresholds(settings)
    pages = doc.pages
    text_pages = sum(1 for info in pages if info.text_layer)
    garbled = [info for info in pages if info.garbled]
    review = [info for info in pages if info.needs_manual_review]
    tables = table_records(doc, settings)
    invalid_tables = sum(1 for table in tables if not table["valid"])
    page_quality = page_metrics(doc, settings)
    reparse_pages = [item for item in page_quality if item.route == "reparse"]
    is_local = result.engine == "local"
    # 抽样提取时文档分类仅代表参与页，需在报告中标注口径，避免误读为全文分类
    scope_note = "" if len(pages) >= doc.page_count else "（按参与页推断）"
    # 本地引擎统计 PDF 原生文本层；云端引擎统计的是 VLM 识别文本，口径不同
    text_pages_label = "文本层页数" if is_local else "有文本页数"
    snapshot = result.settings_snapshot
    formula_count = sum(1 for block in doc.blocks if block.type == "equation")
    rotated_tables = sum(1 for block in doc.blocks if block.is_table and block.rotated)

    lines: list[str] = [
        "# PDF 提取质量报告",
        "",
        "## 1. 任务概览",
        "",
        "| 项 | 值 |",
        "| --- | --- |",
        f"| 源文件 | {doc.source} |",
        f"| 文件体积 | {_format_size(doc.source)} |",
        f"| 总页数 | {doc.page_count} |",
        f"| 参与提取页数 | {len(pages)} |",
        f"| 引擎 | {result.engine} |",
        f"| 解析档位 | {_format_tier(settings)} |",
        f"| 模型版本 | {snapshot.get('model_version') or '-'} |",
        f"| 是否降级 | {'是' if result.degraded else '否'} |",
        f"| 降级原因 | {result.degraded_reason or '-'} |",
        f"| 任务 ID | {result.task_id or '-'} |",
        f"| 耗时 | {result.elapsed_ms} ms |",
        f"| API 基址 | {snapshot.get('base_url') or '-'} |",
        f"| 限额快照 | {_format_limits(snapshot.get('limits'))} |",
        f"| 分段策略 | {_format_chunks(snapshot, is_local)} |",
        f"| 重试次数 | {len(result.retries)} |",
        f"| 重试明细 | {_format_retries(result.retries)} |",
        f"| 文档分类 | {doc.pdf_type}{scope_note} |",
        "",
        "## 2. 汇总",
        "",
        "| 指标 | 值 |",
        "| --- | --- |",
        f"| 内容块数 | {len(doc.blocks)} |",
        f"| 公式数 | {formula_count} |",
        f"| 旋转表格数 | {rotated_tables} |",
        f"| {text_pages_label} | {text_pages} |",
        f"| 表格数 | {len(tables)} |",
        f"| 有效表格数 | {len(tables) - invalid_tables} |",
        f"| 无效表格数 | {invalid_tables} |",
        f"| 跨页合并次数 | {len(doc.merges)} |",
        f"| 页级重解析页数 | {len(result.reparse_pages)} |",
        f"| 乱码告警页数 | {len(garbled)} |",
        f"| 待人工复核页数 | {len(review)} |",
        "",
        "## 3. 页面级质量",
        "",
        "| 页码 | 字符数 | 图片数 | 表格数 | 空值率 | 列一致性 | 路由 | 说明 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in page_quality:
        lines.append(
            f"| p{item.page + 1} | {item.chars} | {item.images} | {item.tables} | "
            f"{item.empty_ratio} | {item.col_consistency} | {item.route} | {item.note or '-'} |"
        )

    lines.extend(["", "## 4. 表格明细", ""])
    if tables:
        lines.extend(
            [
                "| 页码 | 行数 | 列数 | 空值率 | 列一致性 | 数值占比 | 合并单元格 | 判定 | 原因 |",
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for table in tables:
            status = "合格" if table["valid"] else "异常"
            lines.append(
                f"| p{table['page'] + 1} | {table['rows']} | {table['cols']} | "
                f"{table['empty_ratio']} | {table['col_consistency']} | "
                f"{table['numeric_ratio']} | {table['merged_cells']} | "
                f"{status} | {table['reason'] or '-'} |"
            )
    else:
        lines.append("未识别到表格。")

    lines.extend(["", "## 5. 重解析记录", ""])
    if is_local:
        lines.append("本地引擎不执行页级重解析（方案 §5.1.1），本节省略。")
    elif result.reparse_pages:
        lines.extend(["| 页码 | 原因 |", "| --- | --- |"])
        for item in result.reparse_pages:
            lines.append(f"| p{int(item.get('page', 0)) + 1} | {item.get('reason', '-')} |")
    elif reparse_pages:
        lines.append(
            f"命中 {len(reparse_pages)} 个待重解析页，但未启用页级重解析"
            "（`PDF_EXTRACT_ALLOW_REPARSE=false` 或已达上限）。"
        )
    else:
        lines.append("未命中原页级重解析页。")

    lines.extend(["", "## 6. 跨页表格合并", ""])
    if is_local:
        lines.append("本地引擎不执行块排序与跨页表格合并，跨页表格按页断开（方案 §4.2 / §5.1.1）。")
    elif doc.merges:
        lines.extend(["| 页码 | 行数 | 列数 |", "| --- | --- | --- |"])
        for merge in doc.merges:
            start, end = (merge.get("pages") or [0, 0])[:2]
            lines.append(
                f"| p{int(start) + 1}–p{int(end) + 1} | {merge.get('rows', '-')} | "
                f"{merge.get('cols', '-')} |"
            )
    else:
        lines.append("未命中跨页续表。")

    lines.extend(["", "## 7. 复核建议", ""])
    suggestions: list[str] = []
    if review:
        suggestions.append(f"人工复核页：{_format_pages([info.page for info in review])}（乱码或无文本层）。")
    if reparse_pages and not is_local:
        suggestions.append(
            f"建议重解析页：{_format_pages([item.page for item in reparse_pages])}（表格结构异常）。"
        )
    if invalid_tables:
        suggestions.append(f"共 {invalid_tables} 张表格未通过质量门槛，建议对照原件核对。")
    lines.extend([f"- {item}" for item in suggestions] if suggestions else ["无需额外复核。"])

    lines.extend(["", "## 8. 告警", ""])
    lines.extend([f"- {warning}" for warning in doc.warnings] if doc.warnings else ["无。"])

    lines.extend(
        [
            "",
            "## 9. 阈值与口径",
            "",
            "| 项 | 口径 |",
            "| --- | --- |",
            f"| 空值率阈值 | {empty_limit}（超过判为异常表格） |",
            f"| 列一致性阈值 | {consistency_limit}（低于判为异常表格） |",
            "| 页面路由 | `review`＝乱码/无文本层；`reparse`＝表格指标未达阈值（仅云端可重解析）；其余 `keep` |",
            "| 乱码判据 | 替换字符 ≥3 且占比 >0.5%；私用区占比 ≥5%；外语系字符（藏/埃塞/阿拉伯/西里尔）占比 ≥5%（仅中英文档）；编码错位片段 ≥3 处 |",
            "| 文本页口径 | 本地＝PDF 原生文本层字符数 ≥20；云端＝VLM 识别文本字符数 ≥20，不代表源 PDF 原生文本层 |",
            "| 文档分类口径 | 按参与提取页的文本页占比判定（<0.1 扫描件、<0.9 混合、其余文本型）；抽样提取时标注「按参与页推断」 |",
            "| 降级口径 | 本地引擎不执行排序、跨页合并与页级重解析，表格指标只记录不作验收门槛 |",
        ]
    )

    return "\n".join(lines) + "\n"
