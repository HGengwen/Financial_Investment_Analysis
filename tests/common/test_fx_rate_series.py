"""外汇长序列入口 ``fetch_rate_series`` 单元测试。

测试覆盖：
    - 长序列按请求条数下发 lmt（不再固定 10 条）
    - 超过 ``FX_IMPACT_MAX_RECORDS`` 自动裁剪
    - 客户端日期过滤与最终条数裁剪
    - 非法 ``max_records`` / 未知货币对
    - ``fetch_rate`` 既有 10 条默认与 50 条硬上限行为不变

运行方式：
    python -m pytest tests/common/test_fx_rate_series.py -v
"""

import sys
from pathlib import Path

import pandas as pd
import pytest

_PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from tools.common import fx_rate as fx_module  # noqa: E402
from tools.common.fx_rate import (  # noqa: E402
    MAX_RECORDS_HARD_LIMIT,
    MAX_RECORDS_PER_CALL,
    _validate_max_records,
    _validate_series_max_records,
    fetch_rate_series,
)


def make_long_df(n: int = 300, start: str = "2025-01-02") -> pd.DataFrame:
    """构造长序列造数（英文列名，工作日频）。"""
    dates = pd.bdate_range(start=start, periods=n)
    return pd.DataFrame(
        {
            "date": dates.strftime("%Y-%m-%d"),
            "close": [7.0 + i * 0.001 for i in range(n)],
        }
    )


class TestFetchRateSeries:
    """长序列入口行为测试。"""

    def test_passes_requested_lmt(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """请求 300 条时，Akshare 调用应收到 lmt=300 而非固定 10。"""
        captured: dict = {}

        def fake_call(ak_symbol: str, lmt: int = 10) -> pd.DataFrame:
            captured["ak_symbol"] = ak_symbol
            captured["lmt"] = lmt
            return make_long_df(300)

        monkeypatch.setattr(fx_module, "_default_akshare_call_lmt", fake_call)
        result = fetch_rate_series("USDCNY", "2025-01-01", "2027-01-01", 300)

        assert result.success is True
        assert captured["lmt"] == 300
        assert captured["ak_symbol"] == "USDCNH"
        assert result.data is not None
        assert len(result.data) == 300

    def test_clips_to_hard_limit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """超过长序列硬上限时，按上限裁剪并只下发裁剪后的 lmt。"""
        captured: dict = {}

        def fake_call(ak_symbol: str, lmt: int = 10) -> pd.DataFrame:
            captured["lmt"] = lmt
            return make_long_df(600)

        monkeypatch.setattr(fx_module, "_default_akshare_call_lmt", fake_call)
        monkeypatch.setattr(fx_module, "FX_IMPACT_MAX_RECORDS", 200)
        result = fetch_rate_series("USDCNY", "2024-01-01", "2026-01-01", 600)

        assert captured["lmt"] == 200
        assert result.data is not None
        assert len(result.data) <= 200

    def test_applies_date_filter_and_trim(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """结束日期之后的数据应被过滤，最终再按 max_records 截取最近 N 条。"""
        monkeypatch.setattr(
            fx_module,
            "_default_akshare_call_lmt",
            lambda ak_symbol, lmt=10: make_long_df(50, start="2024-01-02"),
        )
        result = fetch_rate_series("USDCNY", "2024-01-01", "2024-02-01", 10)

        assert result.success is True
        assert result.data is not None
        assert len(result.data) == 10
        assert (pd.to_datetime(result.data["date"]) <= pd.Timestamp("2024-02-01")).all()

    def test_unknown_symbol_returns_failure(self) -> None:
        """未知货币对不抛异常，返回结构化失败。"""
        result = fetch_rate_series("XXXYYY", "2025-01-01", "2025-02-01", 120)

        assert result.success is False
        assert result.error is not None
        assert "不支持的货币对符号" in result.error


class TestSeriesValidation:
    """长序列参数校验测试。"""

    @pytest.mark.parametrize("bad_value", [0, -1, "10", 1.5, True])
    def test_rejects_invalid_max_records(self, bad_value: object) -> None:
        """非法条数应抛 ValueError。"""
        with pytest.raises(ValueError):
            _validate_series_max_records(bad_value)  # type: ignore[arg-type]


class TestSnapshotBehaviorUnchanged:
    """确认 fetch_rate 既有口径未被长序列入口改动。"""

    def test_snapshot_default_is_ten(self) -> None:
        """快照入口单次默认仍为 10 条。"""
        assert MAX_RECORDS_PER_CALL == 10

    def test_snapshot_hard_limit_is_fifty(self) -> None:
        """快照入口硬上限仍为 50 条。"""
        assert MAX_RECORDS_HARD_LIMIT == 50
        assert _validate_max_records(10**6) == MAX_RECORDS_HARD_LIMIT