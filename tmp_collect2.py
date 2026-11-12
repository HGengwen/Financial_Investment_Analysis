# -*- coding: utf-8 -*-
import akshare as ak
import pandas as pd, json

codes = ["603259", "300759", "300347", "002821", "300363", "603456", "688131"]
spot = ak.stock_zh_a_spot_em()
sub = spot[spot["代码"].isin(codes)][["代码", "名称", "最新价", "昨收", "市盈率-动态", "市净率", "总市值"]]
sub.to_csv("tmp_spot.csv", index=False, encoding="utf-8-sig")
print(sub.to_string(index=False))

rows = []
for c in codes:
    try:
        fa = ak.stock_financial_abstract(symbol=c)
        def get(ind, col):
            s = fa[fa["指标"] == ind]
            if not len(s):
                return None
            v = s.iloc[0][col]
            try:
                return float(v)
            except Exception:
                return None
        d = {"code": c}
        for ind, key in [("营业总收入", "rev"), ("归母净利润", "np"), ("扣非净利润", "npd")]:
            d[key + "_26q3"] = get(ind, "20260930")
            d[key + "_25fy"] = get(ind, "20251231")
            d[key + "_25q3"] = get(ind, "20250930")
        if None not in (d["rev_26q3"], d["rev_25fy"], d["rev_25q3"]):
            d["rev_ttm"] = d["rev_26q3"] + d["rev_25fy"] - d["rev_25q3"]
        if None not in (d["np_26q3"], d["np_25fy"], d["np_25q3"]):
            d["np_ttm"] = d["np_26q3"] + d["np_25fy"] - d["np_25q3"]
        if None not in (d["npd_26q3"], d["npd_25fy"], d["npd_25q3"]):
            d["npd_ttm"] = d["npd_26q3"] + d["npd_25fy"] - d["npd_25q3"]
        rows.append(d)
    except Exception as e:
        rows.append({"code": c, "err": repr(e)[:200]})

df = pd.DataFrame(rows)
df.to_csv("tmp_ttm.csv", index=False, encoding="utf-8-sig")
print(df.to_string(index=False))
