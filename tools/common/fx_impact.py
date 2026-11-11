"""外汇汇率波动对个股行情影响的纯计算核心。

本模块只做计算，不发起任何网络请求，便于离线单测：

- **敞口映射**：按"手动指定 > 代码白名单 > 行业先验 > 默认"四级解析观察货币对；
- **序列对齐**：个股日线与汇率日线按日期取交集；
- **统计量**：Pearson 相关、OLS beta、t 统计量、R²、波动贡献度；
- **滚动相关**：识别近端关系是否与全样本方向相反（regime flip）；
- **情景冲击**：给定汇率变动幅度，按 beta 折算隐含股价变动。

所有结论均为**统计敏感度**，不构成因果推断或投资建议。

Usage:
    from tools.common.fx_impact import compute_fx_impact, resolve_exposure

    exposure = resolve_exposure("601899", industry="有色金属")
    data = compute_fx_impact(stock_rows, {"USDCNY": fx_df})
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

__all__ = [
    "DEFAULT_SHOCKS",
    "DEFAULT_WINDOW",
    "DEFAULT_ROLL_WINDOW",
    "INDUSTRY_PAIR_MAP",
    "CODE_PAIR_OVERRIDES",
    "align_series",
    "compute_fx_impact",
    "resolve_exposure",
]

# ---------------------------------------------------------------------------
# 默认参数
# ---------------------------------------------------------------------------

#: 默认回归窗口（交易日）。120 日兼顾近端状态与统计稳定性。
DEFAULT_WINDOW = 120
#: 默认滚动相关窗口（交易日）。
DEFAULT_ROLL_WINDOW = 60
#: 默认情景冲击（百分比）。
DEFAULT_SHOCKS: tuple[float, ...] = (-5.0, -3.0, 3.0, 5.0)
#: 回归窗口合法区间。
MIN_WINDOW = 60
MAX_WINDOW = 400
#: 默认最小有效样本数。
DEFAULT_MIN_OBS = 60
#: 显著性判定的近似临界值（大样本正态近似）。
T_CRITICAL = 1.96

#: 行业 → (主观察货币对, 先验方向, 说明)。
#:
#: 先验方向只用于输出解读，**不参与计算**；符号一律以实测 beta 为准。
INDUSTRY_PAIR_MAP: Dict[str, tuple[str, str, str]] = {
    "有色金属": ("USDCNY", "positive", "美元计价商品 + 海外矿产出"),
    "工业金属": ("USDCNY", "positive", "铜铝铅锌等美元计价"),
    "贵金属": ("USDCNY", "positive", "黄金白银美元计价"),
    "小金属": ("USDCNY", "positive", "美元计价 + 出口"),
    "能源金属": ("USDCNY", "positive", "锂钴等美元计价"),
    "石油石化": ("USDCNY", "positive", "原油以美元计价"),
    "电子": ("USDCNY", "positive", "出口占比高、美元结算"),
    "半导体": ("USDCNY", "positive", "出口与美元结算"),
    "消费电子": ("USDCNY", "positive", "出口链"),
    "光伏设备": ("USDCNY", "positive", "出口链"),
    "电池": ("USDCNY", "positive", "出口链"),
    "家用电器": ("USDCNY", "positive", "出口链"),
    "电力设备": ("USDCNY", "positive", "出口链"),
    "机械设备": ("USDCNY", "positive", "出口链"),
    "汽车": ("USDCNY", "positive", "整车与零部件出口"),
    "轻工制造": ("USDCNY", "positive", "出口链"),
    "纺织服饰": ("USDCNY", "positive", "出口链"),
    "医药生物": ("USDCNY", "positive", "CXO 与海外收入"),
    "交通运输": ("USDCNY", "uncertain", "航空为负、航运为正，需二级细分"),
    "航空机场": ("USDCNY", "negative", "美元负债 + 航油成本"),
    "航运港口": ("USDCNY", "positive", "美元运价与海外收入"),
    "房地产": ("USDCNY", "negative", "美元债负担"),
    "房地产开发": ("USDCNY", "negative", "美元债负担"),
    "建筑装饰": ("USDCNY", "negative", "美元债与海外工程"),
    "基础化工": ("USDCNY", "uncertain", "出口与进口原料方向相反"),
    "钢铁": ("USDCNY", "uncertain", "出口与铁矿石进口成本方向相反"),
    "煤炭": ("USDCNY", "neutral", "内外贸煤价联动偏弱"),
    "银行": ("USDCNY", "neutral", "低相关预期"),
    "非银金融": ("USDCNY", "neutral", "低相关预期"),
    "食品饮料": ("USDCNY", "neutral", "低相关预期"),
    "公用事业": ("USDCNY", "neutral", "低相关预期"),
}

#: 默认兜底货币对。
DEFAULT_PAIR = "USDCNY"

#: 代码白名单：仅收录敞口单一且明确的标的，作为比行业更精确的一层。
CODE_PAIR_OVERRIDES: Dict[str, tuple[str, str, str]] = {
    "601899": ("USDCNY", "positive", "紫金矿业：金铜美元计价 + 海外矿产出"),
    "603993": ("USDCNY", "positive", "洛阳钼业：铜钴美元计价 + 海外矿产出"),
    "600362": ("USDCNY", "positive", "江西铜业：铜美元计价"),
    "600547": ("USDCNY", "positive", "山东黄金：黄金美元计价"),
    "601111": ("USDCNY", "negative", "中国国航：美元负债 + 航油成本"),
    "600029": ("USDCNY", "negative", "南方航空：美元负债 + 航油成本"),
    "600115": ("USDCNY", "negative", "中国东航：美元负债 + 航油成本"),
}

#: 货币对解析来源标识。
BASIS_MANUAL = "manual"
BASIS_CODE = "code"
BASIS_INDUSTRY = "industry"
BASIS_DEFAULT = "default"


# ---------------------------------------------------------------------------
# 敞口映射
# ---------------------------------------------------------------------------
def _match_industry(industry: Optional[str]) -> Optional[str]:
    """在行业先验表中查找匹配项（先精确、再包含）。

    Args:
        industry: 东财行业名称，例如"有色金属"。

    Returns:
        命中的行业键；未命中返回 None。
    """
    if not industry:
        return None
    if industry in INDUSTRY_PAIR_MAP:
        return industry
    for key in INDUSTRY_PAIR_MAP:
        if key in industry:
            return key
    return None


def resolve_exposure(
    code: str,
    industry: Optional[str] = None,
    pairs: Optional[Sequence[str]] = None,
    auto_map: bool = True,
) -> Dict[str, Any]:
    """解析个股应观察的外汇货币对（四级优先级）。

    优先级：手动 ``pairs`` > 代码白名单 > 行业先验 > 默认 ``USDCNY``。

    Args:
        code: 6 位股票代码。
        industry: 东财行业名称，可为 None。
        pairs: 手动指定的货币对列表；非空时优先级最高。
        auto_map: 为 False 时必须显式提供 ``pairs``，否则抛 ValueError。

    Returns:
        字典，包含：

        - ``pairs``: 货币对列表；
        - ``basis``: 解析来源（manual / code / industry / default）；
        - ``priors``: 货币对 → 先验方向；
        - ``notes``: 货币对 → 先验说明；
        - ``note``: 需要向用户提示的补充说明（无则为空串）。

    Raises:
        ValueError: ``auto_map=False`` 且未提供 ``pairs``。
    """
    if pairs:
        normalized = [str(p).strip().upper() for p in pairs if str(p).strip()]
        if not normalized:
            raise ValueError("pairs 不能为空")
        priors = {
            p: INDUSTRY_PAIR_MAP[_match_industry(industry)][1]
            if _match_industry(industry)
            else "unknown"
            for p in normalized
        }
        return {
            "pairs": normalized,
            "basis": BASIS_MANUAL,
            "priors": priors,
            "notes": {p: "手动指定" for p in normalized},
            "note": "",
        }

    if not auto_map:
        raise ValueError("关闭自动映射时必须通过 --fx-pairs 显式指定货币对")

    code_key = str(code).zfill(6)
    if code_key in CODE_PAIR_OVERRIDES:
        pair, direction, note = CODE_PAIR_OVERRIDES[code_key]
        return {
            "pairs": [pair],
            "basis": BASIS_CODE,
            "priors": {pair: direction},
            "notes": {pair: note},
            "note": "",
        }

    industry_key = _match_industry(industry)
    if industry_key is not None:
        pair, direction, note = INDUSTRY_PAIR_MAP[industry_key]
        return {
            "pairs": [pair],
            "basis": f"{BASIS_INDUSTRY}:{industry_key}",
            "priors": {pair: direction},
            "notes": {pair: note},
            "note": "",
        }

    return {
        "pairs": [DEFAULT_PAIR],
        "basis": BASIS_DEFAULT,
        "priors": {DEFAULT_PAIR: "neutral"},
        "notes": {DEFAULT_PAIR: "未识别行业，按默认货币对观察"},
        "note": "未识别行业，已回退 USDCNY；建议用 --fx-pairs 显式指定",
    }


# ---------------------------------------------------------------------------
# 序列对齐
# ---------------------------------------------------------------------------
def _to_date_frame(data: Any, value_col: str) -> pd.DataFrame:
    """把多种输入形态统一为 ``date / value`` 两列。

    Args:
        data: DataFrame 或记录序列（每行含 date 与 close）。
        value_col: 统一后的数值列名。

    Returns:
        两列 DataFrame，日期已解析、数值已转 float、非正值已剔除。

    Raises:
        ValueError: 缺少 date/close 列或完全无有效数据。
    """
    frame = data.copy() if isinstance(data, pd.DataFrame) else pd.DataFrame(data)
    if frame.empty:
        raise ValueError("序列为空")
    if "date" not in frame.columns or "close" not in frame.columns:
        raise ValueError("序列必须包含 date 与 close 两列")

    out = frame.loc[:, ["date", "close"]].copy()
    out["date"] = pd.to_datetime(out["date"], errors="coerce", format="mixed")
    out["close"] = pd.to_numeric(out["close"], errors="coerce")
    out = out.dropna(subset=["date", "close"])
    out = out[out["close"] > 0]
    if out.empty:
        raise ValueError("序列无有效数据（日期或收盘价全部非法）")
    return out.rename(columns={"close": value_col})


def align_series(stock_rows: Any, fx_df: Any) -> pd.DataFrame:
    """按交易日对齐个股与汇率序列。

    Args:
        stock_rows: 个股日线（含 date / close）。
        fx_df: 汇率日线（含 date / close）。

    Returns:
        含 ``date / stock_close / fx_close`` 的 DataFrame，按日期升序、去重。

    Raises:
        ValueError: 任一序列为空或缺少必需列。
    """
    stock = _to_date_frame(stock_rows, "stock_close")
    fx = _to_date_frame(fx_df, "fx_close")
    merged = stock.merge(fx, on="date", how="inner")
    merged = (
        merged.sort_values("date")
        .drop_duplicates(subset=["date"], keep="last")
        .reset_index(drop=True)
    )
    return merged


# ---------------------------------------------------------------------------
# 统计计算
# ---------------------------------------------------------------------------
def _ols(y: np.ndarray, x: np.ndarray) -> Dict[str, Optional[float]]:
    """一元最小二乘 ``y = alpha + beta * x``。

    Args:
        y: 因变量数组（个股对数收益）。
        x: 自变量数组（汇率对数收益）。

    Returns:
        含 ``beta / alpha / r2 / t_stat`` 的字典；退化情形返回 None。
    """
    n = int(len(x))
    if n < 2:
        return {"beta": None, "alpha": None, "r2": None, "t_stat": None}

    x_mean = float(np.mean(x))
    y_mean = float(np.mean(y))
    dx = x - x_mean
    dy = y - y_mean
    sxx = float(np.dot(dx, dx))
    if sxx <= 0.0:
        return {"beta": None, "alpha": None, "r2": None, "t_stat": None}

    beta = float(np.dot(dx, dy) / sxx)
    alpha = y_mean - beta * x_mean
    resid = y - (alpha + beta * x)
    ss_res = float(np.dot(resid, resid))
    ss_tot = float(np.dot(dy, dy))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0.0 else None

    t_stat: Optional[float] = None
    dof = n - 2
    if dof > 0:
        sigma2 = ss_res / dof
        se = math.sqrt(sigma2 / sxx) if sigma2 >= 0.0 else None
        if se and se > 0.0:
            t_stat = beta / se

    return {"beta": beta, "alpha": alpha, "r2": r2, "t_stat": t_stat}


def _rolling_corr(y: pd.Series, x: pd.Series, window: int) -> tuple[
    Optional[float], Optional[float]
]:
    """计算滚动相关系数的末值与分位。

    Args:
        y: 个股对数收益序列。
        x: 汇率对数收益序列。
        window: 滚动窗口。

    Returns:
        ``(latest, percentile)``；样本不足时均为 None。
    """
    if len(y) < window:
        return None, None
    series = y.rolling(window=window).corr(x).dropna()
    if series.empty:
        return None, None
    latest = float(series.iloc[-1])
    percentile = float((series <= latest).mean())
    return latest, percentile


def _build_scenarios(
    beta: Optional[float], shocks_pct: Sequence[float]
) -> List[Dict[str, Any]]:
    """按 beta 生成汇率冲击情景表。

    Args:
        beta: 汇率敏感度。
        shocks_pct: 冲击幅度（百分比）。

    Returns:
        每项含 ``shock_pct`` 与 ``implied_return_pct``。
    """
    scenarios: List[Dict[str, Any]] = []
    for shock in shocks_pct:
        implied: Optional[float] = None
        if beta is not None:
            # 对数口径：ln(1 + s)，避免线性近似在较大冲击下失真
            implied = round(beta * math.log1p(shock / 100.0) * 100.0, 4)
        scenarios.append(
            {"shock_pct": float(shock), "implied_return_pct": implied}
        )
    return scenarios


def _clamp_window(window: int, warnings: List[str]) -> int:
    """将回归窗口裁剪到合法区间。

    Args:
        window: 请求窗口。
        warnings: 警告收集列表（原地追加）。

    Returns:
        裁剪后的窗口。
    """
    if window < MIN_WINDOW:
        warnings.append(f"fx_window={window} 小于下限，已裁剪为 {MIN_WINDOW}")
        return MIN_WINDOW
    if window > MAX_WINDOW:
        warnings.append(f"fx_window={window} 超过上限，已裁剪为 {MAX_WINDOW}")
        return MAX_WINDOW
    return window


def _validate_shocks(shocks_pct: Sequence[float]) -> tuple[float, ...]:
    """校验情景冲击幅度。

    Args:
        shocks_pct: 冲击百分比序列。

    Returns:
        规范化后的元组。

    Raises:
        ValueError: 冲击幅度小于等于 -100%。
    """
    values = tuple(float(s) for s in shocks_pct)
    if not values:
        raise ValueError("shocks_pct 不能为空")
    if any(s <= -100.0 for s in values):
        raise ValueError("冲击幅度必须大于 -100%（对数口径要求 1+s > 0）")
    return values


def _summarize(pair_results: Sequence[Mapping[str, Any]]) -> str:
    """生成一句话中文结论。

    Args:
        pair_results: 各货币对的计算结果。

    Returns:
        中文摘要；无有效结果时说明样本不足。
    """
    valid = [
        r for r in pair_results
        if r.get("status") == "ok" and r.get("beta") is not None
    ]
    if not valid:
        return "有效对齐样本不足，未计算汇率敏感度。"

    best = valid[0]
    beta = float(best["beta"])
    r2 = best.get("r2")
    roll = best.get("roll_corr_latest")
    direction = "上行" if beta > 0 else "下行"

    if r2 is None:
        strength = "无法评估"
    elif r2 >= 0.3:
        strength = "较强"
    elif r2 >= 0.1:
        strength = "中等"
    else:
        strength = "较弱"

    parts = [
        f"{best['pair']} 每上行 1%（人民币贬值），该股统计上平均{direction} "
        f"{abs(beta):.2f}%",
        f"解释力 R²={r2:.3f}（{strength}）" if r2 is not None else "解释力无法计算",
    ]
    if roll is not None:
        parts.append(f"近端滚动相关 {roll:.3f}")
    if best.get("regime_flip"):
        parts.append("近端相关方向已与全样本相反，beta 可能失真")
    parts.append("结论为统计敏感度，非因果推断")
    return "；".join(parts) + "。"


# ---------------------------------------------------------------------------
# 对外主入口
# ---------------------------------------------------------------------------
def compute_fx_impact(
    stock_rows: Any,
    fx_series: Mapping[str, Any],
    *,
    window: int = DEFAULT_WINDOW,
    roll_window: int = DEFAULT_ROLL_WINDOW,
    shocks_pct: Sequence[float] = DEFAULT_SHOCKS,
    min_obs: int = DEFAULT_MIN_OBS,
) -> Dict[str, Any]:
    """计算个股对外汇的统计敏感度（纯计算，无网络）。

    Args:
        stock_rows: 个股日线（含 date / close），建议使用前复权收盘价。
        fx_series: 货币对 → 汇率日线 DataFrame（含 date / close）。
        window: 回归窗口（交易日），合法区间 60~400。
        roll_window: 滚动相关窗口（交易日）。
        shocks_pct: 情景冲击百分比序列。
        min_obs: 最小有效样本数，低于该值不输出 beta。

    Returns:
        含 ``window / roll_window / align_start / align_end / n_obs /
        pairs / warnings / summary`` 的字典。

    Raises:
        ValueError: 冲击幅度非法、序列为空或缺少必需列。
    """
    warnings: List[str] = []
    effective_window = _clamp_window(int(window), warnings)
    effective_roll = max(10, min(int(roll_window), effective_window))
    effective_shocks = _validate_shocks(shocks_pct)

    if effective_roll != roll_window:
        warnings.append(
            f"fx_roll={roll_window} 不在 10~{effective_window} 内，"
            f"已调整为 {effective_roll}"
        )

    pair_results: List[Dict[str, Any]] = []
    align_start: Optional[str] = None
    align_end: Optional[str] = None
    primary_obs = 0

    for index, (pair, fx_df) in enumerate(fx_series.items()):
        try:
            aligned = align_series(stock_rows, fx_df)
        except ValueError as exc:
            pair_results.append(
                {
                    "pair": pair,
                    "prior_direction": "unknown",
                    "beta": None,
                    "corr": None,
                    "r2": None,
                    "t_stat": None,
                    "significant": False,
                    "vol_share": None,
                    "roll_corr_latest": None,
                    "roll_corr_percentile": None,
                    "regime_flip": False,
                    "n_obs": 0,
                    "status": "invalid_series",
                    "error": str(exc),
                    "scenarios": _build_scenarios(None, effective_shocks),
                }
            )
            continue

        if index == 0 and not aligned.empty:
            align_start = aligned["date"].iloc[0].strftime("%Y-%m-%d")
            align_end = aligned["date"].iloc[-1].strftime("%Y-%m-%d")

        # 取最近 window+1 个价格点，得到至多 window 个收益观测
        sample = aligned.tail(effective_window + 1).copy()
        sample["r_stock"] = np.log(sample["stock_close"]).diff()
        sample["r_fx"] = np.log(sample["fx_close"]).diff()
        sample = sample.replace([np.inf, -np.inf], np.nan).dropna(
            subset=["r_stock", "r_fx"]
        )
        n_obs = int(len(sample))

        if index == 0:
            primary_obs = n_obs

        if n_obs < max(2, int(min_obs)):
            pair_results.append(
                {
                    "pair": pair,
                    "prior_direction": "unknown",
                    "beta": None,
                    "corr": None,
                    "r2": None,
                    "t_stat": None,
                    "significant": False,
                    "vol_share": None,
                    "roll_corr_latest": None,
                    "roll_corr_percentile": None,
                    "regime_flip": False,
                    "n_obs": n_obs,
                    "status": "insufficient_data",
                    "scenarios": _build_scenarios(None, effective_shocks),
                }
            )
            warnings.append(
                f"{pair}: 有效样本 {n_obs} < 最小样本 {min_obs}，未计算 beta"
            )
            continue

        y = sample["r_stock"].to_numpy(dtype=float)
        x = sample["r_fx"].to_numpy(dtype=float)
        stats = _ols(y, x)

        std_y = float(np.std(y, ddof=1))
        std_x = float(np.std(x, ddof=1))
        corr = (
            float(np.corrcoef(x, y)[0, 1])
            if std_x > 0.0 and std_y > 0.0
            else None
        )

        roll_latest, roll_pct = _rolling_corr(
            sample["r_stock"], sample["r_fx"], effective_roll
        )

        beta = stats["beta"]
        t_stat = stats["t_stat"]
        vol_share = (
            round(abs(beta) * std_x / std_y, 4)
            if beta is not None and std_y > 0.0
            else None
        )
        regime_flip = bool(
            beta is not None
            and roll_latest is not None
            and beta != 0.0
            and beta * roll_latest < 0.0
        )

        # 极端收益占比提示（不做截尾，避免掩盖真实跳空）
        extreme_ratio = float(np.mean(np.abs(y) > 0.10))
        if extreme_ratio > 0.05:
            warnings.append(
                f"{pair}: 单日涨跌超过 10% 的样本占比 {extreme_ratio:.1%}，"
                "beta 可能受跳空影响"
            )

        pair_results.append(
            {
                "pair": pair,
                "prior_direction": "unknown",
                "beta": round(float(beta), 6) if beta is not None else None,
                "corr": round(corr, 6) if corr is not None else None,
                "r2": round(float(stats["r2"]), 6)
                if stats["r2"] is not None
                else None,
                "t_stat": round(float(t_stat), 4) if t_stat is not None else None,
                "significant": bool(
                    t_stat is not None and abs(t_stat) > T_CRITICAL
                ),
                "vol_share": vol_share,
                "roll_corr_latest": round(roll_latest, 6)
                if roll_latest is not None
                else None,
                "roll_corr_percentile": round(roll_pct, 4)
                if roll_pct is not None
                else None,
                "regime_flip": regime_flip,
                "n_obs": n_obs,
                "status": "ok",
                "scenarios": _build_scenarios(beta, effective_shocks),
            }
        )

    if not pair_results:
        raise ValueError("fx_series 不能为空")

    return {
        "window": effective_window,
        "roll_window": effective_roll,
        "align_start": align_start,
        "align_end": align_end,
        "n_obs": primary_obs,
        "pairs": pair_results,
        "warnings": warnings,
        "summary": _summarize(pair_results),
    }