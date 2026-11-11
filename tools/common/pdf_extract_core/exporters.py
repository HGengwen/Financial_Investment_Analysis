"""产物导出：Markdown、质量报告、结构化 JSON。

不生成图片目录，Markdown 中也不含任何图片引用；
所有路径规则集中在此处，与方案第 8 章保持一致。
"""

from __future__ import annotations

import html
from dataclasses import asdict, dataclass
from pathlib import Path

from .config import Settings
from .models import Block, Document, ExtractionResult
from .quality import build_quality_report


@dataclass(slots=True)
class OutputPaths:
    """一次导出产生的文件路径集合。"""

    markdown: Path | None = None
    quality_report: Path | None = None
    content_list: Path | None = None
    document_json: Path | None = None

    def to_dict(self) -> dict[str, str]:
        """转换为仅含已生成文件的字典。

        Returns:
            字段名到绝对路径字符串的映射。
        """
        return {
            name: str(value)
            for name, value in (
                ("markdown", self.markdown),
                ("quality_report", self.quality_report),
                ("content_list", self.content_list),
                ("document_json", self.document_json),
            )
            if value is not None
        }


def table_to_html(rows: list[list[str]]) -> str:
    """将单元格数组渲染为 HTML 表格。

    Args:
        rows: 表格二维数组。

    Returns:
        HTML 片段。
    """
    body = "\n".join(
        "<tr>" + "".join(f"<td>{html.escape(str(cell))}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return f"<table>\n{body}\n</table>"


def _render_block(block: Block) -> str:
    """渲染单个内容块为 Markdown 片段。

    Args:
        block: 内容块。

    Returns:
        Markdown 片段，空块返回空串。
    """
    if block.is_table:
        if block.table_html:
            return block.table_html
        return table_to_html(block.rows)
    text = block.text.strip()
    if not text:
        return ""
    if block.type == "title":
        level = min(max(block.level, 1), 4)
        return f"{'#' * level} {text}"
    return text


def render_markdown(doc: Document) -> str:
    """渲染整个文档为 Markdown。

    Args:
        doc: 结构化文档。

    Returns:
        Markdown 文本。
    """
    parts = [rendered for block in doc.blocks if (rendered := _render_block(block))]
    return "\n\n".join(parts) + ("\n" if parts else "")


def _resolve_target(output_dir: Path, stem: str, bundle: bool) -> Path:
    """计算产物目录。

    Args:
        output_dir: 输出根目录。
        stem: 源文件名（不含扩展名）。
        bundle: 是否使用目录包。

    Returns:
        目标目录路径。
    """
    return output_dir / stem if bundle else output_dir


def write_outputs(
    result: ExtractionResult,
    settings: Settings,
    *,
    out_dir: Path | None = None,
    bundle: bool = False,
    write_md: bool = True,
    quality_report: bool = False,
    emit_json: bool = False,
) -> OutputPaths:
    """按约定路径写出产物。

    Args:
        result: 提取结果。
        settings: 运行配置。
        out_dir: 覆盖输出根目录。
        bundle: 是否写入目录包。
        write_md: 是否写 Markdown。
        quality_report: 是否写质量报告（``bundle`` 时自动开启）。
        emit_json: 是否写结构化 JSON（需 ``bundle``）。

    Returns:
        已生成文件的路径集合。
    """
    base = Path(out_dir) if out_dir else settings.output_dir
    stem = result.doc.source.stem
    target = _resolve_target(base, stem, bundle)
    target.mkdir(parents=True, exist_ok=True)

    paths = OutputPaths()

    if write_md:
        md_path = target / f"{stem}.md"
        md_path.write_text(render_markdown(result.doc), encoding="utf-8")
        paths.markdown = md_path

    if quality_report or bundle:
        report_path = target / "quality_report.md" if bundle else base / f"{stem}.quality_report.md"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(build_quality_report(result, settings), encoding="utf-8")
        paths.quality_report = report_path

    if emit_json and bundle:
        content_path = target / "content_list.json"
        content_path.write_text(
            _content_list_json(result), encoding="utf-8", newline="\n"
        )
        paths.content_list = content_path

        document_path = target / "document.json"
        document_path.write_text(
            _document_json(result), encoding="utf-8", newline="\n"
        )
        paths.document_json = document_path

    return paths


def _content_list_json(result: ExtractionResult) -> str:
    """构造 MinerU 风格的 content_list JSON 字符串。

    Args:
        result: 提取结果。

    Returns:
        格式化后的 JSON 文本。
    """
    import json

    items: list[dict[str, object]] = []
    for block in result.doc.blocks:
        item: dict[str, object] = {"type": block.type, "page_idx": block.page}
        if block.is_table:
            item["table_body"] = block.table_html or table_to_html(block.rows)
            item["rows"] = block.rows
        else:
            item["text"] = block.text
            if block.type == "title":
                item["text_level"] = block.level
        items.append(item)
    return json.dumps(items, ensure_ascii=False, indent=2) + "\n"


def _document_json(result: ExtractionResult) -> str:
    """构造文档模型 JSON 字符串。

    Args:
        result: 提取结果。

    Returns:
        格式化后的 JSON 文本。
    """
    import json

    doc = result.doc
    payload = {
        "source": str(doc.source),
        "title": doc.title,
        "pdf_type": doc.pdf_type,
        "page_count": doc.page_count,
        "engine": result.engine,
        "degraded": result.degraded,
        "degraded_reason": result.degraded_reason,
        "elapsed_ms": result.elapsed_ms,
        "warnings": doc.warnings,
        "pages": [asdict(info) for info in doc.pages],
        "block_count": len(doc.blocks),
        "table_count": len([block for block in doc.blocks if block.is_table]),
        "merges": doc.merges,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
