"""pdf_extract 工具单元测试（适配 pdf_extract_core 新实现）。

不接触真实 PDF 与网络：分类、提取、渲染、写盘均在模块级名字上打桩，
覆盖范围包括工具函数、业务函数、run_all 全流程、命令行解析与 main 分支。

运行方式：
    python -m pytest tests/common/test_pdf_extract.py -v
"""

from __future__ import annotations

import json
import sys
from argparse import Namespace
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

# 将项目根目录加入 sys.path（动态计算，兼容跨平台）
_PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from tools.common import pdf_extract as tool  # noqa: E402
from tools.common.pdf_extract_core import (  # noqa: E402
    Block,
    Classification,
    Document,
    EngineUnavailable,
    ExtractionResult,
    PageInfo,
    Settings,
)
from tools.common.pdf_extract_core.exporters import OutputPaths  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """把缓存索引与锁目录隔离到临时目录，避免污染仓库 data/。

    Args:
        tmp_path: 临时目录。
        monkeypatch: pytest 补丁夹具。
    """
    monkeypatch.setenv("PDF_EXTRACT_CACHE_ROOT", str(tmp_path / "cache_root"))
    monkeypatch.setenv("PDF_EXTRACT_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.setenv("PDF_EXTRACT_CACHE_ENABLED", "1")


def _dummy_pdf(tmp_path: Path, name: str = "sample.pdf") -> Path:
    """创建仅用于路径校验的占位 PDF。

    Args:
        tmp_path: 临时目录。
        name: 文件名。

    Returns:
        占位文件路径。
    """
    pdf = tmp_path / name
    pdf.write_bytes(b"%PDF-1.4 dummy")
    return pdf


def _classification(
    pdf_type: str = "text_based",
    page_count: int = 1,
    needing: list[int] | None = None,
    confidence: float = 1.0,
    garbled: list[int] | None = None,
) -> Classification:
    """构造分类结果。

    Args:
        pdf_type: 文档类型。
        page_count: 总页数。
        needing: 建议云端解析的页码。
        confidence: 置信度。
        garbled: 疑似乱码页码。

    Returns:
        ``Classification`` 实例。
    """
    return Classification(
        pdf_type=pdf_type,
        page_count=page_count,
        pages_needing_ocr=list(needing or []),
        confidence=confidence,
        garbled_pages=list(garbled or []),
    )


def _extraction(
    pdf: Path,
    *,
    pages: tuple[int, ...] = (0, 1),
    table_pages: tuple[int, ...] = (1,),
    pdf_type: str = "text_based",
    engine: str = "local",
    degraded: bool = False,
    title: str = "测试标题",
) -> ExtractionResult:
    """构造带标题、正文与表格的提取结果。

    Args:
        pdf: 源文件路径。
        pages: 页级信息覆盖的页码。
        table_pages: 表格所在页码。
        pdf_type: 文档类型。
        engine: 引擎名。
        degraded: 是否降级。
        title: 文档标题。

    Returns:
        ``ExtractionResult`` 实例。
    """
    first_page = pages[0] if pages else 0
    blocks = [
        Block(type="title", page=first_page, text=title, level=1),
        Block(type="text", page=first_page, text="正文内容"),
    ]
    for page in table_pages:
        blocks.append(
            Block(
                type="table",
                page=page,
                rows=[["项目", "金额"], ["营收", "100"]],
                table_html="<table><tr><td>项目</td><td>金额</td></tr></table>",
            )
        )
    doc = Document(
        source=pdf,
        page_count=len(pages) or 1,
        pages=[PageInfo(page=page, char_count=100, text_layer=True) for page in pages],
        blocks=blocks,
        title=title,
        pdf_type=pdf_type,
    )
    return ExtractionResult(
        doc=doc,
        engine=engine,
        degraded=degraded,
        degraded_reason="MINERU_API_KEY 未配置，已降级本地引擎" if degraded else "",
        elapsed_ms=36,
    )


def _scanned_extraction(pdf: Path) -> ExtractionResult:
    """构造无文本层的扫描件结果。

    Args:
        pdf: 源文件路径。

    Returns:
        ``ExtractionResult`` 实例。
    """
    doc = Document(
        source=pdf,
        page_count=1,
        pages=[PageInfo(page=0, char_count=0, text_layer=False, image_count=1)],
        blocks=[],
        title="",
        pdf_type="scanned",
    )
    return ExtractionResult(doc=doc, engine="local", elapsed_ms=5)


# ===========================================================================
# 工具函数
# ===========================================================================
def test_output_path_naming() -> None:
    """后缀为空时输出文件名应为 ``{stem}.md``。"""
    pdf = Path("/tmp/601899_2026半年报.pdf")
    out = tool._output_path(pdf, "", Path("/tmp/out"))
    assert out == Path("/tmp/out/601899_2026半年报.md")


def test_output_path_with_suffix() -> None:
    """带后缀时应插入 ``_{suffix}``。"""
    pdf = Path("/tmp/report.pdf")
    out = tool._output_path(pdf, "quality", Path("/tmp/out"))
    assert out == Path("/tmp/out/report_quality.md")


def test_parse_pages_normal() -> None:
    """逗号分隔页码应正确解析；空输入返回 None。"""
    assert tool._parse_pages(None) is None
    assert tool._parse_pages("") is None
    assert tool._parse_pages("0,1,2") == [0, 1, 2]
    assert tool._parse_pages(" 0 , 1 , ") == [0, 1]


def test_parse_pages_range() -> None:
    """区间与混合写法应展开为连续页码。"""
    assert tool._parse_pages("0-3") == [0, 1, 2, 3]
    assert tool._parse_pages("0-1,5") == [0, 1, 5]
    assert tool._parse_pages(" 2 - 3 ") == [2, 3]


@pytest.mark.parametrize("spec", ["0,a,2", "1-", "-1", "3-1"])
def test_parse_pages_invalid(spec: str) -> None:
    """非法页码表达式应抛出 ValueError。

    Args:
        spec: 非法表达式。
    """
    with pytest.raises(ValueError):
        tool._parse_pages(spec)


def test_resolve_pages_one_based() -> None:
    """--page-range 应按 1 基解析并转换为 0 索引。"""
    args = Namespace(pages=None, page_range="1-3,5")
    assert tool._resolve_pages(args) == [0, 1, 2, 4]


def test_resolve_pages_rejects_zero_based_range() -> None:
    """--page-range 出现 0 基页码应报错并提示改用 --pages。"""
    args = Namespace(pages=None, page_range="0-2")
    with pytest.raises(ValueError, match="1 基"):
        tool._resolve_pages(args)


def test_page_range_and_pages_mutually_exclusive() -> None:
    """同时给出 --pages 与 --page-range 应被 argparse 拒绝。"""
    with pytest.raises(SystemExit):
        tool.main(["markdown", "x.pdf", "--pages", "0", "--page-range", "1"])


def test_ensure_output_dir(tmp_path: Path) -> None:
    """应创建不存在的（含父级）输出目录并返回该路径。"""
    target = tmp_path / "nested" / "out"
    result = tool._ensure_output_dir(target)
    assert result == target
    assert target.is_dir()


# ===========================================================================
# 业务函数（打桩模块级名字，不接触真实 PDF）
# ===========================================================================
def test_classify_pdf_doc_mocked(tmp_path: Path) -> None:
    """classify_pdf_doc 应透传 Path 并返回分类对象。"""
    pdf = _dummy_pdf(tmp_path)
    fake = _classification(page_count=5, needing=[2, 3], confidence=0.9)

    with patch.object(tool, "classify", return_value=fake) as mock_fn:
        result = tool.classify_pdf_doc(pdf)

    mock_fn.assert_called_once_with(pdf)
    assert result.pdf_type == "text_based"
    assert result.page_count == 5
    assert result.pages_needing_ocr == [2, 3]


def test_classify_pdf_doc_file_not_found() -> None:
    """文件不存在时应抛出 FileNotFoundError。"""
    with pytest.raises(FileNotFoundError):
        tool.classify_pdf_doc(Path("nonexistent.pdf"))


def test_extract_plain_text_mocked(tmp_path: Path) -> None:
    """extract_plain_text 应返回文本层内容。"""
    pdf = _dummy_pdf(tmp_path)
    with patch.object(tool, "extract_text_layer", return_value="你好") as mock_fn:
        text = tool.extract_plain_text(pdf)

    mock_fn.assert_called_once_with(pdf)
    assert text == "你好"


def test_extract_markdown_mocked(tmp_path: Path) -> None:
    """extract_markdown 应透传 pages 并组装 MarkdownResult。"""
    pdf = _dummy_pdf(tmp_path)
    fake = _extraction(pdf)

    with patch.object(tool, "run", return_value=fake) as mock_fn:
        result = tool.extract_markdown(pdf, pages=[0, 1])

    assert mock_fn.call_args.args[2] == [0, 1]
    assert result.markdown.startswith("# 测试标题")
    assert result.title == "测试标题"
    assert result.pages_with_tables == [1]
    assert result.engine == "local"
    assert result.degraded is False
    assert result.confidence == 1.0


def test_extract_markdown_no_pages(tmp_path: Path) -> None:
    """未指定 pages 时应透传 None（提取全部页）。"""
    pdf = _dummy_pdf(tmp_path)

    with patch.object(tool, "run", return_value=_extraction(pdf)) as mock_fn:
        tool.extract_markdown(pdf)

    assert mock_fn.call_args.args[2] is None


def test_extract_markdown_degraded(tmp_path: Path) -> None:
    """云端不可用降级本地时 MarkdownResult 应标记 degraded。"""
    pdf = _dummy_pdf(tmp_path)
    fake = _extraction(pdf, degraded=True)

    with patch.object(tool, "run", return_value=fake):
        result = tool.extract_markdown(pdf)

    assert result.engine == "local"
    assert result.degraded is True


def test_run_all_mocked(tmp_path: Path) -> None:
    """run_all 应返回 classify/text/markdown 三段汇总。"""
    pdf = _dummy_pdf(tmp_path)
    fake_cls = _classification(page_count=2)

    with (
        patch.object(tool, "classify", return_value=fake_cls),
        patch.object(tool, "run", return_value=_extraction(pdf)),
        patch.object(tool, "render_markdown", return_value="# 渲染\n") as mock_md,
    ):
        summary = tool.run_all(pdf, out_dir=tmp_path / "out")

    assert summary["classify"]["pdf_type"] == "text_based"
    assert summary["classify"]["page_count"] == 2
    assert summary["text"]["content"].startswith("测试标题")
    assert summary["markdown"]["content"] == "# 渲染\n"
    assert summary["markdown"]["pages_with_tables"] == [1]
    assert summary["engine"] == "local"
    mock_md.assert_called_once()


def test_run_all_save_md_calls_write_outputs(tmp_path: Path) -> None:
    """save_md=True 时应调用 write_outputs 并回填 file 字段。"""
    pdf = _dummy_pdf(tmp_path)
    out_dir = tmp_path / "out"
    fake_paths = OutputPaths(markdown=out_dir / "sample.md")

    with (
        patch.object(tool, "classify", return_value=_classification()),
        patch.object(tool, "run", return_value=_extraction(pdf)),
        patch.object(tool, "render_markdown", return_value="# m\n"),
        patch.object(tool, "write_outputs", return_value=fake_paths) as mock_write,
    ):
        summary = tool.run_all(pdf, save_md=True, out_dir=out_dir)

    assert summary["markdown"]["file"] == str(out_dir / "sample.md")
    assert mock_write.call_args.kwargs["bundle"] is False
    assert mock_write.call_args.kwargs["write_md"] is True


def test_run_all_no_save_md(tmp_path: Path) -> None:
    """save_md=False 时不应调用 write_outputs，file 为 None。"""
    pdf = _dummy_pdf(tmp_path)

    with (
        patch.object(tool, "classify", return_value=_classification()),
        patch.object(tool, "run", return_value=_extraction(pdf)),
        patch.object(tool, "render_markdown", return_value="# m\n"),
        patch.object(tool, "write_outputs") as mock_write,
    ):
        summary = tool.run_all(pdf, save_md=False, out_dir=tmp_path / "out")

    assert summary["markdown"]["file"] is None
    mock_write.assert_not_called()


def test_run_all_scanned(tmp_path: Path) -> None:
    """扫描件应返回 scanned 标志且正文为空。"""
    pdf = _dummy_pdf(tmp_path, "scan.pdf")

    with (
        patch.object(tool, "classify", return_value=_classification(
            pdf_type="scanned", needing=[0], confidence=0.9
        )),
        patch.object(tool, "run", return_value=_scanned_extraction(pdf)),
        patch.object(tool, "render_markdown", return_value=""),
    ):
        summary = tool.run_all(pdf, out_dir=tmp_path)

    assert summary["scanned"]["scanned"] is True
    assert summary["text"]["content"] == ""
    assert summary["markdown"]["content"] == ""


# ===========================================================================
# 命令行解析
# ===========================================================================
def test_build_parser_subcommands() -> None:
    """各子命令及关键参数应被正确解析。"""
    parser = tool.build_parser()
    assert parser.parse_args(["detect", "x.pdf"]).command == "detect"

    md = parser.parse_args(
        ["markdown", "x.pdf", "--pages", "0,1", "--save-md", "--bundle", "--emit-json"]
    )
    assert md.command == "markdown"
    assert md.pages == "0,1"
    assert md.save_md is True
    assert md.bundle is True
    assert md.emit_json is True

    extract = parser.parse_args(["extract", "x.pdf", "--engine", "local", "--ack-upload"])
    assert extract.command == "extract"
    assert extract.engine == "local"
    assert extract.ack_upload is True

    assert parser.parse_args(["all", "x.pdf"]).command == "all"
    assert parser.parse_args(["diagnose", "x.pdf"]).command == "diagnose"
    assert parser.parse_args(["usage"]).command == "usage"


def test_settings_from_args_overrides(tmp_path: Path) -> None:
    """CLI 的 --engine/--ack-upload/--out-dir 应覆盖默认配置。"""
    args = Namespace(engine="local", ack_upload=True, out_dir=str(tmp_path / "out"))

    with patch.object(tool, "load_settings", return_value=Settings()):
        settings = tool._settings_from_args(args)

    assert settings.engine == "local"
    assert settings.upload_ack is True
    assert settings.output_dir == tmp_path / "out"


def test_settings_from_args_defaults() -> None:
    """未提供覆盖参数时应保留 load_settings 的默认值。"""
    args = Namespace(engine=None, ack_upload=False, out_dir=None)

    with patch.object(tool, "load_settings", return_value=Settings()):
        settings = tool._settings_from_args(args)

    assert settings.engine == "auto"
    assert settings.upload_ack is False


# ===========================================================================
# main 入口
# ===========================================================================
def test_main_detect_missing_file(capsys: pytest.CaptureFixture[str]) -> None:
    """对不存在的文件，main 应返回退出码 2。"""
    code = tool.main(["detect", "nonexistent.pdf"])
    assert code == 2
    assert "不存在" in capsys.readouterr().err


def test_main_detect_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """detect 成功时应返回 0 并输出 JSON。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")

    with patch.object(tool, "classify", return_value=_classification()):
        code = tool.main(["detect", str(pdf)])

    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["success"] is True
    assert out["data"]["pdf_type"] == "text_based"
    assert out["data"]["scanned"] is False
    assert out["meta"]["command"] == "detect"


def test_main_text_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """text 子命令应输出正文与引擎信息。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")

    with patch.object(tool, "run", return_value=_extraction(pdf, degraded=True)):
        code = tool.main(["text", str(pdf)])

    assert code == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert "正文内容" in data["content"]
    assert data["length"] == len(data["content"])
    assert data["engine"] == "local"
    assert data["degraded"] is True
    assert data["scanned"] is False


def test_main_text_engine_unavailable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """引擎不可用时应返回退出码 1 并带降级命令。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")
    error = EngineUnavailable("未配置 MINERU_API_KEY", fallback_cmd="--engine local")

    with patch.object(tool, "run", side_effect=error):
        code = tool.main(["text", str(pdf)])

    assert code == 1
    err = capsys.readouterr().err
    assert "MINERU_API_KEY" in err
    assert "--engine local" in err


def test_main_markdown_save(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """markdown --save-md 应写盘并记录 file 字段。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")
    out_dir = tmp_path / "out"

    with patch.object(tool, "run", return_value=_extraction(pdf)):
        code = tool.main(["markdown", str(pdf), "--save-md", "--out-dir", str(out_dir)])

    assert code == 0
    data = json.loads(capsys.readouterr().out)["data"]
    bundle_dirs = list(out_dir.glob("s__*"))
    assert len(bundle_dirs) == 1
    md_file = bundle_dirs[0] / "s.md"
    assert data["file"] == str(md_file)
    assert md_file.read_text(encoding="utf-8").startswith("# 测试标题")


def test_main_markdown_without_save(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """未加 --save-md 时不应写盘，file 为 None。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")
    out_dir = tmp_path / "out"

    with patch.object(tool, "run", return_value=_extraction(pdf)):
        code = tool.main(["markdown", str(pdf), "--out-dir", str(out_dir)])

    assert code == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["file"] is None
    assert not (out_dir / "s.md").exists()


def test_main_markdown_bundle_writes_md(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--bundle 应写入目录包正文，无需额外 --save-md。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")
    out_dir = tmp_path / "out"

    with patch.object(tool, "run", return_value=_extraction(pdf)):
        code = tool.main(["markdown", str(pdf), "--bundle", "--out-dir", str(out_dir)])

    assert code == 0
    data = json.loads(capsys.readouterr().out)["data"]
    bundle_dirs = list(out_dir.glob("s__*"))
    assert len(bundle_dirs) == 1
    md_file = bundle_dirs[0] / "s.md"
    assert data["file"] == str(md_file)
    assert md_file.exists()
    assert (bundle_dirs[0] / "quality_report.md").exists()


def test_main_markdown_scanned(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """扫描件应返回 scanned 标志与空 Markdown。"""
    pdf = _dummy_pdf(tmp_path, "scan.pdf")

    with patch.object(tool, "run", return_value=_scanned_extraction(pdf)):
        code = tool.main(["markdown", str(pdf), "--out-dir", str(tmp_path / "out")])

    assert code == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["scanned"] is True
    assert data["content"] == ""


def test_main_all_mocked(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """all 子命令应输出 classify/text/markdown 三段。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")

    with (
        patch.object(tool, "classify", return_value=_classification(page_count=2)),
        patch.object(tool, "run", return_value=_extraction(pdf)),
        patch.object(tool, "render_markdown", return_value="# m\n"),
    ):
        code = tool.main(["all", str(pdf), "--out-dir", str(tmp_path / "out")])

    assert code == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert set(data) >= {"classify", "text", "markdown"}
    assert data["markdown"]["content"] == "# m\n"


def test_main_extract_mocked(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """extract 子命令应输出目录包路径。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")
    out_dir = tmp_path / "out"
    fake_paths = OutputPaths(
        markdown=out_dir / "s.md",
        quality_report=out_dir / "s.quality_report.md",
        content_list=out_dir / "content_list.json",
        document_json=out_dir / "document.json",
    )

    with (
        patch.object(tool, "run", return_value=_extraction(pdf)),
        patch.object(tool, "render_markdown", return_value="# 正文\n"),
        patch.object(tool, "write_outputs", return_value=fake_paths) as mock_write,
    ):
        code = tool.main(["extract", str(pdf), "--out-dir", str(out_dir), "--emit-json"])

    assert code == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["file"] == str(out_dir / "s.md")
    assert data["quality_report"] == str(out_dir / "s.quality_report.md")
    assert data["content_list"] == str(out_dir / "content_list.json")
    assert data["document_json"] == str(out_dir / "document.json")
    assert mock_write.call_args.kwargs["bundle"] is True
    assert mock_write.call_args.kwargs["emit_json"] is True


# ===========================================================================
# 扫描格式检测（scanned / mixed）
# ===========================================================================
def test_scan_flag_text_based() -> None:
    """纯文本 PDF 不应标记为扫描格式。"""
    flag = tool._scan_flag(_classification(pdf_type="text_based"))
    assert flag["scanned"] is False
    assert "note" not in flag


def test_scan_flag_scanned() -> None:
    """scanned 类型应标记并提示改用云端 mineru。"""
    flag = tool._scan_flag(_classification(pdf_type="scanned", needing=[0, 1]))
    assert flag["scanned"] is True
    assert "无文本层" in flag["note"]
    assert "mineru" in flag["note"]
    assert "0, 1" in flag["note"]


def test_scan_flag_mixed() -> None:
    """mixed 类型应标记为扫描格式。"""
    flag = tool._scan_flag(_classification(pdf_type="mixed", needing=[3]))
    assert flag["scanned"] is True


def test_scan_flag_pages_needing_ocr() -> None:
    """即使 pdf_type 为 text_based，存在无文本层页也应标记。"""
    flag = tool._scan_flag(_classification(pdf_type="text_based", needing=[2]))
    assert flag["scanned"] is True


# ===========================================================================
# v8：CLI 云端参数、JSON 字段、质量报告与预检
# ===========================================================================
def test_build_parser_cloud_and_input_args() -> None:
    """markdown/all/extract/diagnose 应接受云端参数与 --input/--quiet。"""
    parser = tool.build_parser()

    md = parser.parse_args(
        [
            "markdown",
            "x.pdf",
            "--language",
            "en",
            "--model-version",
            "pipeline",
            "--tier",
            "advanced",
            "--no-reparse",
            "--no-chunking",
        ]
    )
    assert md.language == "en"
    assert md.model_version == "pipeline"
    assert md.tier == "advanced"
    assert md.no_reparse is True
    assert md.no_chunking is True

    all_args = parser.parse_args(
        ["all", "x.pdf", "--bundle", "--emit-json", "--quality-report"]
    )
    assert all_args.bundle is True
    assert all_args.emit_json is True
    assert all_args.quality_report is True

    extract = parser.parse_args(
        ["extract", "--input", "x.pdf", "--quiet", "--no-print", "--allow-chunking"]
    )
    assert extract.input == "x.pdf"
    assert extract.quiet is True
    assert extract.no_print is True
    assert extract.allow_chunking is True

    diagnose = parser.parse_args(["diagnose", "--input", "x.pdf"])
    assert diagnose.input == "x.pdf"


def test_settings_from_args_cloud_flags() -> None:
    """--language/--model-version/--tier/--allow-chunking/--no-reparse 应映射到配置。"""
    args = Namespace(
        language="en",
        model_version="pipeline",
        tier="advanced",
        allow_chunking=True,
        no_reparse=True,
    )

    with patch.object(tool, "load_settings", return_value=Settings()):
        settings = tool._settings_from_args(args)

    assert settings.language == "en"
    assert settings.model_version == "pipeline"
    assert settings.tier == "advanced"
    assert settings.allow_chunking is True
    assert settings.allow_reparse is False


def test_settings_from_args_no_chunking() -> None:
    """--no-chunking 应关闭分段。"""
    args = Namespace(allow_chunking=False, no_chunking=True)

    with patch.object(tool, "load_settings", return_value=Settings()):
        settings = tool._settings_from_args(args)

    assert settings.allow_chunking is False


def test_base_data_has_v8_fields(tmp_path: Path) -> None:
    """markdown/text 的 JSON 应包含 v8 新增字段。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")
    data = tool._base_data(_extraction(pdf))

    assert {
        "table_count",
        "invalid_tables",
        "review_pages",
        "model_version",
        "task_id",
        "reparse_pages",
        "duration_ms",
    } <= set(data)
    assert data["table_count"] == 1


def test_quality_report_has_nine_sections(tmp_path: Path) -> None:
    """质量报告应固定输出 9 个章节，本地引擎明确标注"不执行"。"""
    from tools.common.pdf_extract_core import build_quality_report

    pdf = _dummy_pdf(tmp_path, "s.pdf")
    report = build_quality_report(_extraction(pdf), Settings())

    for index in range(1, 10):
        assert f"## {index}." in report
    assert "不执行" in report


def test_table_metrics_numeric_ratio_and_merged_cells() -> None:
    """数值占比识别千分位/百分号/括号负数，合并单元格按跨行跨列计数。"""
    from tools.common.pdf_extract_core.quality import table_metrics

    rows = [["项目", "2025年", "占比"], ["收入", "1,234.5", "12.5%"], ["成本", "(88)", ""]]
    html = '<table><tr><td colspan="2">合计</td><td rowspan="3">备注</td></tr></table>'

    metrics = table_metrics(rows, html)

    assert metrics.numeric_ratio == pytest.approx(round(3 / 8, 4))
    assert metrics.merged_cells == 2


def test_quality_report_includes_v8_extra_fields(tmp_path: Path) -> None:
    """§8.6 增补字段应出现在质量报告中且有实际取值。"""
    from tools.common.pdf_extract_core import build_quality_report

    pdf = _dummy_pdf(tmp_path, "s.pdf")
    result = _extraction(pdf)
    table = next(block for block in result.doc.blocks if block.is_table)
    table.rows = [["项目", "金额", "占比"], ["营收", "1,200", "60%"], ["成本", "(300)", "15%"]]
    table.table_html = '<table><tr><td colspan="2">合并</td></tr></table>'
    table.rotated = True
    result.doc.blocks.append(
        Block(type="equation", page=result.doc.blocks[0].page, text="E=MC^2")
    )

    report = build_quality_report(result, Settings())

    for token in (
        "| 文件体积 |",
        "| 解析档位 |",
        "| API 基址 |",
        "| 限额快照 |",
        "| 分段策略 |",
        "| 内容块数 | 4 |",
        "| 公式数 | 1 |",
        "| 旋转表格数 | 1 |",
        "数值占比",
        "合并单元格",
    ):
        assert token in report

    table_line = next(line for line in report.splitlines() if line.startswith("| p2 | 3 | 3 |"))
    assert "0.4444" in table_line  # 数值占比
    assert "| 1 |" in table_line  # 合并单元格
    # 本地引擎统计原生文本层，标签不应写成云端口径
    assert "| 文本层页数 | 2 |" in report
    assert "有文本页数" not in report


def test_quality_report_marks_partial_scope_and_cloud_text_label(tmp_path: Path) -> None:
    """云端抽样提取应改用「有文本页数」，并标注文档分类按参与页推断。"""
    from tools.common.pdf_extract_core import build_quality_report

    pdf = _dummy_pdf(tmp_path, "s.pdf")
    result = _extraction(pdf, engine="mineru")
    result.doc.page_count = 10  # 全文 10 页，仅提取 2 页

    report = build_quality_report(result, Settings())

    assert "| 有文本页数 | 2 |" in report
    assert "| 文本层页数 |" not in report
    assert "| 文档分类 | text_based（按参与页推断） |" in report
    assert "| 文本页口径 |" in report


def test_deduplicate_tables_same_page_only() -> None:
    """同页完全相同的表格只保留一张，跨页相同表格不误删。"""
    from tools.common.pdf_extract_core.merger import deduplicate_tables

    html = "<table><tr><td>项目</td><td>金额</td></tr></table>"
    blocks = [
        Block(type="table", page=1, table_html=html),
        # 仅空白差异视为同一张表
        Block(type="table", page=1, table_html=html.replace("</td>", "</td>\n ")),
        Block(type="table", page=2, table_html=html),
        Block(type="text", page=1, text="正文"),
    ]

    kept, dropped = deduplicate_tables(blocks)

    assert len(kept) == 3
    assert dropped == {1: 1}
    assert [block.page for block in kept] == [1, 2, 1]


def test_deduplicate_tables_falls_back_to_rows() -> None:
    """无 HTML 时按行数据判重，数据不同的表格保留。"""
    from tools.common.pdf_extract_core.merger import deduplicate_tables

    blocks = [
        Block(type="table", page=0, rows=[["a", "b"]]),
        Block(type="table", page=0, rows=[["a", "b"]]),
        Block(type="table", page=0, rows=[["a", "c"]]),
    ]

    kept, dropped = deduplicate_tables(blocks)

    assert len(kept) == 2
    assert dropped == {0: 1}


def test_pipeline_deduplicates_same_page_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """管线剔除同页重复表格后，块列表、页级计数与告警保持一致。"""
    from tools.common.pdf_extract_core import pipeline

    pdf = _dummy_pdf(tmp_path, "dup.pdf")
    html = "<table><tr><td>项目</td><td>金额</td></tr></table>"
    doc = Document(
        source=pdf,
        page_count=1,
        pages=[PageInfo(page=0, char_count=100, text_layer=True, table_count=2)],
        blocks=[
            Block(type="table", page=0, table_html=html),
            Block(type="table", page=0, table_html=html),
        ],
    )
    fake = ExtractionResult(doc=doc, engine="local", elapsed_ms=1)

    class _FakeEngine:
        """返回预置结果的假引擎。"""

        def extract(self, *args: object, **kwargs: object) -> ExtractionResult:
            """直接返回预置结果。"""
            return fake

    monkeypatch.setattr(pipeline, "create_engine", lambda name: _FakeEngine())
    result = pipeline.run(pdf, Settings(engine="local"))

    assert sum(1 for block in result.doc.blocks if block.is_table) == 1
    assert result.doc.pages[0].table_count == 1
    assert any("重复表格" in warning for warning in result.doc.warnings)


def test_main_markdown_quality_report_writes_md(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """仅加 --quality-report 时也应写正文（方案 §8.4）。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")
    out_dir = tmp_path / "out"

    with patch.object(tool, "run", return_value=_extraction(pdf)):
        code = tool.main(["markdown", str(pdf), "--quality-report", "--out-dir", str(out_dir)])

    assert code == 0
    data = json.loads(capsys.readouterr().out)["data"]
    bundle_dirs = list(out_dir.glob("s__*"))
    assert len(bundle_dirs) == 1
    assert (bundle_dirs[0] / "s.md").exists()
    assert data["quality_report"] == str(bundle_dirs[0] / "quality_report.md")


def test_main_markdown_cache_hit_skips_engine(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """第二次同源同参调用命中缓存，不再触发引擎。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")
    out_dir = tmp_path / "out"

    with patch.object(tool, "run", return_value=_extraction(pdf)) as mocked:
        assert tool.main(["markdown", str(pdf), "--bundle", "--out-dir", str(out_dir)]) == 0
        capsys.readouterr()
        assert tool.main(["markdown", str(pdf), "--bundle", "--out-dir", str(out_dir)]) == 0

    data = json.loads(capsys.readouterr().out)["data"]
    assert mocked.call_count == 1
    assert data["cache"]["hit"] is True
    assert data["cache"]["reason"] == "hit"
    assert data["content"].startswith("# 测试标题")


def test_main_markdown_force_reruns_engine(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--force 忽略命中强制重跑。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")
    out_dir = tmp_path / "out"

    with patch.object(tool, "run", return_value=_extraction(pdf)) as mocked:
        assert tool.main(["markdown", str(pdf), "--bundle", "--out-dir", str(out_dir)]) == 0
        capsys.readouterr()
        assert (
            tool.main(
                ["markdown", str(pdf), "--bundle", "--force", "--out-dir", str(out_dir)]
            )
            == 0
        )

    data = json.loads(capsys.readouterr().out)["data"]
    assert mocked.call_count == 2
    assert data["cache"]["hit"] is False
    assert data["cache"]["reason"] == "forced"


def test_main_cache_status_does_not_extract(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--cache-status 只报告，不提取、不落盘。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")
    out_dir = tmp_path / "out"

    with patch.object(tool, "run", side_effect=AssertionError("不应调用引擎")):
        code = tool.main(["markdown", str(pdf), "--cache-status", "--out-dir", str(out_dir)])

    data = json.loads(capsys.readouterr().out)["data"]
    assert code == 0
    assert data["cache"]["hit"] is False
    assert data["cache"]["reason"] == "no_meta"
    assert data["meta"] is None
    assert not out_dir.exists()


def test_main_cache_only_miss_returns_3(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--cache-only 未命中时退出码 3，并回填 cache 对象。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")

    code = tool.main(
        ["markdown", str(pdf), "--cache-only", "--out-dir", str(tmp_path / "out")]
    )

    payload = json.loads(capsys.readouterr().err)
    assert code == 3
    assert payload["success"] is False
    assert payload["cache"]["reason"] == "no_meta"


def test_main_no_cache_skips_meta(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--no-cache 时既不读也不写元数据。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")
    out_dir = tmp_path / "out"

    with patch.object(tool, "run", return_value=_extraction(pdf)):
        assert (
            tool.main(
                ["markdown", str(pdf), "--bundle", "--no-cache", "--out-dir", str(out_dir)]
            )
            == 0
        )

    data = json.loads(capsys.readouterr().out)["data"]
    bundle_dirs = list(out_dir.glob("s__*"))
    assert data["cache"]["enabled"] is False
    assert data["cache"]["reason"] == "disabled"
    assert len(bundle_dirs) == 0
    assert (out_dir / "s").is_dir()


def test_main_extract_input_alias_and_quiet(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """extract 应用 --input 指定路径，--quiet 时不回显正文。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")

    with (
        patch.object(tool, "run", return_value=_extraction(pdf)),
        patch.object(tool, "render_markdown", return_value="# 正文\n"),
        patch.object(tool, "write_outputs", return_value=OutputPaths()),
    ):
        code = tool.main(
            ["extract", "--input", str(pdf), "--quiet", "--out-dir", str(tmp_path / "out")]
        )

    assert code == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["content"] == ""
    assert data["length"] == len("# 正文\n")


def test_main_diagnose_includes_profile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """diagnose 应输出预检字段与分段规划。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")
    profile = {
        "page_count": 352,
        "size_bytes": 1024,
        "scanned_pages": [107],
        "header_footer_candidates": [],
        "repeated_lines_count": 2,
        "section_source": "toc",
        "section_count": 3,
        "section_boundaries": [{"page": 0, "title": "第一节", "level": 1}],
    }

    with (
        patch.object(tool, "classify", return_value=_classification(page_count=352)),
        patch.object(tool, "_safe_profile", return_value=profile),
        patch.object(tool, "engine_status", return_value={"engine": "auto"}),
    ):
        code = tool.main(["diagnose", str(pdf)])

    assert code == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["section_source"] == "toc"
    assert data["repeated_lines_count"] == 2
    assert data["planned_chunks"][0]["start"] == 0


def test_plan_chunks_respects_section_boundaries() -> None:
    """分段应优先在章节边界断开，且每段不超过上限。"""
    from tools.common.pdf_extract_core import plan_chunks

    chunks = plan_chunks(400, [{"page": 0}, {"page": 150}, {"page": 320}], 200)

    assert [(item["start"], item["end"]) for item in chunks] == [(0, 150), (150, 320), (320, 400)]
    assert all(item["pages"] <= 200 for item in chunks)


def test_plan_chunks_hard_split_without_boundaries() -> None:
    """无章节边界时应按页数硬切。"""
    from tools.common.pdf_extract_core import plan_chunks

    chunks = plan_chunks(450, [], 200)

    assert [(item["start"], item["end"]) for item in chunks] == [(0, 200), (200, 400), (400, 450)]


def test_detect_garbled_foreign_script() -> None:
    """判据 3 应按外语系字符占比命中，而非"中文占比低"误判英文页。"""
    from tools.common.pdf_extract_core import detect_garbled

    foreign = "财务报表附注 " + "ጸጹድጽው" * 4
    assert detect_garbled(foreign, language="ch")[0] is True

    plain_english = "Consolidated statement of cash flows for the year ended 31 December 2024"
    assert detect_garbled(plain_english, language="en")[0] is False


# ===========================================================================
# P8：云端请求的指数退避重试（方案 §5.1.2）
# ===========================================================================
def _retry_settings(**overrides: object) -> Settings:
    """构造零等待的重试配置，避免单测真实 sleep。

    Args:
        **overrides: 需要覆盖的配置字段。

    Returns:
        退避基数为 0 的 ``Settings``。
    """
    base: dict[str, object] = {
        "retry_max_attempts": 3,
        "retry_base_delay": 0.0,
        "retry_max_delay": 0.0,
        "retry_backoff_factor": 2.0,
        "retry_jitter": 0.0,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


class _ScriptedClient:
    """按脚本返回响应或抛异常的假 HTTP 客户端。"""

    def __init__(self, items: list[object]) -> None:
        """初始化脚本队列。

        Args:
            items: ``httpx.Response`` 或待抛异常，按调用顺序消费。
        """
        self._items = list(items)
        self.calls = 0

    def request(self, method: str, url: str, **kwargs: object) -> httpx.Response:
        """返回脚本中的下一项。

        Args:
            method: HTTP 方法（忽略）。
            url: 请求地址（忽略）。
            **kwargs: 其他请求参数（忽略）。

        Returns:
            脚本中的响应。

        Raises:
            AssertionError: 脚本已耗尽。
            Exception: 脚本中的异常项原样抛出。
        """
        self.calls += 1
        if not self._items:
            raise AssertionError("请求次数超出脚本")
        item = self._items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item  # type: ignore[return-value]


def _mineru_engine(settings: Settings, client: _ScriptedClient):
    """构造已绑定重试上下文的云端引擎。

    Args:
        settings: 运行配置。
        client: 假 HTTP 客户端。

    Returns:
        ``(engine, client)`` 二元组。
    """
    from tools.common.pdf_extract_core.engines.mineru_api import MineruEngine

    engine = MineruEngine(client=client)  # type: ignore[arg-type]
    engine._begin_retry_session(settings)
    return engine, client


def test_retry_delay_is_exponential_and_capped() -> None:
    """退避应按指数增长，并受单次上限约束。"""
    settings = Settings(
        retry_base_delay=2.0,
        retry_backoff_factor=2.0,
        retry_max_delay=30.0,
        retry_jitter=0.0,
    )
    assert [settings.retry_delay(n) for n in (1, 2, 3)] == [2.0, 4.0, 8.0]

    capped = Settings(
        retry_base_delay=20.0,
        retry_backoff_factor=2.0,
        retry_max_delay=30.0,
        retry_jitter=0.0,
    )
    assert capped.retry_delay(3) == 30.0
    assert settings.retry_delay(0) == 0.0


def test_mineru_request_retries_5xx_then_succeeds() -> None:
    """503/502 应重试，第 3 次成功返回并记录两条重试。"""
    settings = _retry_settings()
    client = _ScriptedClient([httpx.Response(503), httpx.Response(502), httpx.Response(200)])
    engine, client = _mineru_engine(settings, client)

    response = engine._request(client, "GET", "https://unit.test/x", action="轮询任务")

    assert response.status_code == 200
    assert client.calls == 3
    assert engine.retry_exhausted is False
    assert [item["status"] for item in engine.retries] == ["503", "502"]
    assert [item["attempt"] for item in engine.retries] == [1, 2]


def test_mineru_request_marks_exhaustion() -> None:
    """重试耗尽应抛 EngineNetworkError 并携带 retry_exhausted 与记录。"""
    from tools.common.pdf_extract_core.engines.base import EngineNetworkError

    settings = _retry_settings(retry_max_attempts=2)
    client = _ScriptedClient([httpx.Response(500)] * 3)
    engine, client = _mineru_engine(settings, client)

    with pytest.raises(EngineNetworkError) as info:
        engine._request(client, "GET", "https://unit.test/x", action="创建任务")

    assert client.calls == 3
    assert info.value.retry_exhausted is True
    assert len(info.value.retries) == 2


def test_mineru_request_does_not_retry_401() -> None:
    """鉴权失败不重试，直接返回响应交给上层翻译。"""
    settings = _retry_settings()
    client = _ScriptedClient([httpx.Response(401)])
    engine, client = _mineru_engine(settings, client)

    response = engine._request(client, "GET", "https://unit.test/x", action="创建任务")

    assert response.status_code == 401
    assert client.calls == 1
    assert engine.retries == []


def test_mineru_poll_403_retries_but_create_403_does_not() -> None:
    """仅轮询阶段 403 视为瞬时异常。"""
    settings = _retry_settings()

    poll_client = _ScriptedClient([httpx.Response(403), httpx.Response(200)])
    poll_engine, poll_client = _mineru_engine(settings, poll_client)
    response = poll_engine._request(
        poll_client, "GET", "https://unit.test/poll", action="轮询任务"
    )
    assert response.status_code == 200
    assert poll_client.calls == 2
    assert poll_engine.retries[0]["status"] == "403"

    create_client = _ScriptedClient([httpx.Response(403)])
    create_engine, create_client = _mineru_engine(settings, create_client)
    create_response = create_engine._request(
        create_client, "POST", "https://unit.test/create", action="创建任务"
    )
    assert create_response.status_code == 403
    assert create_client.calls == 1
    assert create_engine.retries == []


def test_mineru_429_exhaustion_maps_to_quota_error() -> None:
    """429 重试耗尽应归为配额异常，便于 CLI 提示额度问题。"""
    from tools.common.pdf_extract_core.engines.base import EngineQuotaError

    settings = _retry_settings(retry_max_attempts=1)
    client = _ScriptedClient([httpx.Response(429), httpx.Response(429)])
    engine, client = _mineru_engine(settings, client)

    with pytest.raises(EngineQuotaError) as info:
        engine._request(client, "POST", "https://unit.test/create", action="创建任务")

    assert client.calls == 2
    assert info.value.retry_exhausted is True


def test_mineru_network_error_is_retried() -> None:
    """连接异常应重试，记录状态码为 ``-``。"""
    settings = _retry_settings()
    client = _ScriptedClient([httpx.ConnectError("boom"), httpx.Response(200)])
    engine, client = _mineru_engine(settings, client)

    response = engine._request(client, "GET", "https://unit.test/x", action="下载结果")

    assert response.status_code == 200
    assert client.calls == 2
    assert engine.retries[0]["status"] == "-"


def test_settings_from_args_retry_overrides() -> None:
    """--retry-attempts/--no-retry/--retry-base-delay 应映射到配置。"""
    with patch.object(tool, "load_settings", return_value=Settings()):
        no_retry = tool._settings_from_args(Namespace(no_retry=True))
        limited = tool._settings_from_args(
            Namespace(retry_attempts=1, retry_base_delay=0.5)
        )

    assert no_retry.retry_max_attempts == 0
    assert limited.retry_max_attempts == 1
    assert limited.retry_base_delay == 0.5


def test_build_parser_retry_args() -> None:
    """CLI 应接受重试参数，且 --retry-attempts 与 --no-retry 互斥。"""
    parser = tool.build_parser()
    args = parser.parse_args(
        ["markdown", "x.pdf", "--retry-attempts", "2", "--retry-base-delay", "0.5"]
    )
    assert args.retry_attempts == 2
    assert args.retry_base_delay == 0.5

    with pytest.raises(SystemExit):
        parser.parse_args(["markdown", "x.pdf", "--retry-attempts", "2", "--no-retry"])


def test_base_data_includes_retry_fields(tmp_path: Path) -> None:
    """JSON 公共字段应包含 retry_count 与 retries。"""
    pdf = _dummy_pdf(tmp_path, "s.pdf")
    data = tool._base_data(_extraction(pdf))

    assert data["retry_count"] == 0
    assert data["retries"] == []


def test_quality_report_lists_retries(tmp_path: Path) -> None:
    """质量报告第 1 章应展示重试次数与明细。"""
    from tools.common.pdf_extract_core import build_quality_report

    pdf = _dummy_pdf(tmp_path, "s.pdf")
    result = _extraction(pdf)
    result.retries = [
        {"stage": "轮询任务", "attempt": 1, "status": "503", "delay_s": 2.0, "error": "HTTP 503"}
    ]

    report = build_quality_report(result, Settings())

    assert "| 重试次数 | 1 |" in report
    assert "#1 轮询任务 HTTP 503" in report
