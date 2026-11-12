"""MinerU 官方 v4 云端 VLM 引擎。

流程：配额探测 → 创建任务 → 预签名上传 → 轮询 → ZIP 下载 → 归一化。
所有 HTTP 调用集中在 :meth:`MineruEngine._request`，测试可注入
``httpx.MockTransport`` 客户端或直接替换该方法，避免真实网络请求。
"""

from __future__ import annotations

import hashlib
import io
import logging
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx

from ..config import Settings
from ..models import Block, Document, ExtractionResult, PageInfo
from ..normalizer import normalize
from . import mineru_support as support
from .base import (
    EngineAuthError,
    EngineError,
    EngineNetworkError,
    EngineProtocol,
    EngineQuotaError,
    EngineSchemaError,
    EngineTimeoutError,
    EngineUnavailable,
)

_FALLBACK = support.FALLBACK


class MineruEngine(EngineProtocol):
    """基于 MinerU 官方 REST 接口的云端引擎。

    Args:
        client: 可注入的 ``httpx.Client``（测试用 ``MockTransport``）；
            注入时由调用方负责关闭，引擎不再重复关闭。
    """

    name = "mineru"

    def __init__(self, client: httpx.Client | None = None) -> None:
        """初始化引擎。

        Args:
            client: 可注入的 HTTP 客户端。
        """
        self._injected_client = client
        self._usage_cache: dict[str, Any] | None = None
        self._retry_settings: Settings | None = None
        self._retries: list[dict[str, Any]] = []
        self._retry_exhausted = False

    #: 仅轮询阶段的 403 视为服务端瞬时鉴权异常（2026-11-11 实测后重试成功）
    _POLL_403_ACTIONS = frozenset({"轮询任务"})

    @property
    def retries(self) -> list[dict[str, Any]]:
        """本次提取累计的重试记录（副本，供上层透传）。"""
        return [dict(item) for item in self._retries]

    @property
    def retry_exhausted(self) -> bool:
        """最近一次请求是否因重试次数耗尽而失败。"""
        return self._retry_exhausted

    def _begin_retry_session(self, settings: Settings) -> None:
        """为一次新的提取重置重试上下文。

        Args:
            settings: 本次运行配置（决定重试次数与退避参数）。
        """
        self._retry_settings = settings
        self._retries = []
        self._retry_exhausted = False

    # ------------------------------------------------------------------ 公共接口
    def extract(
        self,
        pdf_path: Path,
        settings: Settings,
        pages: list[int] | None = None,
        profile: dict[str, Any] | None = None,
    ) -> ExtractionResult:
        """调用云端解析 PDF 并归一化为结构化文档。

        页数超过 ``settings.max_pages_per_chunk``（且不超过服务端单文件上限）时，
        按连续页码切段，逐段解析后用 ``page_offset`` 合并，最终页码保持连续。

        Args:
            pdf_path: PDF 路径。
            settings: 运行配置。
            pages: 0 索引页码列表，``None`` 表示全部页面。
            profile: 由 ``pipeline`` 阶段一预检得到的结构档案（可空）。

        Returns:
            结构化提取结果。

        Raises:
            EngineUnavailable: 缺少 Key 或未确认数据外发。
            EngineAuthError: 鉴权失败。
            EngineQuotaError: 配额/体积超限。
            EngineNetworkError: 网络异常。
            EngineTimeoutError: 轮询超时。
            EngineError: 结果包结构异常。
            FileNotFoundError: PDF 不存在。
        """
        path = Path(pdf_path)
        if not path.exists():
            raise FileNotFoundError(f"PDF 文件不存在: {path}")
        self._require_ready(settings)
        self._begin_retry_session(settings)

        started = time.perf_counter()
        pdf_bytes = path.read_bytes()
        total_pages = support.page_count(path)
        warnings: list[str] = []

        limits = self._probe_limits(settings, warnings)
        max_bytes = limits.get("max_file_size_bytes")
        if max_bytes is not None and len(pdf_bytes) > max_bytes:
            raise EngineQuotaError(
                f"文件体积 {len(pdf_bytes)} 字节，超过服务端上限 {max_bytes} 字节",
                fallback_cmd=_FALLBACK,
            )

        ranges = self._plan_ranges(path, settings, total_pages, pages, limits, profile)
        if not ranges:
            raise EngineError("没有可解析的页面", fallback_cmd=_FALLBACK)

        blocks: list[Block] = []
        page_infos: list[PageInfo] = []
        task_ids: list[str] = []
        client, owned = self._make_client(settings)
        try:
            for start, end in ranges:
                payload, batch_id = self._parse_chunk(
                    client,
                    settings,
                    path.name,
                    pdf_bytes,
                    start,
                    end,
                    include_range=len(ranges) > 1 or start != 0 or end != total_pages - 1,
                )
                if batch_id:
                    task_ids.append(batch_id)
                chunk_blocks, chunk_pages = normalize(payload, page_offset=start)
                blocks.extend(chunk_blocks)
                page_infos.extend(chunk_pages)

            pages_sorted = support.merge_pages(page_infos)
            document = Document(
                source=path,
                page_count=total_pages,
                pages=pages_sorted,
                blocks=blocks,
                title=support.document_title(blocks, path.stem),
                pdf_type=support.classify_pdf_type(pages_sorted),
                warnings=warnings,
            )

            reparse_records = self._reparse_invalid_pages(
                client, settings, path.name, pdf_bytes, document, warnings
            )
        finally:
            if owned:
                client.close()

        if len(ranges) > 1:
            warnings.append(
                f"文档 {total_pages} 页超过单段上限，已按章节边界拆分 "
                f"{len(ranges)} 段云端解析"
            )

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return ExtractionResult(
            doc=document,
            engine=self.name,
            degraded=False,
            elapsed_ms=elapsed_ms,
            settings_snapshot={
                "base_url": settings.base_url,
                "model_version": settings.resolved_model_version,
                "language": settings.language,
                "tier": settings.tier,
                "chunks": len(ranges),
                "allow_chunking": settings.allow_chunking,
                "allow_reparse": settings.allow_reparse,
                "limits": limits,
            },
            task_id=",".join(task_ids),
            reparse_pages=reparse_records,
            retries=self.retries,
        )

    def _plan_ranges(
        self,
        path: Path,
        settings: Settings,
        total_pages: int,
        pages: list[int] | None,
        limits: dict[str, int | None],
        profile: dict[str, Any] | None = None,
    ) -> list[tuple[int, int]]:
        """规划云端分段区间（仅云端真实链路）。

        未超过单段上限时不读章节边界；超限且关闭分段则报错；
        超限且允许分段时优先使用 pipeline 阶段一的预检档案，缺失时本地补检。

        Args:
            path: PDF 路径。
            settings: 运行配置。
            total_pages: PDF 总页数。
            pages: 0 索引页码列表或 ``None``。
            limits: 服务端限额。
            profile: 阶段一预检档案（含 ``section_boundaries``）。

        Returns:
            ``(起始页, 结束页)`` 闭区间列表。

        Raises:
            EngineQuotaError: 超过单段上限且已禁用分段。
        """
        limit = support.chunk_limit(settings.max_pages_per_chunk, limits)
        selected = support.selected_pages(total_pages, pages)
        if len(selected) <= limit:
            return support.plan_ranges(total_pages, pages, settings.max_pages_per_chunk, limits)

        if not settings.allow_chunking:
            raise EngineQuotaError(
                f"文档共 {len(selected)} 页，超过单段上限 {limit} 页，"
                "且已禁用分段（PDF_EXTRACT_ALLOW_CHUNKING=false）；"
                "请开启分段或加 --allow-chunking",
                fallback_cmd=_FALLBACK,
            )

        boundaries = (profile or {}).get("section_boundaries")
        if not boundaries:
            from ..preflight import profile_pdf  # noqa: PLC0415  延迟导入避免循环依赖

            try:
                boundaries = profile_pdf(path).get("section_boundaries") or []
            except Exception:  # noqa: BLE001  预检失败时退化为等页数硬切
                boundaries = []
        return support.plan_ranges_by_sections(total_pages, pages, limit, boundaries or [])

    def _reparse_invalid_pages(
        self,
        client: httpx.Client,
        settings: Settings,
        file_name: str,
        pdf_bytes: bytes,
        document: Document,
        warnings: list[str],
    ) -> list[dict[str, Any]]:
        """对表格质量异常的页执行页级重解析（仅云端真实链路）。

        仅在 ``settings.allow_reparse`` 为真时执行，最多处理
        ``settings.max_reparse_pages`` 页；重解析成功的页会替换原有块。

        Args:
            client: HTTP 客户端。
            settings: 运行配置。
            file_name: 上传文件名。
            pdf_bytes: PDF 字节。
            document: 首轮解析得到的文档（就地更新 ``blocks`` / ``pages``）。
            warnings: 告警列表（就地追加）。

        Returns:
            重解析记录，每项含 ``page`` 与 ``reason``；未启用时为空列表。
        """
        if not settings.allow_reparse:
            return []

        from ..quality import page_metrics  # noqa: PLC0415  延迟导入避免循环依赖

        targets = [item for item in page_metrics(document, settings) if item.route == "reparse"]
        if not targets:
            return []

        limit = max(0, settings.max_reparse_pages)
        selected = targets[:limit]
        if len(targets) > limit:
            warnings.append(
                f"命中 {len(targets)} 页待重解析，超过上限 {limit} 页，仅处理前 {limit} 页"
            )

        records: list[dict[str, Any]] = []
        pages = {info.page: info for info in document.pages}
        replacements: dict[int, list[Block]] = {}

        for item in selected:
            payload, _ = self._parse_chunk(
                client,
                settings,
                file_name,
                pdf_bytes,
                item.page,
                item.page,
                include_range=True,
            )
            chunk_blocks, chunk_pages = normalize(payload, page_offset=item.page)
            if not chunk_blocks:
                continue
            replacements[item.page] = chunk_blocks
            for info in chunk_pages:
                pages[info.page] = info
            records.append(
                {"page": item.page, "reason": item.note or "表格结构未达质量阈值"}
            )

        if records:
            from ..merger import apply_page_reparse  # noqa: PLC0415  延迟导入避免循环依赖

            document.blocks = apply_page_reparse(document.blocks, replacements)
            document.pages = [pages[index] for index in sorted(pages)]
        return records

    def usage(self, settings: Settings) -> dict[str, Any]:
        """查询云端配额与可用性，供 ``preflight.usage_info`` 调用。

        不抛异常：Key 缺失或网络失败时返回 ``available=False`` 与原因。

        Args:
            settings: 运行配置。

        Returns:
            含 ``engine`` / ``available`` / ``quota`` / ``reason`` / ``limits`` 的字典。
        """
        base: dict[str, Any] = {
            "engine": self.name,
            "available": False,
            "quota": None,
            "limits": {},
            "reason": "",
        }
        if not settings.api_key_configured:
            base["reason"] = "MINERU_API_KEY 未配置"
            return base
        try:
            payload = self._fetch_usage(settings)
        except EngineError as exc:
            base["reason"] = str(exc)
            base["fallback_cmd"] = exc.fallback_cmd
            return base
        base.update(
            {"available": True, "quota": payload, "limits": support.extract_limits(payload)}
        )
        return base

    def close(self) -> None:
        """关闭注入的客户端（仅当由外部注入时）。"""
        if self._injected_client is not None:
            self._injected_client.close()

    # ------------------------------------------------------------------ 任务步骤
    def _require_ready(self, settings: Settings) -> None:
        """校验云端引擎的前置条件。

        Args:
            settings: 运行配置。

        Raises:
            EngineUnavailable: 缺少 Key 或未确认数据外发。
        """
        if not settings.api_key_configured:
            raise EngineUnavailable(
                "未配置 MINERU_API_KEY，无法使用云端引擎", fallback_cmd=_FALLBACK
            )
        if not settings.upload_ack:
            raise EngineUnavailable(
                "未确认数据外发，云端引擎已拦截；请设置 "
                "PDF_EXTRACT_UPLOAD_ACK=true 或加 --ack-upload",
                fallback_cmd=_FALLBACK,
            )

    def _probe_limits(self, settings: Settings, warnings: list[str]) -> dict[str, int | None]:
        """探测服务端上传限制，网络失败时降级为默认值。

        Args:
            settings: 运行配置。
            warnings: 告警列表（就地追加）。

        Returns:
            限额字典。

        Raises:
            EngineAuthError: 鉴权失败。
            EngineQuotaError: 触发限流/配额不足。
        """
        try:
            return support.extract_limits(self._fetch_usage(settings))
        except (EngineAuthError, EngineQuotaError):
            raise
        except EngineError as exc:
            warnings.append(f"配额探测失败，未校验上传限制：{exc}")
            return {"max_pages_per_file": None, "max_file_size_bytes": None}

    def _parse_chunk(
        self,
        client: httpx.Client,
        settings: Settings,
        file_name: str,
        pdf_bytes: bytes,
        start: int,
        end: int,
        *,
        include_range: bool,
    ) -> tuple[dict[str, Any], str]:
        """创建任务、上传、轮询并下载单段结果。

        Args:
            client: HTTP 客户端。
            settings: 运行配置。
            file_name: 上传文件名。
            pdf_bytes: PDF 字节。
            start: 本段起始页（0 基，含）。
            end: 本段结束页（0 基，含）。
            include_range: 是否在请求中下发 ``page_ranges``。

        Returns:
            ``(归一化层可直接消费的 JSON 字典, batch_id)``。
        """
        batch_id, upload_url = self._create_task(
            client, settings, file_name, pdf_bytes, start, end, include_range=include_range
        )
        self._upload(client, upload_url, pdf_bytes)
        entry = self._poll_task(client, settings, batch_id)
        return self._download_payload(client, entry), batch_id

    def _create_task(
        self,
        client: httpx.Client,
        settings: Settings,
        file_name: str,
        pdf_bytes: bytes,
        start: int,
        end: int,
        *,
        include_range: bool,
    ) -> tuple[str, str]:
        """调用批量上传接口创建解析任务。

        Args:
            client: HTTP 客户端。
            settings: 运行配置。
            file_name: 上传文件名。
            pdf_bytes: PDF 字节。
            start: 本段起始页（0 基）。
            end: 本段结束页（0 基）。
            include_range: 是否下发 ``page_ranges``。

        Returns:
            ``(batch_id, 预签名上传地址)``。

        Raises:
            EngineError: 响应缺少 ``batch_id`` 或上传地址。
        """
        digest = hashlib.sha256(pdf_bytes).hexdigest()[:32]
        file_entry: dict[str, Any] = {
            "name": support.safe_upload_name(file_name),
            "data_id": digest,
        }
        if include_range:
            file_entry["page_ranges"] = f"{start + 1}-{end + 1}"
        body: dict[str, Any] = {
            "files": [file_entry],
            "model_version": support.model_version_of(settings.resolved_model_version),
            "language": settings.language,
        }
        response = self._request(
            client,
            "POST",
            support.api_url(settings.base_url, "/file-urls/batch"),
            action="创建任务",
            json=body,
        )
        support.raise_for_status(response, action="创建任务")
        payload = support.parse_json(response, action="创建任务")
        support.raise_for_code(payload, action="创建任务")

        data = support.data_of(payload)
        batch_id = str(data.get("batch_id") or data.get("task_id") or "")
        urls = data.get("file_urls") or []
        upload_url = str(urls[0]) if urls else ""
        if not batch_id or not upload_url:
            raise EngineError(
                "创建任务响应缺少 batch_id 或 file_urls", fallback_cmd=_FALLBACK
            )
        return batch_id, upload_url

    def _upload(self, client: httpx.Client, upload_url: str, pdf_bytes: bytes) -> None:
        """PUT 上传 PDF 字节（不携带 Authorization，避免破坏预签名）。

        Args:
            client: HTTP 客户端。
            upload_url: 预签名上传地址。
            pdf_bytes: PDF 字节。

        Raises:
            EngineQuotaError: 服务端返回 413。
            EngineError: 其他上传失败。
        """
        response = self._request(
            client, "PUT", upload_url, action="上传文件", content=pdf_bytes, auth=False
        )
        if response.status_code == 413:
            raise EngineQuotaError("服务端拒绝上传：文件超出体积限制", fallback_cmd=_FALLBACK)
        if response.status_code >= 400:
            raise EngineError(
                f"上传失败（HTTP {response.status_code}）："
                f"{support.server_message(response)}",
                fallback_cmd=_FALLBACK,
            )

    def _poll_task(
        self,
        client: httpx.Client,
        settings: Settings,
        batch_id: str,
    ) -> dict[str, Any]:
        """轮询批量任务直到终态。

        Args:
            client: HTTP 客户端。
            settings: 运行配置。
            batch_id: 批量任务 ID。

        Returns:
            终态文件条目（含 ``full_zip_url``）。

        Raises:
            EngineTimeoutError: 轮询超时。
            EngineNetworkError: 连续网络失败。
            EngineError: 任务失败或响应异常。
        """
        deadline = time.monotonic() + max(settings.poll_timeout, 0)
        interval = max(settings.poll_interval, 0.0)
        failures = 0

        while time.monotonic() < deadline:
            try:
                response = self._request(
                    client,
                    "GET",
                    support.api_url(settings.base_url, f"/extract-results/batch/{batch_id}"),
                    action="轮询任务",
                )
            except (EngineNetworkError, EngineTimeoutError) as exc:
                failures += 1
                if failures >= support.MAX_POLL_FAILURES:
                    raise EngineNetworkError(
                        f"轮询连续失败 {failures} 次：{exc}", fallback_cmd=_FALLBACK
                    ) from exc
                support.wait(interval)
                continue

            failures = 0
            # 轮询期间的 5xx 视为暂时性错误，继续等待
            if response.status_code >= 500:
                support.wait(interval)
                continue
            support.raise_for_status(response, action="轮询任务")
            payload = support.parse_json(response, action="轮询任务")
            support.raise_for_code(payload, action="轮询任务")

            entry = support.select_result(support.data_of(payload))
            status = str(entry.get("state") or entry.get("status") or "").lower()
            if status in support.DONE_STATES or support.result_url(entry):
                return entry
            if status in support.FAILED_STATES:
                message = entry.get("err_msg") or entry.get("msg") or "任务失败"
                raise EngineError(
                    f"云端任务 {batch_id} 失败：{message}", fallback_cmd=_FALLBACK
                )
            support.wait(interval)

        raise EngineTimeoutError(
            f"任务 {batch_id} 轮询超时（>{settings.poll_timeout}s）", fallback_cmd=_FALLBACK
        )

    def _download_payload(self, client: httpx.Client, entry: dict[str, Any]) -> dict[str, Any]:
        """下载结果 ZIP，取出首个可解析的 JSON 载荷。

        Args:
            client: HTTP 客户端。
            entry: 终态文件条目。

        Returns:
            归一化层可直接消费的字典。

        Raises:
            EngineSchemaError: ZIP 损坏或缺少可解析 JSON。
            EngineError: 缺少下载地址。
        """
        url = support.result_url(entry)
        if not url:
            raise EngineError("任务完成但响应中没有结果下载地址", fallback_cmd=_FALLBACK)

        response = self._request(client, "GET", url, action="下载结果", auth=False)
        support.raise_for_status(response, action="下载结果")

        try:
            archive = zipfile.ZipFile(io.BytesIO(response.content))
        except zipfile.BadZipFile as exc:
            raise EngineSchemaError("结果包不是合法 ZIP，可能被截断", fallback_cmd=_FALLBACK) from exc

        names = archive.namelist()
        for suffix in support.RESULT_FILES:
            name = support.pick_file(names, suffix)
            if not name:
                continue
            payload = support.load_json(archive, name)
            if isinstance(payload, dict):
                return payload
            if isinstance(payload, list):
                # middle_json 少数版本直接给出页面数组
                first = payload[0] if payload else None
                if isinstance(first, dict) and (
                    "para_blocks" in first or "preproc_blocks" in first
                ):
                    return {"pages": payload}
                key = "content_list_v2" if "v2" in suffix else "content_list"
                return {key: payload}
        raise EngineSchemaError(
            f"结果包缺少 layout.json / middle_json / content_list(_v2)"
            f"（共 {len(names)} 个文件）",
            fallback_cmd=_FALLBACK,
        )

    # ------------------------------------------------------------------ HTTP 层
    def _fetch_usage(self, settings: Settings) -> dict[str, Any]:
        """请求配额接口并返回原始响应。

        Args:
            settings: 运行配置。

        Returns:
            配额响应字典。

        Raises:
            EngineError: 网络或业务错误。
        """
        if self._usage_cache is not None:
            return self._usage_cache
        if self._retry_settings is None:
            self._retry_settings = settings
        client, owned = self._make_client(settings)
        try:
            response = self._request(
                client, "GET", support.api_url(settings.base_url, "/usage"), action="查询配额"
            )
        finally:
            if owned:
                client.close()
        support.raise_for_status(response, action="查询配额")
        payload = support.parse_json(response, action="查询配额")
        support.raise_for_code(payload, action="查询配额")
        self._usage_cache = payload
        return payload

    def _make_client(self, settings: Settings) -> tuple[httpx.Client, bool]:
        """创建或复用 HTTP 客户端。

        Args:
            settings: 运行配置。

        Returns:
            ``(客户端, 是否需要由调用方关闭)``。
        """
        if self._injected_client is not None:
            return self._injected_client, False
        client = httpx.Client(
            headers={"Authorization": f"Bearer {settings.api_key}"},
            timeout=httpx.Timeout(120.0, connect=30.0),
            follow_redirects=True,
        )
        return client, True

    def _request(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        *,
        action: str,
        auth: bool = True,
        **kwargs: Any,
    ) -> httpx.Response:
        """发送 HTTP 请求，失败时按指数退避重试。

        ``auth=False`` 时走预签名地址，不携带 Authorization 头。
        重试策略见方案 §5.1.2：最多 ``settings.retry_max_attempts`` 次，
        等待 ``base × factor^(n-1)``（带抖动、受 ``max_delay`` 约束）。

        Args:
            client: HTTP 客户端。
            method: HTTP 方法。
            url: 绝对地址。
            action: 用于报错与重试记录的动作描述。
            auth: 是否携带鉴权头。
            **kwargs: 传给 httpx 的请求参数。

        Returns:
            HTTP 响应。

        Raises:
            EngineTimeoutError: 请求超时且重试耗尽。
            EngineNetworkError: 网络异常且重试耗尽（或不可重试状态码耗尽）。
            EngineQuotaError: 429 重试耗尽。
        """
        settings = self._retry_settings
        max_attempts = settings.retry_max_attempts if settings is not None else 0
        if settings is None or max_attempts <= 0:
            return self._send(client, method, url, action=action, auth=auth, **kwargs)

        attempt = 0
        while True:
            try:
                response = self._send(
                    client, method, url, action=action, auth=auth, **kwargs
                )
            except (EngineTimeoutError, EngineNetworkError) as exc:
                if attempt >= max_attempts:
                    self._retry_exhausted = True
                    raise self._exhausted_error(exc, action, attempt) from exc
                attempt += 1
                self._note_retry(action, attempt, "-", settings.retry_delay(attempt), str(exc))
                continue

            self._retry_exhausted = False
            if not self._should_retry(response, action, settings):
                return response
            if attempt >= max_attempts:
                self._retry_exhausted = True
                raise self._status_exhausted_error(action, response, attempt)
            attempt += 1
            delay = self._retry_after_delay(response, settings) or settings.retry_delay(attempt)
            self._note_retry(
                action, attempt, str(response.status_code), delay, f"HTTP {response.status_code}"
            )

    def _send(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        *,
        action: str,
        auth: bool = True,
        **kwargs: Any,
    ) -> httpx.Response:
        """发送单次 HTTP 请求并翻译传输层异常（不重试）。

        Args:
            client: HTTP 客户端。
            method: HTTP 方法。
            url: 绝对地址。
            action: 用于报错的动作描述。
            auth: 是否携带鉴权头。
            **kwargs: 传给 httpx 的请求参数。

        Returns:
            HTTP 响应。

        Raises:
            EngineTimeoutError: 请求超时。
            EngineNetworkError: 其他传输错误。
        """
        try:
            if auth:
                return client.request(method, url, **kwargs)
            request = client.build_request(method, url, **kwargs)
            request.headers.pop("authorization", None)
            return client.send(request)
        except httpx.TimeoutException as exc:
            raise EngineTimeoutError(f"{action}超时：{exc}", fallback_cmd=_FALLBACK) from exc
        except httpx.HTTPError as exc:
            raise EngineNetworkError(f"{action}失败：{exc}", fallback_cmd=_FALLBACK) from exc

    def _should_retry(
        self, response: httpx.Response, action: str, settings: Settings
    ) -> bool:
        """判断响应状态是否值得重试。

        Args:
            response: HTTP 响应。
            action: 请求动作描述。
            settings: 运行配置。

        Returns:
            是否重试：命中 ``retry_status_codes``，或轮询阶段返回 403。
        """
        status = response.status_code
        if status in settings.retry_status_codes:
            return True
        return status == 403 and action in self._POLL_403_ACTIONS

    @staticmethod
    def _retry_after_delay(response: httpx.Response, settings: Settings) -> float:
        """解析 429 的 ``Retry-After`` 秒数（受上限约束）。

        Args:
            response: HTTP 响应。
            settings: 运行配置。

        Returns:
            服务端建议的等待秒数；非 429 或不可解析时返回 0。
        """
        if response.status_code != 429:
            return 0.0
        raw = (response.headers.get("retry-after") or "").strip()
        if not raw.isdigit():
            return 0.0
        return min(float(raw), settings.retry_max_delay)

    def _note_retry(
        self, action: str, attempt: int, status: str, delay: float, error: str
    ) -> None:
        """记录一次重试并等待。

        Args:
            action: 请求动作描述。
            attempt: 第几次重试（从 1 起）。
            status: HTTP 状态码字符串；传输层异常时为 ``-``。
            delay: 本次等待秒数。
            error: 失败原因摘要。
        """
        limit = self._retry_settings.retry_max_attempts if self._retry_settings else 0
        self._retries.append(
            {
                "stage": action,
                "attempt": attempt,
                "status": status,
                "delay_s": round(delay, 3),
                "error": error,
            }
        )
        logging.getLogger(__name__).warning(
            "云端请求失败（阶段=%s，%s），%.1f s 后第 %d/%d 次重试",
            action,
            error,
            delay,
            attempt,
            limit,
        )
        support.wait(delay)

    def _exhausted_error(
        self, exc: EngineError, action: str, attempt: int
    ) -> EngineError:
        """把传输层异常包装为"重试耗尽"错误。

        Args:
            exc: 原始异常。
            action: 请求动作描述。
            attempt: 已执行的重试次数。

        Returns:
            保留原异常类型并携带重试记录的异常。
        """
        return type(exc)(
            f"{action}失败：已重试 {attempt} 次仍不可用（{exc}）",
            fallback_cmd=_FALLBACK,
            retry_exhausted=True,
            retries=self.retries,
        )

    def _status_exhausted_error(
        self, action: str, response: httpx.Response, attempt: int
    ) -> EngineError:
        """构造状态码重试耗尽的异常（429 归为配额，其余归为网络）。

        Args:
            action: 请求动作描述。
            response: 最后一次响应。
            attempt: 已执行的重试次数。

        Returns:
            携带重试记录的引擎异常。
        """
        message = (
            f"{action}失败：HTTP {response.status_code}，"
            f"已重试 {attempt} 次仍失败"
        )
        error_cls = EngineQuotaError if response.status_code == 429 else EngineNetworkError
        return error_cls(
            message,
            fallback_cmd=_FALLBACK,
            retry_exhausted=True,
            retries=self.retries,
        )


def extract_limits(usage: dict[str, Any]) -> dict[str, int | None]:
    """保留模块级入口，兼容外部按 ``mineru_api.extract_limits`` 调用。

    Args:
        usage: 配额响应。

    Returns:
        限额字典。
    """
    return support.extract_limits(usage)
