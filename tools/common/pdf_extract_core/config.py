"""运行配置加载。

配置来源优先级：CLI 参数 > 环境变量 > 仓库根 ``.env`` > 默认值。
沿用仓库既有做法（``anysearch.py`` / ``em_gate.py``），使用
``python-dotenv`` + ``dataclass``，不引入额外配置框架。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path

# 仓库根目录：本文件位于 tools/common/pdf_extract_core/config.py
REPO_ROOT: Path = Path(__file__).resolve().parents[3]
DEFAULT_OUTPUT_DIR: Path = REPO_ROOT / "reports" / "pdf"

# 解析档位到官方 model_version 的映射（与参考实现一致）
TIER_MODEL_VERSION: dict[str, str] = {
    "flash": "pipeline",
    "basic": "pipeline",
    "standard": "vlm",
    "advanced": "vlm",
}
TIER_NAMES: tuple[str, ...] = tuple(TIER_MODEL_VERSION)


def _load_dotenv() -> None:
    """加载仓库根 ``.env``（不覆盖已存在的环境变量）。"""
    try:
        from dotenv import load_dotenv
    except ImportError:  # 依赖缺失时静默跳过，保证工具仍可运行
        return
    env_file = REPO_ROOT / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)


def _env_str(name: str, default: str) -> str:
    """读取字符串型环境变量，空串视为未设置。"""
    value = os.getenv(name)
    return value.strip() if value and value.strip() else default


def _env_bool(name: str, default: bool) -> bool:
    """读取布尔型环境变量，支持 1/true/yes/on。"""
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    """读取整数型环境变量，非法值回退默认值。"""
    try:
        return int(_env_str(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    """读取浮点型环境变量，非法值回退默认值。"""
    try:
        return float(_env_str(name, str(default)))
    except ValueError:
        return default


@dataclass(slots=True)
class Settings:
    """提取工具的运行配置。

    Attributes:
        engine: 引擎选择，``auto`` / ``mineru`` / ``local``。
        output_dir: 产物根目录，默认 ``reports/pdf``。
        api_key: MinerU API Key，空串表示未配置。
        base_url: MinerU v4 接口根地址。
        model_version: 云端模型档位，默认 ``vlm``。
        language: 文档语言，``ch`` / ``en`` / 其它。
        enable_table: 是否启用表格识别。
        enable_formula: 是否启用公式识别。
        poll_interval: 云端任务轮询间隔（秒）。
        poll_timeout: 云端任务轮询超时（秒）。
        max_pages_per_chunk: 单任务最大页数，超出需分段。
        upload_ack: 是否已确认允许上传 PDF 到第三方。
        log_level: 日志级别。
        tier: 解析档位，空串表示按 ``model_version`` 直连。
        allow_reparse: 是否允许页级重解析（仅云端）。
        max_reparse_pages: 单次任务页级重解析页数上限。
        allow_chunking: 超单文件页数上限时是否允许分段。
        empty_ratio_threshold: 表格空值率告警阈值。
        col_consistency_threshold: 表格列一致性合格阈值。
    """

    engine: str = "auto"
    output_dir: Path = DEFAULT_OUTPUT_DIR
    api_key: str = ""
    base_url: str = "https://mineru.net/api/v4"
    model_version: str = "vlm"
    language: str = "ch"
    enable_table: bool = True
    enable_formula: bool = True
    poll_interval: float = 2.0
    poll_timeout: int = 300
    max_pages_per_chunk: int = 200
    upload_ack: bool = False
    log_level: str = "INFO"
    tier: str = ""
    allow_reparse: bool = True
    max_reparse_pages: int = 5
    allow_chunking: bool = True
    empty_ratio_threshold: float = 0.30
    col_consistency_threshold: float = 0.80

    @property
    def api_key_configured(self) -> bool:
        """是否已配置 API Key（仅判断非空，不暴露内容）。"""
        return bool(self.api_key)

    @property
    def resolved_model_version(self) -> str:
        """按档位解析实际下发给云端的 ``model_version``。

        档位为空时直接使用 ``model_version`` 配置，保持旧行为。

        Returns:
            ``pipeline`` / ``vlm`` / ``auto`` 之一。
        """
        return TIER_MODEL_VERSION.get(self.tier, self.model_version)

    def with_overrides(self, **kwargs: object) -> "Settings":
        """返回覆盖后的新配置，``None`` 值表示不覆盖。

        Args:
            **kwargs: 需要覆盖的字段。

        Returns:
            新的 ``Settings`` 实例。
        """
        clean = {key: value for key, value in kwargs.items() if value is not None}
        return replace(self, **clean)


def load_settings() -> Settings:
    """从环境变量与 ``.env`` 构造配置。

    Returns:
        已加载的 ``Settings`` 实例。
    """
    _load_dotenv()
    output_dir = Path(_env_str("PDF_EXTRACT_OUTPUT_DIR", str(DEFAULT_OUTPUT_DIR)))
    if not output_dir.is_absolute():
        output_dir = (REPO_ROOT / output_dir).resolve()

    return Settings(
        engine=_env_str("PDF_EXTRACT_ENGINE", "auto").lower(),
        output_dir=output_dir,
        api_key=_env_str("MINERU_API_KEY", ""),
        base_url=_env_str("MINERU_API_URL", "https://mineru.net/api/v4"),
        model_version=_env_str("PDF_EXTRACT_MODEL_VERSION", "vlm"),
        language=_env_str("PDF_EXTRACT_LANGUAGE", "ch"),
        enable_table=_env_bool("PDF_EXTRACT_ENABLE_TABLE", True),
        enable_formula=_env_bool("PDF_EXTRACT_ENABLE_FORMULA", True),
        poll_interval=_env_float("PDF_EXTRACT_POLL_INTERVAL_S", 1.0),
        poll_timeout=_env_int("PDF_EXTRACT_TASK_TIMEOUT_S", 3600),
        max_pages_per_chunk=_env_int("PDF_EXTRACT_MAX_PAGES_PER_CHUNK", 200),
        upload_ack=_env_bool("PDF_EXTRACT_UPLOAD_ACK", False),
        log_level=_env_str("PDF_EXTRACT_LOG_LEVEL", "INFO").upper(),
        tier=_env_str("PDF_EXTRACT_TIER", "").strip().lower(),
        allow_reparse=_env_bool("PDF_EXTRACT_ALLOW_REPARSE", True),
        max_reparse_pages=_env_int("PDF_EXTRACT_MAX_REPARSE_PAGES", 5),
        allow_chunking=_env_bool("PDF_EXTRACT_ALLOW_CHUNKING", True),
        empty_ratio_threshold=_env_float("PDF_EXTRACT_EMPTY_RATIO_THRESHOLD", 0.30),
        col_consistency_threshold=_env_float("PDF_EXTRACT_COL_CONSISTENCY_THRESHOLD", 0.80),
    )
