"""引擎工厂。

按名称创建引擎实例；云端引擎依赖 ``httpx``，缺失时给出可执行的降级提示。
"""

from __future__ import annotations

from .base import (
    EngineAuthError,
    EngineError,
    EngineNetworkError,
    EngineProtocol,
    EngineQuotaError,
    EngineTimeoutError,
    EngineUnavailable,
)
from .local import LocalEngine

__all__ = [
    "EngineAuthError",
    "EngineError",
    "EngineNetworkError",
    "EngineProtocol",
    "EngineQuotaError",
    "EngineTimeoutError",
    "EngineUnavailable",
    "LocalEngine",
    "create_engine",
]


def create_engine(name: str) -> EngineProtocol:
    """创建指定引擎。

    Args:
        name: 引擎名，``local`` 或 ``mineru``。

    Returns:
        引擎实例。

    Raises:
        EngineUnavailable: 引擎未知或依赖缺失。
    """
    if name == "local":
        return LocalEngine()
    if name == "mineru":
        try:
            from .mineru_api import MineruEngine  # noqa: PLC0415  按需导入
        except ImportError as exc:
            raise EngineUnavailable(
                "缺少 httpx，请执行 pip install httpx",
                fallback_cmd="--engine local",
            ) from exc
        return MineruEngine()
    raise EngineUnavailable(f"未知引擎: {name}", fallback_cmd="--engine local")
