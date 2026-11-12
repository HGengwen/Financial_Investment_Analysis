"""产物导出：Markdown、质量报告、结构化 JSON、缓存元数据。

不生成图片目录，Markdown 中也不含任何图片引用；
所有路径规则集中在此处，与方案第 8 章、统一缓存方案 §3.1 保持一致。
"""

from __future__ import annotations

import html
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .cache import build_meta, locate_meta, resolve_target_dir, upsert_index, write_meta
from .config import Settings
from .models import Block, Document, ExtractionResult
from .quality import build_quality_report, invalid_table_count


@dataclass(slots=True)
class OutputPaths:
    """一次导出产生的文件路径集合。"""

    markdown: Path | None = None
    quality_report: Path | None = None
    content_list: Path | None = None
    document_json: Path | None = None
    meta: Path | None = None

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
                ("meta", self.meta),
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


def _resolve_target(
    output_dir: Path, stem: str, fingerprint: str | None, bundle: bool
) -> Path:
    """计算产物目录。

    带指纹时委托 ``cache.resolve_target_dir`` 统一命名（``{stem}__{fingerprint[:12]}``，
    全量与默认参数同样带指纹）；无指纹（``--no-cache``）时退回 ``bundle`` 形态。

    Args:
        output_dir: 输出根目录。
        stem: 业务键或源文件名（不含扩展名）。
        fingerprint: 缓存指纹，``None`` 表示不启用缓存。
        bundle: 是否使用目录包。

    Returns:
        目标目录路径。
    """
    if fingerprint:
        return resolve_target_dir(output_dir, stem, fingerprint)
    return output_dir / stem if bundle else output_dir


def _atomic_write(path: Path, text: str) -> None:
    """原子写文本文件：先写 ``.tmp`` 再 ``os.replace``。

    Args:
        path: 目标路径。
        text: 文本内容。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _result_stats(result: ExtractionResult) -> dict[str, Any]:
    """汇总写入元数据的提取结果统计。

    Args:
        result: 提取结果。

    Returns:
        结果统计字典。
    """
    doc = result.doc
    return {
        "pdf_type": doc.pdf_type,
        "task_id": result.task_id,
        "duration_ms": result.elapsed_ms,
        "table_count": sum(1 for block in doc.blocks if block.is_table),
        "invalid_tables": invalid_table_count(doc),
        "review_pages": [info.page for info in doc.pages if info.needs_manual_review],
        "garbled_pages": doc.garble_pages(),
    }


def write_outputs(
    result: ExtractionResult,
    settings: Settings,
    *,
    out_dir: Path | None = None,
    bundle: bool = False,
    write_md: bool = True,
    quality_report: bool = False,
    emit_json: bool = False,
    cache_context: dict[str, Any] | None = None,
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
        cache_context: 缓存上下文（含 fingerprint/canonical/source），
            ``None`` 表示不写缓存元数据。

    Returns:
        已生成文件的路径集合。
    """
    base = Path(out_dir) if out_dir else settings.output_dir
    stem = result.doc.source.stem
    fingerprint = (cache_context or {}).get("fingerprint")
    if cache_context and cache_context.get("source", {}).get("business_key"):
        stem = str(cache_context["source"]["business_key"])
    target = _resolve_target(base, stem, fingerprint, bundle)

    paths = OutputPaths()

    if write_md:
        md_path = target / f"{stem}.md"
        _atomic_write(md_path, render_markdown(result.doc))
        paths.markdown = md_path

    if quality_report or bundle:
        report_path = target / "quality_report.md"
        _atomic_write(report_path, build_quality_report(result, settings))
        paths.quality_report = report_path

    if emit_json and bundle:
        content_path = target / "content_list.json"
        _atomic_write(content_path, _content_list_json(result))
        paths.content_list = content_path

        document_path = target / "document.json"
        _atomic_write(document_path, _document_json(result))
        paths.document_json = document_path

    if cache_context and paths.markdown and paths.quality_report:
        # 只有"正文 + 质量报告"齐备的目录包才写元数据：
        # 命中判定要求两者同时存在，缺一即无法复用，写 meta 只会造成必然 miss
        artifacts = {
            "markdown": paths.markdown.name if paths.markdown else "",
            "quality_report": paths.quality_report.name if paths.quality_report else "",
            "content_list": paths.content_list.name if paths.content_list else "",
            "document_json": paths.document_json.name if paths.document_json else "",
        }
        meta = build_meta(
            context=cache_context,
            status="degraded" if result.degraded else "ok",
            degraded=result.degraded,
            degraded_reason=result.degraded_reason,
            result_stats=_result_stats(result),
            artifacts={key: value for key, value in artifacts.items() if value},
            page_count=result.doc.page_count,
        )
        write_meta(target, meta)
        paths.meta = locate_meta(target)
        upsert_index(
            {
                "fingerprint": fingerprint,
                "target_dir": str(target),
                "status": meta["status"],
                "page_scope": meta["request"]["page_scope"],
                "artifacts": meta["artifacts"],
                "created_at": meta["created_at"],
            }
        )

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
