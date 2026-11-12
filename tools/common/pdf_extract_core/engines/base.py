"""引擎协议与异常族。

所有引擎实现统一的 ``extract`` 签名，向上只暴露 ``ExtractionResult``，
便于管线在不感知具体实现的前提下切换本地与云端。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from ..config import Settings
from ..models import ExtractionResult


class EngineError(RuntimeError):
    """引擎相关错误的基类。

    Attributes:
        fallback_cmd: 可供用户直接执行的降级命令片段。
        retry_exhausted: 是否因重试次数耗尽而失败（仅云端重试路径置真）。
        retries: 失败前累计的重试记录，供上层降级时透传。
    """

    def __init__(
        self,
        message: str,
        *,
        fallback_cmd: str | None = None,
        retry_exhausted: bool = False,
        retries: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.fallback_cmd = fallback_cmd
        self.retry_exhausted = retry_exhausted
        self.retries = retries or []


class EngineUnavailable(EngineError):
    """引擎不可用（缺少 Key、未确认外发、尚未实现等）。"""


class EngineAuthError(EngineError):
    """鉴权失败。"""


class EngineQuotaError(EngineError):
    """配额不足或任务数超限。"""


class EngineNetworkError(EngineError):
    """网络异常。"""


class EngineTimeoutError(EngineError):
    """任务轮询超时。"""


class EngineSchemaError(EngineError):
    """云端结果结构异常（ZIP 缺文件、JSON 非法等）。"""


class EngineProtocol(Protocol):
    """引擎协议。"""

    name: str

    def extract(
        self,
        pdf_path: Path,
        settings: Settings,
        pages: list[int] | None = None,
        profile: dict[str, Any] | None = None,
    ) -> ExtractionResult:
        """解析 PDF 并返回结构化结果。

        Args:
            pdf_path: PDF 路径。
            settings: 运行配置。
            pages: 0 索引页码列表，``None`` 表示全部页面。
            profile: 阶段一预检档案（仅云端引擎消费，本地引擎忽略）。

        Returns:
            结构化提取结果。
        """
        ...
