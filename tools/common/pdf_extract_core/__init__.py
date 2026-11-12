"""PDF 结构化提取核心包。

对外只暴露少量高层入口，具体实现按职责拆分在子模块中：
``config`` 配置、``engines`` 引擎、``quality`` 质量、``exporters`` 导出、
``pipeline`` 编排。
"""

from __future__ import annotations

from .cache import (
    CacheLocked,
    CacheMiss,
    acquire_lock,
    build_fingerprint,
    build_meta,
    check_hit,
    locate_meta,
    normalize_pages,
    read_meta,
    resolve_business_key,
    resolve_target_dir,
    upsert_index,
    write_meta,
)
from .config import Settings, load_settings
from .engines.base import EngineError, EngineUnavailable
from .engines.local import classify, extract_text_layer
from .exporters import OutputPaths, render_markdown, table_to_html, write_outputs
from .models import (
    Block,
    Classification,
    Document,
    ExtractionResult,
    MarkdownResult,
    PageInfo,
)
from .pipeline import run, subset_document
from .preflight import engine_status, plan_chunks, profile_pdf, usage_info
from .quality import (
    build_quality_report,
    detect_garbled,
    invalid_table_count,
    page_metrics,
    table_metrics,
    table_records,
)
from .router import Decision, decide

__all__ = [
    "Block",
    "CacheLocked",
    "CacheMiss",
    "Classification",
    "Decision",
    "Document",
    "EngineError",
    "EngineUnavailable",
    "ExtractionResult",
    "MarkdownResult",
    "OutputPaths",
    "PageInfo",
    "Settings",
    "acquire_lock",
    "build_fingerprint",
    "build_meta",
    "build_quality_report",
    "check_hit",
    "classify",
    "decide",
    "detect_garbled",
    "engine_status",
    "extract_text_layer",
    "invalid_table_count",
    "load_settings",
    "locate_meta",
    "normalize_pages",
    "page_metrics",
    "plan_chunks",
    "profile_pdf",
    "read_meta",
    "render_markdown",
    "resolve_business_key",
    "resolve_target_dir",
    "run",
    "subset_document",
    "table_metrics",
    "table_records",
    "table_to_html",
    "upsert_index",
    "usage_info",
    "write_meta",
    "write_outputs",
]
