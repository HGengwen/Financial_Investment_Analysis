# -*- coding: utf-8 -*-
import akshare as ak
import pandas as pd
pd.set_option("display.width", 260)
pd.set_option("display.max_rows", 200)

fa = ak.stock_financial_abstract(symbol="603259")
print("ROWS:")
print(fa[["选项", "指标"]].to_string())
print()
# print key rows for recent periods
cols = ["指标", "20260930", "20260630", "20251231", "20250930", "20241231", "20231231"]
for ind in ["归母净利润", "营业总收入", "扣非净利润", "非经常性损益", "经营现金流量净额"]:
    sub = fa[fa["指标"] == ind]
    if len(sub):
        print(sub[cols].to_string(index=False))
    else:
        print("MISSING", ind)

print()
fc = pd.read_csv("tmp_forecast.csv", dtype={"代码": str})
codes = ["603259", "300759", "300347", "002821", "300363", "603456", "688131"]
print(fc[fc["代码"].isin(codes)].to_string())
