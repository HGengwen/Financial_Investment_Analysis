"""外汇影响计算核心 ``fx_impact`` 单元测试（全部离线）。

测试覆盖：
    - 已知 beta 的合成序列还原精度
    - 完全负相关场景
    - 日期错位时按 inner join 对齐
    - 样本不足、空序列、非法冲击
    - 滚动窗口大于样本时不崩溃
    - 敞口映射四级优先级
    - 窗口裁剪与情景表口径

运行方式：
    python -m pytest tests/common/test_fx_impact.py -v
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from tools.common.fx_impact import (  # noqa: E402
    align_series,
    compute_fx_impact,
    resolve_exposure,
)


def make_pair(
    n: int = 200,
    beta: float = 2.0,
    noise: float = 0.001,
    seed: int = 42,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """构造已知 beta 的个股与汇率价格序列。

    Args:
        n: 收益观测数（生成 n+1 个价格点）。
        beta: 真实敏感度。
        noise: 个股收益噪声标准差。
        seed: 随机种子。

    Returns:
        ``(stock_df, fx_df)``，均含 date / close。
    """
    rng = np.random.default_rng(seed)
    r_fx = rng.normal(0.0, 0.005, n)
    r_stock = beta * r_fx + rng.normal(0.0, noise, n)
    dates = pd.bdate_range("2025-01-02", periods=n + 1)

    fx_close = 7.0 * np.exp(np.concatenate([[0.0], np.cumsum(r_fx)]))
    stock_close = 20.0 * np.exp(np.concatenate([[0.0], np.cumsum(r_stock)]))
    date_text = dates.strftime("%Y-%m-%d")

    return (
        pd.DataFrame({"date": date_text, "close": stock_close}),
        pd.DataFrame({"date": date_text, "close": fx_close}),
    )


class TestBetaRecovery:
    """合成序列还原精度测试。"""

    def test_recovers_positive_beta(self) -> None:
        """r_stock = 2 * r_fx + 噪声时，beta 应接近 2。"""
        stock, fx = make_pair(n=200, beta=2.0, noise=0.001)
        result = compute_fx_impact(
            stock, {"USDCNY": fx}, window=120, min_obs=60
        )
        pair = result["pairs"][0]

        assert pair["status"] == "ok"
        assert pair["beta"] == pytest.approx(2.0, abs=0.05)
        assert pair["corr"] is not None and pair["corr"] > 0.9
        assert pair["r2"] is not None and pair["r2"] > 0.8
        assert result["n_obs"] == 120

    def test_recovers_negative_beta(self) -> None:
        """完全负相关时 beta 为负且 corr 接近 -1。"""
        stock, fx = make_pair(n=150, beta=-1.5, noise=0.0, seed=7)
        result = compute_fx_impact(
            stock, {"USDCNY": fx}, window=120, min_obs=60
        )
        pair = result["pairs"][0]

        assert pair["beta"] == pytest.approx(-1.5, abs=1e-6)
        assert pair["corr"] == pytest.approx(-1.0, abs=1e-6)

    def test_scenario_uses_log_transform(self) -> None:
        """情景冲击按 ln(1+s) 折算，而非线性近似。"""
        stock, fx = make_pair(n=200, beta=2.0, noise=0.0)
        result = compute_fx_impact(
            stock,
            {"USDCNY": fx},
            window=120,
            min_obs=60,
            shocks_pct=(3.0,),
        )
        pair = result["pairs"][0]
        expected = pair["beta"] * np.log1p(0.03) * 100.0

        assert pair["scenarios"][0]["shock_pct"] == 3.0
        assert pair["scenarios"][0]["implied_return_pct"] == pytest.approx(
            expected, abs=1e-3
        )


class TestAlignment:
    """日期对齐测试。"""

    def test_inner_join_on_dates(self) -> None:
        """仅保留双方都有数据的交易日。"""
        dates = pd.bdate_range("2025-01-02", periods=10).strftime("%Y-%m-%d")
        stock = pd.DataFrame({"date": dates, "close": np.linspace(20, 21, 10)})
        fx = pd.DataFrame(
            {"date": dates[::2], "close": np.linspace(7.0, 7.1, 5)}
        )

        aligned = align_series(stock, fx)

        assert len(aligned) == 5
        assert list(aligned.columns) == ["date", "stock_close", "fx_close"]

    def test_accepts_compact_date_format(self) -> None:
        """兼容 YYYYMMDD 与 YYYY-MM-DD 混用。"""
        stock = pd.DataFrame(
            {"date": ["20250102", "20250103"], "close": [20.0, 20.2]}
        )
        fx = pd.DataFrame(
            {"date": ["2025-01-02", "2025-01-03"], "close": [7.0, 7.05]}
        )

        aligned = align_series(stock, fx)

        assert len(aligned) == 2

    def test_insufficient_sample_marks_status(self) -> None:
        """对齐样本低于 min_obs 时标记 insufficient_data。"""
        stock, fx = make_pair(n=30, beta=2.0, noise=0.0)
        result = compute_fx_impact(
            stock, {"USDCNY": fx}, window=120, min_obs=60
        )
        pair = result["pairs"][0]

        assert pair["status"] == "insufficient_data"
        assert pair["beta"] is None
        assert pair["n_obs"] < 60

    def test_empty_stock_returns_invalid_series(self) -> None:
        """空个股序列不抛异常，返回 invalid_series。"""
        _, fx = make_pair(n=100)
        result = compute_fx_impact([], {"USDCNY": fx})

        assert result["pairs"][0]["status"] == "invalid_series"
        assert result["pairs"][0]["beta"] is None

    def test_empty_fx_mapping_raises(self) -> None:
        """货币对映射为空时应抛 ValueError。"""
        stock, _ = make_pair(n=100)

        with pytest.raises(ValueError):
            compute_fx_impact(stock, {})


class TestEdges:
    """边界与参数校验测试。"""

    def test_invalid_shock_raises(self) -> None:
        """冲击幅度 <= -100% 时抛 ValueError。"""
        stock, fx = make_pair(n=100)

        with pytest.raises(ValueError):
            compute_fx_impact(
                stock, {"USDCNY": fx}, shocks_pct=(-100.0,)
            )

    def test_roll_window_larger_than_sample(self) -> None:
        """滚动窗口大于样本时返回 None 而非崩溃。"""
        stock, fx = make_pair(n=70, beta=1.0)
        result = compute_fx_impact(
            stock,
            {"USDCNY": fx},
            window=120,
            roll_window=200,
            min_obs=60,
        )
        pair = result["pairs"][0]

        assert pair["status"] == "ok"
        assert pair["roll_corr_latest"] is None
        assert pair["roll_corr_percentile"] is None

    def test_window_is_clamped_with_warning(self) -> None:
        """窗口越界时裁剪并写入 warnings。"""
        stock, fx = make_pair(n=100)

        low = compute_fx_impact(stock, {"USDCNY": fx}, window=10)
        high = compute_fx_impact(stock, {"USDCNY": fx}, window=9999)

        assert low["window"] == 60
        assert high["window"] == 400
        assert any("裁剪" in w for w in low["warnings"])
        assert any("裁剪" in w for w in high["warnings"])


class TestExposure:
    """敞口映射优先级测试。"""

    def test_manual_overrides_everything(self) -> None:
        """手动 pairs 优先级最高。"""
        result = resolve_exposure(
            "601899", industry="有色金属", pairs=["eurcny"]
        )

        assert result["pairs"] == ["EURCNY"]
        assert result["basis"] == "manual"

    def test_code_whitelist(self) -> None:
        """代码白名单优先于行业先验。"""
        result = resolve_exposure("601899", industry="有色金属")

        assert result["basis"] == "code"
        assert result["pairs"] == ["USDCNY"]

    def test_industry_prior(self) -> None:
        """未命中白名单时使用行业先验。"""
        result = resolve_exposure("000001", industry="有色金属")

        assert result["basis"] == "industry:有色金属"
        assert result["priors"]["USDCNY"] == "positive"

    def test_default_fallback(self) -> None:
        """行业缺失时回退默认货币对并给出提示。"""
        result = resolve_exposure("000001", industry=None)

        assert result["basis"] == "default"
        assert result["pairs"] == ["USDCNY"]
        assert result["note"]

    def test_disabled_auto_map_requires_pairs(self) -> None:
        """关闭自动映射且未给 pairs 时抛 ValueError。"""
        with pytest.raises(ValueError):
            resolve_exposure("000001", industry="有色金属", auto_map=False)