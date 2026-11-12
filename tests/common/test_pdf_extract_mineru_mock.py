"""MinerU 云端引擎与归一化层的 mock 单测。

全部通过 ``httpx.MockTransport`` 拦截 HTTP，不发真实网络请求；
分段测试通过替换 ``page_count`` 构造 352 页场景。
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest

from tools.common.pdf_extract_core import Settings, decide, run
from tools.common.pdf_extract_core.engines.base import (
    EngineAuthError,
    EngineError,
    EngineNetworkError,
    EngineQuotaError,
    EngineSchemaError,
    EngineTimeoutError,
    EngineUnavailable,
)
from tools.common.pdf_extract_core.engines.mineru_api import MineruEngine
from tools.common.pdf_extract_core.normalizer import normalize

SAMPLE_PDF = Path(__file__).parent / "601899_2026半年报.pdf"

# 含 rowspan/colspan 的最小表格，用于校验结构展开
TABLE_HTML = (
    '<table><tr><td rowspan="2">A</td><td>B</td></tr>'
    '<tr><td colspan="2">C</td></tr></table>'
)


def _settings(**overrides: Any) -> Settings:
    """构造测试配置，默认开启云端所需条件。

    Args:
        **overrides: 需要覆盖的字段。

    Returns:
        ``Settings`` 实例。
    """
    defaults: dict[str, Any] = {
        "engine": "mineru",
        "api_key": "test-key",
        "upload_ack": True,
        "base_url": "https://mineru.test/api/v4",
        "poll_interval": 0.0,
        "poll_timeout": 5,
        "max_pages_per_chunk": 200,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _zip_bytes(files: dict[str, Any]) -> bytes:
    """在内存中构造结果 ZIP。

    Args:
        files: 文件名到 JSON 数据的映射。

    Returns:
        ZIP 字节。
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in files.items():
            archive.writestr(name, json.dumps(payload, ensure_ascii=False))
    return buffer.getvalue()


def _layout(pages: list[int], *, with_table: bool = False) -> dict[str, Any]:
    """构造最小 ``layout.json`` 载荷。

    Args:
        pages: 页内 0 基页码列表。
        with_table: 是否附加表格块。

    Returns:
        layout 字典。
    """
    page_items: list[dict[str, Any]] = []
    for index in pages:
        blocks: list[dict[str, Any]] = [
            {
                "type": "title",
                "level": 1,
                "bbox": [0, 0, 100, 10],
                "lines": [{"spans": [{"content": f"第 {index + 1} 页标题"}]}],
            },
            {
                "type": "text",
                "bbox": [0, 12, 100, 30],
                "lines": [{"spans": [{"content": "这是一段正文内容。"}]}],
            },
            {"type": "image", "bbox": [0, 30, 100, 60]},
        ]
        if with_table and index == 0:
            blocks.append(
                {
                    "type": "table",
                    "bbox": [0, 60, 100, 90],
                    "blocks": [{"lines": [{"spans": [{"html": TABLE_HTML}]}]}],
                }
            )
        page_items.append({"page_idx": index, "para_blocks": blocks})
    return {"pdf_info": page_items}


class FakeMineruServer:
    """模拟 MinerU v4 接口的最小服务器。

    Args:
        usage_status: ``/usage`` 状态码。
        usage_payload: ``/usage`` 响应体。
        poll_states: 轮询状态序列，最后一个状态重复生效。
        layout_builder: 按任务序号构造 ZIP 内 layout。
        zip_builder: 按任务序号直接构造 ZIP 字节（优先于 ``layout_builder``）。
        create_status: 创建任务接口状态码（≥400 时直接返回错误）。
        zip_status: 结果 ZIP 下载状态码（≥400 时返回错误）。
        poll_failures: 轮询前 N 次抛传输异常，用于模拟连续网络失败。
    """

    def __init__(
        self,
        *,
        usage_status: int = 200,
        usage_payload: dict[str, Any] | None = None,
        poll_states: list[str] | None = None,
        layout_builder: Callable[[int], dict[str, Any]] | None = None,
        zip_builder: Callable[[int], bytes] | None = None,
        create_status: int = 200,
        zip_status: int = 200,
        poll_failures: int = 0,
    ) -> None:
        """初始化假服务器。"""
        self.usage_status = usage_status
        self.usage_payload = usage_payload or {
            "code": 0,
            "data": {"limits": {"max_pages_per_file": 200, "max_file_size_bytes": 10485760}},
        }
        self.poll_states = poll_states or ["done"]
        self.layout_builder = layout_builder or (lambda index: _layout([0, 1]))
        self.zip_builder = zip_builder
        self.create_status = create_status
        self.zip_status = zip_status
        self.poll_failures = poll_failures
        self.calls: list[httpx.Request] = []
        self.create_bodies: list[dict[str, Any]] = []
        self._batch_seq = 0
        self._batch_index: dict[str, int] = {}
        self._poll_counts: dict[str, int] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """处理一次请求。

        Args:
            request: httpx 请求。

        Returns:
            httpx 响应。
        """
        self.calls.append(request)
        path = request.url.path

        if request.method == "GET" and path.endswith("/usage"):
            return httpx.Response(self.usage_status, json=self.usage_payload)

        if request.method == "POST" and path.endswith("/file-urls/batch"):
            if self.create_status >= 400:
                return httpx.Response(self.create_status, json={"msg": "create failed"})
            self.create_bodies.append(json.loads(request.content))
            self._batch_seq += 1
            batch_id = f"batch-{self._batch_seq}"
            self._batch_index[batch_id] = self._batch_seq - 1
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "batch_id": batch_id,
                        "file_urls": [f"https://upload.test/{batch_id}"],
                    },
                },
            )

        if request.method == "PUT" and request.url.host == "upload.test":
            return httpx.Response(200)

        if request.method == "GET" and "/extract-results/batch/" in path:
            batch_id = path.rsplit("/", 1)[-1]
            count = self._poll_counts.get(batch_id, 0)
            self._poll_counts[batch_id] = count + 1
            if count < self.poll_failures:
                raise httpx.ConnectError("poll transport failed", request=request)
            state = self.poll_states[min(count, len(self.poll_states) - 1)]
            zip_url = (
                f"https://files.test/{batch_id}.zip"
                if state in {"done", "completed", "success", "finished"}
                else ""
            )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "batch_id": batch_id,
                        "extract_result": [{"state": state, "full_zip_url": zip_url}],
                    },
                },
            )

        if request.method == "GET" and request.url.host == "files.test":
            if self.zip_status >= 400:
                return httpx.Response(self.zip_status, json={"msg": "zip failed"})
            batch_id = path.strip("/").removesuffix(".zip")
            if self.zip_builder is not None:
                return httpx.Response(200, content=self.zip_builder(self._batch_index[batch_id]))
            payload = self.layout_builder(self._batch_index[batch_id])
            return httpx.Response(200, content=_zip_bytes({"layout.json": payload}))

        return httpx.Response(404, json={"msg": "not found"})


def _client(server: FakeMineruServer) -> httpx.Client:
    """构造带 MockTransport 的客户端。

    Args:
        server: 假服务器。

    Returns:
        httpx 客户端。
    """
    return httpx.Client(
        transport=httpx.MockTransport(server),
        headers={"Authorization": "Bearer test-key"},
    )


# ---------------------------------------------------------------- 路由与前置条件
def test_auto_without_key_routes_local_and_degrades() -> None:
    """auto 且无 Key 时应路由本地并标记降级。"""
    settings = Settings(engine="auto", api_key="", upload_ack=False)

    decision = decide(settings)
    assert decision.engine == "local"
    assert decision.degraded is True

    result = run(SAMPLE_PDF, settings)
    assert result.engine == "local"
    assert result.degraded is True
    assert result.doc.page_count > 0


def test_explicit_mineru_without_key_raises_with_fallback() -> None:
    """显式 mineru 但无 Key 时应抛出带降级命令的异常。"""
    settings = Settings(engine="mineru", api_key="", upload_ack=True)

    with pytest.raises(EngineUnavailable) as caught:
        decide(settings)
    assert caught.value.fallback_cmd == "--engine local"


def test_upload_ack_false_blocks_cloud_before_network() -> None:
    """未确认外发时引擎应在任何网络调用前拦截。"""
    server = FakeMineruServer()
    settings = _settings(upload_ack=False)

    with _client(server) as client:
        engine = MineruEngine(client=client)
        with pytest.raises(EngineUnavailable) as caught:
            engine.extract(SAMPLE_PDF, settings)

    assert caught.value.fallback_cmd == "--engine local"
    assert server.calls == []


def test_usage_without_key_is_graceful() -> None:
    """无 Key 时配额查询应返回不可用而不抛异常。"""
    info = MineruEngine().usage(Settings(api_key=""))

    assert info["engine"] == "mineru"
    assert info["available"] is False
    assert "MINERU_API_KEY" in info["reason"]


# ---------------------------------------------------------------- 正常流程
def test_full_flow_uploads_polls_and_normalizes() -> None:
    """完整流程应得到非空文档、保留表格 HTML 且上传不带鉴权头。"""
    server = FakeMineruServer(
        poll_states=["running", "done"],
        layout_builder=lambda index: _layout([0, 1], with_table=True),
    )
    settings = _settings()

    with _client(server) as client:
        result = MineruEngine(client=client).extract(SAMPLE_PDF, settings)

    assert result.engine == "mineru"
    assert result.degraded is False
    assert result.doc.blocks
    assert result.doc.page_count > 0

    tables = [block for block in result.doc.blocks if block.is_table]
    assert tables, "应保留表格块"
    assert "rowspan" in tables[0].table_html
    assert {len(row) for row in tables[0].rows} == {3}

    body = server.create_bodies[0]
    assert "is_ocr" not in body
    assert body["model_version"] == "vlm"
    assert body["language"] == "ch"

    for request in server.calls:
        authorization = request.headers.get("authorization")
        if request.url.host in {"upload.test", "files.test"}:
            assert authorization is None, "预签名地址不能携带 Authorization"
        else:
            assert authorization == "Bearer test-key"


def test_poll_timeout_raises_timeout_error() -> None:
    """轮询超时应映射为 EngineTimeoutError。"""
    server = FakeMineruServer(poll_states=["running"])
    settings = _settings(poll_timeout=0, poll_interval=0.0)

    with _client(server) as client:
        engine = MineruEngine(client=client)
        with pytest.raises(EngineTimeoutError) as caught:
            engine.extract(SAMPLE_PDF, settings)

    assert caught.value.fallback_cmd == "--engine local"


def test_401_raises_auth_error() -> None:
    """鉴权失败应映射为 EngineAuthError。"""
    server = FakeMineruServer(usage_status=401, usage_payload={"msg": "bad token"})
    settings = _settings()

    with _client(server) as client:
        engine = MineruEngine(client=client)
        with pytest.raises(EngineAuthError) as caught:
            engine.extract(SAMPLE_PDF, settings)

    assert caught.value.fallback_cmd == "--engine local"


# ---------------------------------------------------------------- 分段
def test_large_pdf_splits_into_two_chunks_and_merges_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """352 页文档应按 200 页上限切成两段，合并后页码连续。"""
    from tools.common.pdf_extract_core.engines import mineru_support

    monkeypatch.setattr(mineru_support, "page_count", lambda path: 352)
    server = FakeMineruServer(
        usage_payload={"code": 0, "data": {"limits": {"max_pages_per_file": 200}}},
        layout_builder=lambda index: _layout([0, 1]),
    )
    settings = _settings(max_pages_per_chunk=200)

    with _client(server) as client:
        result = MineruEngine(client=client).extract(SAMPLE_PDF, settings)

    ranges = [body["files"][0].get("page_ranges") for body in server.create_bodies]
    assert ranges == ["1-200", "201-352"]
    assert result.task_id == "batch-1,batch-2"
    assert sorted({block.page for block in result.doc.blocks}) == [0, 1, 200, 201]
    assert [info.page for info in result.doc.pages] == [0, 1, 200, 201]


# ---------------------------------------------------------------- 归一化
def test_normalizer_keeps_table_html_drops_images() -> None:
    """content_list 表格应保留原始 HTML，图片块丢弃并计数。"""
    payload = {
        "content_list": [
            {"type": "text", "page_idx": 0, "text": "正文段落"},
            {"type": "table", "page_idx": 0, "table_body": TABLE_HTML},
            {"type": "image", "page_idx": 0, "img_path": "images/x.jpg"},
        ]
    }

    blocks, pages = normalize(payload)

    assert [block.type for block in blocks] == ["text", "table"]
    table = blocks[1]
    assert table.table_html == TABLE_HTML
    assert "rowspan" in table.table_html
    assert table.rows[0] == ["A", "B", ""]
    assert table.rows[1] == ["A", "C", "C"]
    assert {len(row) for row in table.rows} == {3}
    assert pages[0].image_count == 1


def test_normalizer_supports_layout_and_v2_shapes() -> None:
    """layout 与 content_list_v2 两种载荷都应能归一化。"""
    layout = {
        "pdf_info": [
            {
                "page_idx": 0,
                "para_blocks": [
                    {"type": "title", "level": 2, "lines": [{"spans": [{"content": "标题"}]}]},
                    {"type": "image", "bbox": [0, 0, 10, 10]},
                ],
            }
        ]
    }
    blocks, pages = normalize(layout, page_offset=3)
    assert blocks[0].type == "title"
    assert blocks[0].level == 2
    assert blocks[0].page == 3
    assert pages[0].image_count == 1

    v2 = {
        "content_list_v2": [
            [
                {
                    "type": "paragraph",
                    "content": {
                        "paragraph_content": [
                            {"type": "text", "content": "第一段"},
                            {"type": "inline_formula", "content": "x^2"},
                        ]
                    },
                }
            ]
        ]
    }
    v2_blocks, _ = normalize(v2)
    assert v2_blocks[0].text == "第一段$x^2$"


# ---------------------------------------------------------------- v8：分段与重解析
def test_task_id_recorded() -> None:
    """云端结果应记录 batch_id 作为 task_id。"""
    server = FakeMineruServer()
    settings = _settings()

    with _client(server) as client:
        result = MineruEngine(client=client).extract(SAMPLE_PDF, settings)

    assert result.task_id == "batch-1"


def test_chunking_disabled_over_limit_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """关闭分段且超过单段上限时应报错，且不发生任何上传。"""
    from tools.common.pdf_extract_core.engines import mineru_support
    from tools.common.pdf_extract_core.engines.base import EngineQuotaError

    monkeypatch.setattr(mineru_support, "page_count", lambda path: 352)
    server = FakeMineruServer()
    settings = _settings(allow_chunking=False)

    with _client(server) as client:
        engine = MineruEngine(client=client)
        with pytest.raises(EngineQuotaError) as caught:
            engine.extract(SAMPLE_PDF, settings)

    assert "--allow-chunking" in str(caught.value)
    assert server.create_bodies == []


def test_section_boundary_chunking(monkeypatch: pytest.MonkeyPatch) -> None:
    """允许分段时应优先在章节边界断开，而非等页数硬切。"""
    from tools.common.pdf_extract_core import preflight
    from tools.common.pdf_extract_core.engines import mineru_support

    monkeypatch.setattr(mineru_support, "page_count", lambda path: 352)
    monkeypatch.setattr(
        preflight, "profile_pdf", lambda path: {"section_boundaries": [{"page": 160}]}
    )
    server = FakeMineruServer()
    settings = _settings(max_pages_per_chunk=200, allow_chunking=True)

    with _client(server) as client:
        MineruEngine(client=client).extract(SAMPLE_PDF, settings)

    ranges = [body["files"][0].get("page_ranges") for body in server.create_bodies]
    assert ranges == ["1-160", "161-352"]


def test_reparse_disabled_keeps_single_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """关闭页级重解析时只应有一次解析请求。"""
    from tools.common.pdf_extract_core import quality
    from tools.common.pdf_extract_core.models import PageQuality

    monkeypatch.setattr(
        quality,
        "page_metrics",
        lambda doc, settings: [PageQuality(page=0, route="reparse", note="表格异常")],
    )
    server = FakeMineruServer()
    settings = _settings(allow_reparse=False)

    with _client(server) as client:
        result = MineruEngine(client=client).extract(SAMPLE_PDF, settings)

    assert result.reparse_pages == []
    assert len(server.create_bodies) == 1


def test_reparse_invalid_page_in_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    """路由为 reparse 的页应单页重解析并回填 blocks。"""
    from tools.common.pdf_extract_core import quality
    from tools.common.pdf_extract_core.models import PageQuality

    monkeypatch.setattr(
        quality,
        "page_metrics",
        lambda doc, settings: [
            PageQuality(page=0, route="reparse", note="列一致性不足"),
            PageQuality(page=1, route="reparse", note="空值率过高"),
        ],
    )
    server = FakeMineruServer(
        layout_builder=lambda index: _layout([0], with_table=index == 0)
    )
    settings = _settings(allow_reparse=True, max_reparse_pages=1)

    with _client(server) as client:
        result = MineruEngine(client=client).extract(SAMPLE_PDF, settings)

    ranges = [body["files"][0].get("page_ranges") for body in server.create_bodies]
    assert ranges[1] == "1-1"
    assert [record["page"] for record in result.reparse_pages] == [0]
    assert result.reparse_pages[0]["reason"] == "列一致性不足"
    assert any("超过上限" in warning for warning in result.doc.warnings)


def test_local_engine_ignores_chunk_and_reparse_settings() -> None:
    """本地降级路径不得读取分段/重解析配置（方案 §5.1.1）。"""
    settings = Settings(
        engine="local",
        api_key="",
        upload_ack=False,
        allow_chunking=False,
        allow_reparse=True,
        max_reparse_pages=1,
    )

    result = run(SAMPLE_PDF, settings)

    assert result.engine == "local"
    assert result.reparse_pages == []
    assert result.task_id == ""
    assert result.doc.page_count > 0


def test_auto_cloud_failure_falls_back_to_local(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """auto 模式下云端运行期失败应自动降级本地并标记 degraded（方案 §4.2）。"""
    from tools.common.pdf_extract_core import pipeline

    class _FailingCloud:
        """模拟云端运行期失败的引擎。"""

        name = "mineru"

        def extract(self, *args: Any, **kwargs: Any) -> Any:
            raise EngineNetworkError("网络中断", fallback_cmd="--engine local")

    real_create = pipeline.create_engine
    monkeypatch.setattr(
        pipeline,
        "create_engine",
        lambda name: _FailingCloud() if name == "mineru" else real_create(name),
    )

    result = run(SAMPLE_PDF, _settings(engine="auto"))

    assert result.engine == "local"
    assert result.degraded is True
    assert "自动降级" in result.degraded_reason
    assert result.doc.warnings[0].startswith("云端解析失败")


def test_forced_mineru_cloud_failure_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """强制 engine=mineru 时云端失败应直接抛错，不降级。"""
    from tools.common.pdf_extract_core import pipeline

    class _FailingCloud:
        """模拟云端运行期失败的引擎。"""

        name = "mineru"

        def extract(self, *args: Any, **kwargs: Any) -> Any:
            raise EngineNetworkError("网络中断", fallback_cmd="--engine local")

    monkeypatch.setattr(pipeline, "create_engine", lambda name: _FailingCloud())

    with pytest.raises(EngineError):
        run(SAMPLE_PDF, _settings(engine="mineru"))


# ---------------------------------------------------------------- 云端异常映射
def test_file_over_server_limit_raises_quota_before_upload() -> None:
    """超过服务端体积上限应在创建任务前抛配额异常。"""
    server = FakeMineruServer(
        usage_payload={"code": 0, "data": {"limits": {"max_file_size_bytes": 1}}}
    )

    with _client(server) as client:
        with pytest.raises(EngineQuotaError) as caught:
            MineruEngine(client=client).extract(SAMPLE_PDF, _settings())

    assert "超过服务端上限" in str(caught.value)
    assert server.create_bodies == []


def test_create_task_500_maps_to_network_error() -> None:
    """创建任务 5xx 应映射为 EngineNetworkError。"""
    server = FakeMineruServer(create_status=500)

    with _client(server) as client:
        with pytest.raises(EngineNetworkError) as caught:
            MineruEngine(client=client).extract(SAMPLE_PDF, _settings())

    assert "HTTP 500" in str(caught.value)


def test_consecutive_poll_failures_raise_network_error() -> None:
    """轮询连续 5 次传输失败应抛 EngineNetworkError（方案 §5.1）。

    关闭每请求重试（``retry_max_attempts=0``）以隔离外层"连续失败"保护；
    每请求指数退避重试由 ``tests/common/test_pdf_extract.py`` 的 P8 用例单独覆盖。
    """
    server = FakeMineruServer(poll_states=["running"], poll_failures=5)

    with _client(server) as client:
        with pytest.raises(EngineNetworkError) as caught:
            MineruEngine(client=client).extract(
                SAMPLE_PDF, _settings(poll_timeout=10, retry_max_attempts=0)
            )

    assert "连续失败 5 次" in str(caught.value)


def test_failed_task_state_raises_engine_error() -> None:
    """任务终态 failed 应抛 EngineError 并带服务端原因。"""
    server = FakeMineruServer(poll_states=["failed"])

    with _client(server) as client:
        with pytest.raises(EngineError) as caught:
            MineruEngine(client=client).extract(SAMPLE_PDF, _settings())

    assert "失败" in str(caught.value)


def test_usage_probe_failure_falls_back_to_defaults() -> None:
    """配额探测 5xx 不应阻断主流程，应告警并记录空限额。"""
    server = FakeMineruServer(usage_status=500)

    with _client(server) as client:
        result = MineruEngine(client=client).extract(SAMPLE_PDF, _settings())

    assert result.doc.blocks
    assert any("配额探测失败" in warning for warning in result.doc.warnings)
    assert result.settings_snapshot["limits"] == {
        "max_pages_per_file": None,
        "max_file_size_bytes": None,
    }


# ---------------------------------------------------------------- 结果包回退与快照
def test_zip_fallback_to_content_list_v2() -> None:
    """ZIP 只有 content_list_v2.json 时也应成功归一化。"""
    payload = {
        "content_list_v2": [
            [
                {
                    "type": "paragraph",
                    "content": {
                        "paragraph_content": [{"type": "text", "content": "v2 正文"}]
                    },
                }
            ]
        ]
    }
    server = FakeMineruServer(
        zip_builder=lambda index: _zip_bytes({"content_list_v2.json": payload})
    )

    with _client(server) as client:
        result = MineruEngine(client=client).extract(SAMPLE_PDF, _settings())

    assert result.doc.blocks[0].text == "v2 正文"


def test_zip_without_known_payload_raises_schema_error() -> None:
    """ZIP 内无可识别 JSON 时应抛 EngineSchemaError。"""
    server = FakeMineruServer(zip_builder=lambda index: _zip_bytes({"other.json": {}}))

    with _client(server) as client:
        with pytest.raises(EngineSchemaError) as caught:
            MineruEngine(client=client).extract(SAMPLE_PDF, _settings())

    assert "缺少" in str(caught.value)


def test_bad_zip_raises_schema_error() -> None:
    """结果包不是合法 ZIP 时应抛 EngineSchemaError。"""
    server = FakeMineruServer(zip_builder=lambda index: b"not-a-zip")

    with _client(server) as client:
        with pytest.raises(EngineSchemaError) as caught:
            MineruEngine(client=client).extract(SAMPLE_PDF, _settings())

    assert "ZIP" in str(caught.value)


def test_cloud_snapshot_feeds_quality_report() -> None:
    """云端快照（API 基址/限额/模型/分段）应写入质量报告。"""
    from tools.common.pdf_extract_core import build_quality_report

    server = FakeMineruServer()
    settings = _settings()

    with _client(server) as client:
        result = MineruEngine(client=client).extract(SAMPLE_PDF, settings)

    report = build_quality_report(result, settings)

    assert "https://mineru.test/api/v4" in report
    assert "单文件 ≤200 页" in report
    assert "vlm" in report
    assert "单段（未超限）" in report
