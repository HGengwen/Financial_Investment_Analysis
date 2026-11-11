"""路由：引擎选择（云端/本地）与页级质量路由。

页级路由规则（方案 §9 阶段二）：
1. 乱码或无文本层 → ``review``（人工复核）；
2. 含表格且平均列一致性低于阈值或空值率高于阈值 → ``reparse``（仅云端可重解析）；
3. 其余 → ``keep``。

``drop_boilerplate`` 为页眉页脚/页码清理的统一入口，实际实现复用 ``merger``。
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import Settings
from .engines.base import EngineUnavailable
from .models import Block, PageInfo, TableMetrics


@dataclass(frozen=True, slots=True)
class Decision:
    """引擎选择结果。

    Attributes:
        engine: 实际引擎名，``local`` 或 ``mineru``。
        reason: 选择原因（降级时即为降级原因）。
        degraded: 是否由 ``auto`` 降级而来。
    """

    engine: str
    reason: str
    degraded: bool


def decide(settings: Settings) -> Decision:
    """根据配置决定实际使用的引擎。

    Args:
        settings: 运行配置。

    Returns:
        引擎决策。

    Raises:
        EngineUnavailable: 显式指定云端但缺少 Key 或未确认上传时抛出。
    """
    engine = settings.engine.lower()

    if engine == "local":
        return Decision("local", "显式指定本地引擎", False)

    if engine == "mineru":
        _require_cloud_ready(settings)
        return Decision("mineru", "显式指定云端引擎", False)

    # auto：云端条件齐备才走云端，否则降级本地
    if not settings.api_key_configured:
        return Decision("local", "MINERU_API_KEY 未配置，已降级本地引擎", True)
    if not settings.upload_ack:
        return Decision("local", "未确认数据外发（PDF_EXTRACT_UPLOAD_ACK），已降级本地引擎", True)
    return Decision("mineru", "云端条件齐备，使用 MinerU", False)


def _require_cloud_ready(settings: Settings) -> None:
    """校验云端引擎的前置条件。

    Args:
        settings: 运行配置。

    Raises:
        EngineUnavailable: 前置条件不满足。
    """
    if not settings.api_key_configured:
        raise EngineUnavailable(
            "未配置 MINERU_API_KEY，无法使用云端引擎",
            fallback_cmd="--engine local",
        )
    if not settings.upload_ack:
        raise EngineUnavailable(
            "未确认数据外发，云端引擎已拦截；请设置 PDF_EXTRACT_UPLOAD_ACK=true 或加 --ack-upload",
            fallback_cmd="--engine local",
        )


def needs_manual_review(info: PageInfo) -> bool:
    """判断页面是否需要人工复核。

    Args:
        info: 页级信息。

    Returns:
        乱码或"纯图片且无文本层"时为 True。
    """
    return bool(info.needs_manual_review)


def reparse_page(
    tables: list[TableMetrics],
    empty_limit: float,
    consistency_limit: float,
) -> tuple[bool, str]:
    """判断单页是否需要页级重解析。

    仅当页面含表格且平均列一致性低于阈值或平均空值率高于阈值时返回 True。

    Args:
        tables: 本页所有表格的结构指标。
        empty_limit: 空值率阈值。
        consistency_limit: 列一致性阈值。

    Returns:
        ``(是否需要重解析, 说明)``。
    """
    if not tables:
        return False, ""
    empty_ratio = round(sum(item.empty_ratio for item in tables) / len(tables), 4)
    consistency = round(sum(item.col_consistency for item in tables) / len(tables), 4)
    if consistency < consistency_limit or empty_ratio > empty_limit:
        return True, f"列一致性 {consistency} / 空值率 {empty_ratio} 未达阈值"
    return False, ""


def route_page(
    info: PageInfo,
    tables: list[TableMetrics],
    empty_limit: float,
    consistency_limit: float,
) -> tuple[str, str]:
    """计算单页路由。

    Args:
        info: 页级信息。
        tables: 本页所有表格的结构指标。
        empty_limit: 空值率阈值。
        consistency_limit: 列一致性阈值。

    Returns:
        ``(路由, 说明)``，路由取 ``review`` / ``reparse`` / ``keep``。
    """
    if needs_manual_review(info):
        return "review", "需人工复核（乱码或无文本层）"
    should_reparse, note = reparse_page(tables, empty_limit, consistency_limit)
    if should_reparse:
        return "reparse", note
    return "keep", ""


def drop_boilerplate(blocks: list[Block], page_count: int) -> list[Block]:
    """清理跨页重复页眉页脚与纯页码行。

    Args:
        blocks: 原始内容块。
        page_count: 文档总页数。

    Returns:
        清理后的内容块列表。
    """
    from .merger import cleanup_blocks  # noqa: PLC0415  延迟导入避免模块环

    return cleanup_blocks(blocks, page_count)
