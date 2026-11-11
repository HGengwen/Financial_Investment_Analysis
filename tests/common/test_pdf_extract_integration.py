"""pdf_extract 工具集成测试：对真实 PDF 验证提取能力。

测试 PDF（位于 tests/common/ 目录下）：
    - 601899_2026半年报.pdf：3 页业绩预增公告（纯文本，含 1 个表格页）
    - 601899_2025年报.pdf：352 页年度报告（纯文本，含部分无文本层页）

策略：
    - 半年报体量小，完整验证分类 / 纯文本 / Markdown / run_all 全流程；
    - 年报体量大，仅验证分类与「限页 Markdown 提取」，避免全文提取耗时。

运行方式：
    python -m pytest tests/common/test_pdf_extract_integration.py -v -s
"""

import sys
from dataclasses import replace
from pathlib import Path

import pytest

# 将项目根目录加入 sys.path（动态计算，兼容跨平台）
_PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from tools.common import pdf_extract as tool  # noqa: E402
from tools.common.pdf_extract_core import pipeline  # noqa: E402
from tools.common.pdf_extract_core.config import load_settings  # noqa: E402

# 测试 PDF 所在目录（tests/common）
_PDF_DIR: Path = Path(__file__).resolve().parent

# 年报中无文本层、需云端解析的页码（0 索引）
_ANNUAL_OCR_PAGES: set[int] = {
    107,
    112,
    113,
    114,
    115,
    116,
    117,
    118,
    119,
    120,
    121,
    122,
    123,
    124,
    125,
    126,
    127,
}


@pytest.fixture(autouse=True)
def force_local_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """集成测试强制本地引擎。

    本地集成用例不依赖云端配额与网络；若宿主机 ``.env`` 配置了
    ``MINERU_API_KEY``，``auto`` 会自动走云端，导致断言与耗时不可控。
    """
    monkeypatch.setenv("MINERU_API_KEY", "")
    monkeypatch.setenv("PDF_EXTRACT_UPLOAD_ACK", "false")
    monkeypatch.setenv("PDF_EXTRACT_ENGINE", "auto")


@pytest.fixture
def half_report_path() -> Path:
    """601899_2026半年报.pdf：3 页的业绩预增公告（纯文本，含 1 个表格页）。"""
    return _PDF_DIR / "601899_2026半年报.pdf"


@pytest.fixture
def annual_report_path() -> Path:
    """601899_2025年报.pdf：352 页的年度报告（纯文本，含部分无文本层页）。"""
    return _PDF_DIR / "601899_2025年报.pdf"


# ===========================================================================
# 半年报（3 页，纯文本，含 1 个表格页）
# ===========================================================================
def test_classify_half_report(half_report_path: Path) -> None:
    """半年报应为纯文本、3 页、无需云端解析。"""
    cls = tool.classify_pdf_doc(half_report_path)
    assert cls.pdf_type == "text_based"
    assert cls.page_count == 3
    assert cls.pages_needing_ocr == []
    assert cls.confidence > 0.5


def test_extract_text_half_report(half_report_path: Path) -> None:
    """半年报纯文本应非空，且含公司名与证券代码。"""
    text = tool.extract_plain_text(half_report_path)
    assert len(text) > 100
    assert "紫金矿业" in text
    assert "601899" in text


def test_extract_markdown_half_report(half_report_path: Path) -> None:
    """半年报 Markdown 应含公司名，并识别到第 2 页（0 索引 1）为表格页。"""
    result = tool.extract_markdown(half_report_path)
    assert result.engine == "local"
    assert result.degraded is True
    assert len(result.markdown) > 100
    assert result.title is not None
    assert "紫金矿业" in result.title
    assert result.pages_with_tables == [1]


def test_degraded_path_skips_cross_page_merge(half_report_path: Path) -> None:
    """本地引擎不执行块排序与跨页合并：merges 为空且有说明告警。"""
    settings = replace(load_settings(), engine="local")
    result = pipeline.run(half_report_path, settings)
    assert result.engine == "local"
    assert result.doc.merges == []
    assert any("跨页" in warning for warning in result.doc.warnings)


def test_run_all_half_report(half_report_path: Path, tmp_path: Path) -> None:
    """run_all 应返回完整汇总，save_md=True 时写盘 md 文件。"""
    summary = tool.run_all(half_report_path, save_md=True, out_dir=tmp_path)
    # 汇总字段正确
    assert summary["classify"]["page_count"] == 3
    assert summary["text"]["length"] > 100
    assert summary["markdown"]["length"] > 100
    assert summary["markdown"]["pages_with_tables"] == [1]
    # md 文件已写盘，且与汇总记录一致
    md_file = tmp_path / "601899_2026半年报.md"
    assert md_file.exists()
    assert summary["markdown"]["file"] == str(md_file)


# ===========================================================================
# 年报（352 页，纯文本，含部分无文本层页）
# ===========================================================================
def test_classify_annual_report(annual_report_path: Path) -> None:
    """年报应为纯文本、352 页，且无文本层页集合固定。"""
    cls = tool.classify_pdf_doc(annual_report_path)
    assert cls.pdf_type == "text_based"
    assert cls.page_count == 352
    assert set(cls.pages_needing_ocr) == _ANNUAL_OCR_PAGES


def test_extract_markdown_annual_report_limited_pages(
    annual_report_path: Path,
) -> None:
    """对年报取前 2 页应快速返回 Markdown，且表格页不越界。"""
    result = tool.extract_markdown(annual_report_path, pages=[0, 1])
    assert result.markdown
    assert result.engine == "local"
    assert set(result.pages_with_tables) <= {0, 1}
