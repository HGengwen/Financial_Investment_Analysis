# -*- coding: utf-8 -*-
import akshare as ak
import pandas as pd
pd.set_option("display.width", 250)

for ind in ["报告期", "年度"]:
    try:
        df = ak.stock_financial_hk_report_em(stock="02269", symbol="利润表", indicator=ind)
        print("=== OK", ind, df.shape, list(df.columns)[:12])
        print(df.head(12).to_string())
    except Exception as e:
        print("=== FAIL", ind, repr(e)[:300])
