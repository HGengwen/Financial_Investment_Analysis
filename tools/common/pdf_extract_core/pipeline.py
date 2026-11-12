"""提取管线：路由 → 预检 → 引擎 → 清理 → 结果。

管线不负责写盘，导出由 ``exporters`` 完成，便于 CLI 与测试复用。
``engine=auto`` 下云端运行期失败（网络/配额/结构异常）会降级本地重试一次，
``engine=mineru`` 强制云端时不降级，直接抛错。
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

from .config import Settings
from .engines import create_engine
from .engines.base import EngineError
from .merger import deduplicate_tables, merge_cross_page_tables, sort_blocks
from .models import Document, ExtractionResult
from .router import decide, drop_boilerplate


def _stage_one_profile(engine_name: str, pdf_path: Path) -> dict[str, Any] | None:
    """阶段一预检：生成结构档案（仅云端引擎需要）。

    本地降级路径不做预检、不读取 ``allow_chunking`` / ``allow_reparse``；
    预检异常时返回 ``None``，由云端引擎自行兜底为等页数硬切。

    Args:
        engine_name: 实际使用的引擎名。
        pdf_path: PDF 路径。

    Returns:
        结构档案字典，本地路径或预检失败时为 ``None``。
    """
    if engine_name != "mineru":
        return None
    from .preflight import profile_pdf  # noqa: PLC0415  延迟导入，避免本地路径加载预检依赖

    try:
        return profile_pdf(Path(pdf_path))
    except Exception:  # noqa: BLE001  预检失败不阻断提取
        return None


def run(pdf_path: Path, settings: Settings, pages: list[int] | None = None) -> ExtractionResult:
    """执行一次完整提取。

    阶段三按引擎分流（见方案 §4.2 / §14.2）：

    - 云端（``engine != "local"``）：``drop_boilerplate`` → ``sort_blocks`` →
      ``merge_cross_page_tables``，合并记录写入 ``Document.merges``。
    - 本地（``engine == "local"``，含无 Key 自动降级、``auto`` 云端失败降级与
      ``--engine local`` 强制指定）：只做 ``drop_boilerplate``，跳过块排序与跨页
      表格合并。降级结果的目标是"可读、可检索"，不做版面精修。

    Args:
        pdf_path: PDF 路径。
        settings: 运行配置。
        pages: 0 索引页码列表或 ``None``。

    Returns:
        提取结果。

    Raises:
        EngineUnavailable: 引擎不可用。
        EngineError: 引擎执行失败（``engine=auto`` 时已尝试本地降级）。
        FileNotFoundError: PDF 不存在。
    """
    decision = decide(settings)
    profile = _stage_one_profile(decision.engine, pdf_path)
    fallback_reason = ""
    retry_exhausted = False
    try:
        result = create_engine(decision.engine).extract(
            Path(pdf_path), settings, pages, profile=profile
        )
    except EngineError as exc:
        # auto 模式云端失败时降级本地重试；强制 mineru 时保持失败语义
        if decision.engine != "mineru" or settings.engine != "auto":
            raise
        fallback_reason = f"云端解析失败，已自动降级本地引擎：{exc}"
        retry_exhausted = getattr(exc, "retry_exhausted", False)
        result = create_engine("local").extract(Path(pdf_path), settings, pages)
        result.doc.warnings.insert(0, fallback_reason)
        # 重试记录随降级透传，便于质量报告区分"瞬时故障"与"参数错误"
        result.retries = list(getattr(exc, "retries", []) or [])

    if fallback_reason:
        result.degraded = True
        result.degraded_reason = "cloud_retry_exhausted" if retry_exhausted else fallback_reason
    else:
        result.degraded = decision.degraded
        result.degraded_reason = decision.reason if decision.degraded else ""

    doc = result.doc
    doc.blocks = drop_boilerplate(doc.blocks, doc.page_count)
    # 两引擎共用：剔除同页完全相同的表格（引擎重复输出），并同步页级表格数
    doc.blocks, dropped_tables = deduplicate_tables(doc.blocks)
    if dropped_tables:
        _deduct_table_counts(doc, dropped_tables)
        total = sum(dropped_tables.values())
        doc.warnings.append(f"已剔除 {total} 张同页重复表格（引擎重复输出）")

    if result.engine == "local":
        # 本地引擎不做版面精修：跨页表格按页断开，属预期行为
        doc.merges = []
        doc.warnings.append("本地引擎未执行块排序与跨页表格合并，跨页表格按页断开")
        return result

    doc.blocks = sort_blocks(doc.blocks)
    doc.blocks, doc.merges = merge_cross_page_tables(doc.blocks)
    if doc.merges:
        _absorb_table_counts(doc)
    return result


def _absorb_table_counts(doc: Document) -> None:
    """把被合并掉的表格从续页的页级统计中扣除。

    Args:
        doc: 已完成跨页合并的文档。
    """
    dropped: dict[int, int] = {}
    for merge in doc.merges:
        page = merge["pages"][1]
        dropped[page] = dropped.get(page, 0) + 1
    _deduct_table_counts(doc, dropped)


def _deduct_table_counts(doc: Document, dropped: dict[int, int]) -> None:
    """按页扣除已消除（去重或合并）的表格数量。

    Args:
        doc: 已完成块处理的文档。
        dropped: 页码到该页被消除的表格数量。
    """
    for info in doc.pages:
        count = dropped.get(info.page, 0)
        if count and info.table_count > 0:
            info.table_count = max(0, info.table_count - count)


def subset_document(doc: Document, pages: list[int] | None) -> Document:
    """按页码裁剪文档，用于“全文提取 + 子集渲染”场景。

    Args:
        doc: 原始文档。
        pages: 0 索引页码列表或 ``None``。

    Returns:
        裁剪后的文档副本。
    """
    if pages is None:
        return doc

    selected = set(pages)
    new_doc = dataclasses.replace(
        doc,
        pages=[info for info in doc.pages if info.page in selected],
        blocks=[block for block in doc.blocks if block.page in selected],
    )
    return new_doc
