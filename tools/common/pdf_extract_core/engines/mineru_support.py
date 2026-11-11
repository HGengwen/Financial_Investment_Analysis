"""MinerU 云端引擎的纯辅助逻辑：限额解析、分段规划、响应校验与错误映射。

与 ``mineru_api`` 分离，便于单测聚焦、避免单文件过长。
"""

from __future__ import annotations

import json
import re
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx

from ..models import Block, PageInfo
from .base import (
    EngineAuthError,
    EngineError,
    EngineNetworkError,
    EngineQuotaError,
    EngineSchemaError,
    EngineTimeoutError,
    EngineUnavailable,
)

# 统一降级提示，所有异常都携带该片段
FALLBACK = "--engine local"

# 轮询终态与失败态：其余状态一律视为进行中
DONE_STATES = {"completed", "done", "success", "finished"}
FAILED_STATES = {"failed", "error", "canceled", "cancelled"}
# 轮询期间允许的连续网络失败次数
MAX_POLL_FAILURES = 5

# ZIP 内结果文件的回退顺序
RESULT_FILES = (
    "layout.json",
    "middle_json.json",
    "content_list_v2.json",
    "content_list.json",
)

# 官方业务错误码分组（HTTP 200 但 code != 0）
QUOTA_CODES = {-60005, -60006, -60009, -60018, -60019}
AUTH_CODES = {-60013}
NETWORK_CODES = {-60001, -60007, -60008, -60022}

# 上传文件名中不允许出现的路径分隔符与控制字符
_ILLEGAL_NAME_RE = re.compile(r"[\\/\x00-\x1f\x7f]")


def extract_limits(usage: dict[str, Any]) -> dict[str, int | None]:
    """从 ``/usage`` 响应中提取上传限制。

    Args:
        usage: 服务端返回的用量字典，允许 ``data`` / ``limits`` 包裹。

    Returns:
        含 ``max_pages_per_file`` 与 ``max_file_size_bytes`` 的字典，缺失为 None。
    """
    payload = usage.get("data") if isinstance(usage.get("data"), dict) else usage
    limits = payload.get("limits") if isinstance(payload.get("limits"), dict) else {}
    if not limits:
        limits = payload.get("limit") if isinstance(payload.get("limit"), dict) else {}

    return {
        "max_pages_per_file": _as_int(
            limits.get("max_pages_per_file") or limits.get("pages_per_file")
        ),
        "max_file_size_bytes": _as_int(
            limits.get("max_file_size_bytes") or limits.get("file_size_bytes")
        ),
    }


def _as_int(value: Any) -> int | None:
    """把字段安全转换为整数。

    Args:
        value: 原始字段值。

    Returns:
        整数值；无法转换时返回 None。
    """
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def page_count(pdf_path: Path) -> int:
    """读取 PDF 总页数。

    独立成模块级函数，便于测试替换而不构造超长 PDF。

    Args:
        pdf_path: PDF 路径。

    Returns:
        总页数。

    Raises:
        EngineUnavailable: 未安装 PyMuPDF。
        EngineError: 无法打开 PDF。
    """
    try:
        import fitz  # noqa: PLC0415  延迟导入，避免无依赖时模块级失败
    except ImportError as exc:
        raise EngineUnavailable(
            "缺少 PyMuPDF，请执行 pip install pymupdf",
            fallback_cmd="pip install pymupdf",
        ) from exc
    try:
        with fitz.open(str(pdf_path)) as document:
            return int(document.page_count)
    except Exception as exc:  # noqa: BLE001  PyMuPDF 异常类型不稳定
        raise EngineError(f"无法打开 PDF: {exc}", fallback_cmd=FALLBACK) from exc


def safe_upload_name(name: str) -> str:
    """清洗上传文件名，替换路径分隔符与控制字符。

    Args:
        name: 原始文件名。

    Returns:
        可安全上传的文件名，空名回退为 ``document.pdf``。
    """
    cleaned = _ILLEGAL_NAME_RE.sub("_", name).strip().lstrip(".")
    return cleaned or "document.pdf"


def consecutive_groups(indices: list[int]) -> list[list[int]]:
    """把升序页码拆分为连续分组。

    Args:
        indices: 升序去重后的页码列表。

    Returns:
        连续页码构成的二维列表。
    """
    groups: list[list[int]] = []
    for index in indices:
        if groups and index == groups[-1][-1] + 1:
            groups[-1].append(index)
        else:
            groups.append([index])
    return groups


def plan_ranges(
    total_pages: int,
    pages: list[int] | None,
    max_pages_per_chunk: int,
    limits: dict[str, int | None],
) -> list[tuple[int, int]]:
    """按连续页码切分请求区间。

    Args:
        total_pages: PDF 总页数。
        pages: 0 索引页码列表或 ``None``。
        max_pages_per_chunk: 本地配置的单任务最大页数。
        limits: 服务端限额。

    Returns:
        ``(起始页, 结束页)`` 列表，均为 0 基闭区间。
    """
    limit = chunk_limit(max_pages_per_chunk, limits)
    selected = selected_pages(total_pages, pages)

    ranges: list[tuple[int, int]] = []
    for group in consecutive_groups(selected):
        for offset in range(0, len(group), limit):
            chunk = group[offset : offset + limit]
            ranges.append((chunk[0], chunk[-1]))
    return ranges


def chunk_limit(max_pages_per_chunk: int, limits: dict[str, int | None]) -> int:
    """计算单段页数上限：取本地配置与服务端限额的较小值。

    Args:
        max_pages_per_chunk: 本地配置的单任务最大页数。
        limits: 服务端限额。

    Returns:
        实际单段页数上限（正整数）。
    """
    limit = max_pages_per_chunk if max_pages_per_chunk > 0 else 200
    remote_limit = limits.get("max_pages_per_file")
    if remote_limit and remote_limit > 0:
        limit = min(limit, remote_limit)
    return limit


def selected_pages(total_pages: int, pages: list[int] | None) -> list[int]:
    """归一化待解析页码为升序去重列表。

    Args:
        total_pages: PDF 总页数。
        pages: 0 索引页码列表或 ``None``（全部页）。

    Returns:
        升序去重后的页码列表。
    """
    if pages is None:
        return list(range(total_pages))
    return sorted({index for index in pages if 0 <= index < total_pages})


def plan_ranges_by_sections(
    total_pages: int,
    pages: list[int] | None,
    limit: int,
    boundaries: list[dict[str, Any]],
) -> list[tuple[int, int]]:
    """按章节边界切分请求区间（仅云端真实链路使用）。

    每段尽量填满 ``limit`` 页，并在窗口内优先选择靠近段尾的章节起始页作为
    切点；若窗口内没有"足够靠后"的章节边界（会造成过小分段），则直接按
    ``limit`` 硬切，避免产生 1~2 页的碎片段。

    Args:
        total_pages: PDF 总页数。
        pages: 0 索引页码列表或 ``None``。
        limit: 单段页数上限。
        boundaries: 章节边界，每项含 ``page``（0 基）。

    Returns:
        ``(起始页, 结束页)`` 列表，均为 0 基闭区间。
    """
    selected = selected_pages(total_pages, pages)
    if not selected:
        return []
    if limit <= 0:
        limit = 200
    min_chunk = max(1, limit // 2)
    boundary_pages = sorted(
        {
            int(item.get("page", 0))
            for item in boundaries
            if isinstance(item, dict) and not isinstance(item.get("page", 0), bool)
        }
    )

    ranges: list[tuple[int, int]] = []
    for group in consecutive_groups(selected):
        group_end = group[-1]
        cursor = group[0]
        while cursor <= group_end:
            remaining = group_end - cursor + 1
            if remaining <= limit:
                ranges.append((cursor, group_end))
                break
            window_end = cursor + limit - 1
            # 只在"切完后剩下的这一章已足够长"的边界处断开
            candidates = [
                page
                for page in boundary_pages
                if cursor + min_chunk <= page <= window_end
            ]
            if candidates:
                next_start = max(candidates)
                ranges.append((cursor, next_start - 1))
                cursor = next_start
            else:
                ranges.append((cursor, window_end))
                cursor = window_end + 1
    return ranges


def merge_pages(page_infos: list[PageInfo]) -> list[PageInfo]:
    """按页码合并并去重分段结果。

    Args:
        page_infos: 各段页面信息。

    Returns:
        升序去重后的页面信息列表。
    """
    merged: dict[int, PageInfo] = {}
    for info in page_infos:
        merged.setdefault(info.page, info)
    return [merged[index] for index in sorted(merged)]


def document_title(blocks: list[Block], fallback: str) -> str:
    """取首个标题块作为文档标题。

    Args:
        blocks: 内容块。
        fallback: 兜底标题（文件名词干）。

    Returns:
        单行标题。
    """
    for block in blocks:
        if block.type == "title" and block.text.strip():
            return re.sub(r"\s+", " ", block.text).strip()
    return fallback


def classify_pdf_type(pages: list[PageInfo]) -> str:
    """根据文本层页数占比推断文档分类。

    Args:
        pages: 页面信息。

    Returns:
        ``text_based`` / ``mixed`` / ``scanned``。
    """
    if not pages:
        return "text_based"
    ratio = sum(1 for info in pages if info.text_layer) / len(pages)
    if ratio < 0.1:
        return "scanned"
    if ratio < 0.9:
        return "mixed"
    return "text_based"


def api_url(base_url: str, path: str) -> str:
    """拼接接口地址。

    Args:
        base_url: 接口根地址。
        path: 以 ``/`` 开头的接口路径。

    Returns:
        绝对 URL。
    """
    return f"{base_url.rstrip('/')}{path}"


def model_version_of(value: str) -> str:
    """确定下发的 ``model_version``。

    Args:
        value: 配置中的模型档位。

    Returns:
        ``pipeline`` 或 ``vlm``；``auto`` 回退 ``vlm``。
    """
    cleaned = value.strip().lower()
    return cleaned if cleaned in {"pipeline", "vlm"} else "vlm"


def select_result(data: dict[str, Any]) -> dict[str, Any]:
    """从批量查询结果中取出当前文件条目。

    Args:
        data: 响应的 ``data`` 节点。

    Returns:
        单个文件的解析结果；无列表时返回原字典。
    """
    results = data.get("extract_result") or data.get("results")
    if isinstance(results, list):
        for item in results:
            if isinstance(item, dict):
                return item
    return data


def data_of(payload: dict[str, Any]) -> dict[str, Any]:
    """取出响应中的 ``data`` 节点。

    Args:
        payload: 完整响应。

    Returns:
        ``data`` 字典；不存在时返回原字典。
    """
    data = payload.get("data")
    return data if isinstance(data, dict) else payload


def result_url(data: dict[str, Any]) -> str:
    """从终态数据中提取 ZIP 下载地址。

    Args:
        data: 任务数据。

    Returns:
        下载地址；未找到返回空串。
    """
    for key in ("full_zip_url", "zip_url", "result_url", "download_url"):
        if data.get(key):
            return str(data[key])
    results = data.get("extract_result") or data.get("results") or []
    if isinstance(results, list):
        for item in results:
            if isinstance(item, dict):
                for key in ("full_zip_url", "zip_url", "result_url"):
                    if item.get(key):
                        return str(item[key])
    return ""


def pick_file(names: list[str], suffix: str) -> str:
    """在 ZIP 文件列表中挑选以指定后缀结尾的文件。

    Args:
        names: ZIP 内文件名。
        suffix: 目标后缀。

    Returns:
        匹配的文件名；无匹配返回空串。
    """
    for name in names:
        if name.lower().endswith(suffix):
            return name
    return ""


def load_json(archive: zipfile.ZipFile, name: str) -> Any:
    """读取 ZIP 内 JSON 文件。

    Args:
        archive: ZIP 对象。
        name: 文件名。

    Returns:
        解析后的 JSON 数据。

    Raises:
        EngineSchemaError: 内容不是合法 JSON。
    """
    try:
        return json.loads(archive.read(name).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EngineSchemaError(f"结果文件 {name} 不是合法 JSON", fallback_cmd=FALLBACK) from exc


def parse_json(response: httpx.Response, *, action: str) -> dict[str, Any]:
    """解析 JSON 响应。

    Args:
        response: HTTP 响应。
        action: 动作描述。

    Returns:
        JSON 字典。

    Raises:
        EngineError: 响应不是 JSON 对象。
    """
    try:
        payload = response.json()
    except ValueError as exc:
        raise EngineError(f"{action}响应不是合法 JSON", fallback_cmd=FALLBACK) from exc
    if not isinstance(payload, dict):
        raise EngineError(f"{action}响应不是 JSON 对象", fallback_cmd=FALLBACK)
    return payload


def server_message(response: httpx.Response) -> str:
    """提取服务端错误消息，避免输出整页 HTML。

    Args:
        response: HTTP 响应。

    Returns:
        简短错误文本。
    """
    try:
        payload = response.json()
    except ValueError:
        return response.text[:200] or "无错误详情"
    if isinstance(payload, dict):
        return str(
            payload.get("msg") or payload.get("message") or payload.get("code") or payload
        )[:200]
    return str(payload)[:200]


def raise_for_status(response: httpx.Response, *, action: str) -> None:
    """把 HTTP 状态码翻译为自有异常。

    Args:
        response: HTTP 响应。
        action: 动作描述。

    Raises:
        EngineAuthError: 401/403。
        EngineQuotaError: 429/413 或配额类文案。
        EngineTimeoutError: 408。
        EngineNetworkError: 5xx。
        EngineError: 其他错误。
    """
    status = response.status_code
    if status < 400:
        return
    message = server_message(response)
    if status in (401, 403):
        raise EngineAuthError(f"{action}鉴权失败（HTTP {status}）：{message}", fallback_cmd=FALLBACK)
    if status == 429:
        raise EngineQuotaError(
            f"{action}触发限流/配额不足（HTTP 429）：{message}", fallback_cmd=FALLBACK
        )
    if status == 413:
        raise EngineQuotaError(f"{action}文件超出限制（HTTP 413）：{message}", fallback_cmd=FALLBACK)
    if status == 408:
        raise EngineTimeoutError(f"{action}超时（HTTP 408）：{message}", fallback_cmd=FALLBACK)
    if status >= 500:
        raise EngineNetworkError(
            f"{action}服务不可用（HTTP {status}）：{message}", fallback_cmd=FALLBACK
        )
    lowered = message.lower()
    if "quota" in lowered or "limit" in lowered or "配额" in message or "上限" in message:
        raise EngineQuotaError(f"{action}失败（HTTP {status}）：{message}", fallback_cmd=FALLBACK)
    raise EngineError(f"{action}失败（HTTP {status}）：{message}", fallback_cmd=FALLBACK)


def raise_for_code(payload: dict[str, Any], *, action: str) -> None:
    """把官方业务错误码翻译为自有异常（HTTP 200 但 code != 0）。

    Args:
        payload: 完整响应。
        action: 动作描述。

    Raises:
        EngineQuotaError: 配额/页数/体积超限。
        EngineAuthError: 鉴权失败。
        EngineNetworkError: 服务暂时不可用。
        EngineError: 其他业务错误。
    """
    raw_code = payload.get("code")
    if raw_code is None:
        return
    try:
        code = int(raw_code)
    except (TypeError, ValueError):
        return
    if code == 0:
        return

    message = str(payload.get("msg") or payload.get("message") or f"code={code}")
    text = f"{action}失败（code {code}）：{message}"
    if code in QUOTA_CODES:
        raise EngineQuotaError(text, fallback_cmd=FALLBACK)
    if code in AUTH_CODES:
        raise EngineAuthError(text, fallback_cmd=FALLBACK)
    if code in NETWORK_CODES:
        raise EngineNetworkError(text, fallback_cmd=FALLBACK)
    raise EngineError(text, fallback_cmd=FALLBACK)


def wait(seconds: float) -> None:
    """等待指定秒数（独立函数便于测试替换）。

    Args:
        seconds: 等待秒数。
    """
    if seconds > 0:
        time.sleep(seconds)
