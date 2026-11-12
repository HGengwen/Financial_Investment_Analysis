# -*- coding: utf-8 -*-
import akshare as ak
import pandas as pd, numpy as np, json

res = {}

# ---------- 1. A-share valuation panel ----------
ttm = pd.read_csv("tmp_ttm.csv", dtype={"code": str}).set_index("code")
spot = pd.read_csv("tmp_spot.csv", dtype={"代码": str}).set_index("代码")

codes = ["603259", "300759", "300347", "002821", "300363", "603456", "688131"]
fc = pd.read_csv("tmp_forecast.csv", dtype={"代码": str}).set_index("代码")

panel = []
for c in codes:
    pe = pd.read_csv(f"tmp_pe_{c}.csv")
    pb = pd.read_csv(f"tmp_pb_{c}.csv")
    mv = pd.read_csv(f"tmp_mv_{c}.csv")
    price = float(spot.loc[c, "昨收"])
    mcap = float(mv.iloc[-1]["value"])
    rev = float(ttm.loc[c, "rev_ttm"]) / 1e8
    np_ttm = float(ttm.loc[c, "np_ttm"]) / 1e8
    npd_ttm = float(ttm.loc[c, "npd_ttm"]) / 1e8
    pe_ttm = float(pe.iloc[-1]["value"])
    pb_v = float(pb.iloc[-1]["value"])
    eps26 = float(fc.loc[c, "2026预测每股收益"])
    panel.append(dict(
        code=c, price=price, mcap=mcap, pe_ttm=pe_ttm, pb=pb_v,
        ps_ttm=mcap / rev, rev_ttm=rev, np_ttm=np_ttm, npd_ttm=npd_ttm,
        pe_ttm_deducted=mcap / npd_ttm if npd_ttm > 0 else None,
        eps26=eps26, pe26=price / eps26 if eps26 > 0 else None,
        pe_date=str(pe.iloc[-1]["date"]), mv_date=str(mv.iloc[-1]["date"]),
    ))

df = pd.DataFrame(panel)
print(df.to_string(index=False))
res["panel"] = df.to_dict(orient="records")

pos = df[df["pe_ttm"] > 0]["pe_ttm"]
res["cxy_median_pe"] = float(pos.median())
res["cxy_median_pe_list"] = pos.tolist()
res["wm_pe"] = float(df.loc[df.code == "603259", "pe_ttm"].iloc[0])
res["wm_discount_vs_median"] = (res["wm_pe"] / res["cxy_median_pe"] - 1) * 100

# ---------- 2. E: historical percentiles for 603259 ----------
def pct_stats(series_date, series_val, start):
    d = pd.to_datetime(series_date)
    m = d >= pd.Timestamp(start)
    v = np.array(series_val)[m]
    v = v[~np.isnan(v)]
    cur = float(np.array(series_val)[-1])
    return dict(cur=cur, pct=float((v <= cur).mean() * 100), n=int(len(v)),
                pmin=float(v.min()), pmax=float(v.max()), median=float(np.median(v)))

pe = pd.read_csv("tmp_pe_603259.csv")
pb = pd.read_csv("tmp_pb_603259.csv")
mv = pd.read_csv("tmp_mv_603259.csv")

res["E_pe_5y"] = pct_stats(pe["date"], pe["value"], "2021-11-12")
res["E_pe_3y"] = pct_stats(pe["date"], pe["value"], "2023-11-12")
res["E_pb_5y"] = pct_stats(pb["date"], pb["value"], "2021-11-12")
res["E_pb_3y"] = pct_stats(pb["date"], pb["value"], "2023-11-12")

# ---- PS history: MV / TTM revenue (step per report) ----
fa = ak.stock_financial_abstract(symbol="603259")
cols = [c for c in fa.columns if c.isdigit() and len(c) == 8]
revrow = fa[fa["指标"] == "营业总收入"].iloc[0]
revmap = {}
for c in cols:
    try:
        revmap[c] = float(revrow[c]) / 1e8
    except Exception:
        pass
periods = sorted(revmap)
def ttm_rev(p):
    y, md = int(p[:4]), p[4:]
    if md == "1231":
        return revmap[p]
    prev_fy = f"{y-1}1231"
    prev_same = f"{y-1}{md}"
    if prev_fy in revmap and prev_same in revmap:
        return revmap[p] + revmap[prev_fy] - revmap[prev_same]
    return None
def pub_date(p):
    y, md = int(p[:4]), p[4:]
    if md == "0331": return pd.Timestamp(f"{y}-04-30")
    if md == "0630": return pd.Timestamp(f"{y}-08-31")
    if md == "0930": return pd.Timestamp(f"{y}-10-31")
    if md == "1231": return pd.Timestamp(f"{y+1}-04-30")
    return None
ttm_pts = [(pub_date(p), ttm_rev(p)) for p in periods if ttm_rev(p)]
ttm_pts = sorted([x for x in ttm_pts if x[0] is not None])

def ttm_at(dt):
    val = None
    for d, v in ttm_pts:
        if d <= dt:
            val = v
    return val

dts = pd.to_datetime(mv["date"])
ps_vals = []
for dt, m in zip(dts, mv["value"]):
    tv = ttm_at(dt)
    ps_vals.append(m / tv if tv else np.nan)
res["E_ps_5y"] = pct_stats(mv["date"], ps_vals, "2021-11-12")
res["E_ps_3y"] = pct_stats(mv["date"], ps_vals, "2023-11-12")
res["E_ps_cur"] = ps_vals[-1]
res["E_rev_ttm"] = ttm_rev("20260930")

# ---------- 3. HK 02269 ----------
hk_spot = ak.stock_hk_spot_em()
row = hk_spot[hk_spot["代码"] == "02269"]
hk_price = float(row.iloc[0]["昨收"])
hk_ind = pd.read_csv("tmp_hkind_02269.csv")
mcap_hkd = float(hk_ind.iloc[0]["总市值(港元)"]) / 1e8

# TTM revenue
inc = ak.stock_financial_hk_report_em(stock="02269", symbol="利润表", indicator="报告期")
def rev_of(date):
    s = inc[(inc["REPORT_DATE"].astype(str).str[:10] == date) & (inc["STD_ITEM_NAME"] == "营业额")]
    return float(s.iloc[0]["AMOUNT"]) / 1e8 if len(s) else None
r26h1 = rev_of("2026-06-30")
r25h1 = rev_of("2025-06-30")
r25fy = rev_of("2025-12-31")
rev_ttm_hk = r26h1 + r25fy - r25h1 if all([r26h1, r25h1, r25fy]) else None

fx = 0.8507
fhk = ak.stock_hk_profit_forecast_et(symbol="02269")
f26 = fhk[fhk["财政年度"].astype(str) == "2026"]
eps_cents = pd.to_numeric(f26["每股盈利"], errors="coerce").dropna()
np_mn = pd.to_numeric(f26["纯利/亏损"], errors="coerce").dropna()
res["hk"] = dict(
    price=hk_price, mcap_hkd=mcap_hkd, pe_ttm=float(pd.read_csv("tmp_pe_02269.csv").iloc[-1]["value"]),
    pb=float(hk_ind.iloc[0]["市净率"]), rev_ttm=rev_ttm_hk,
    rev_ttm_cny=rev_ttm_hk * fx if rev_ttm_hk else None,
    ps_ttm=(mcap_hkd * fx / rev_ttm_hk) if rev_ttm_hk else None,
    eps26_med=float(eps_cents.median()) / 100, eps26_n=int(len(eps_cents)),
    np26_med=float(np_mn.median()), pe26=hk_price / (float(eps_cents.median()) / 100),
    target_med=float(pd.to_numeric(f26["目标价"], errors="coerce").median()),
    r26h1=r26h1, r25h1=r25h1, r25fy=r25fy,
)

print()
print(json.dumps({k: v for k, v in res.items() if not k.startswith("panel")}, ensure_ascii=False, indent=1))
with open("tmp_calc.json", "w", encoding="utf-8") as f:
    json.dump(res, f, ensure_ascii=False, indent=1, default=float)
