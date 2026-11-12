# -*- coding: utf-8 -*-
import akshare as ak
import pandas as pd
pd.set_option("display.width", 250)

def tryit(name, fn, n=6):
    try:
        df = fn()
        print("=== OK", name, type(df))
        if isinstance(df, pd.DataFrame):
            print(df.head(n).to_string())
            print("shape", df.shape, list(df.columns))
        else:
            print(str(df)[:800])
    except Exception as e:
        print("=== FAIL", name, repr(e)[:300])

tryit("hk_forecast_et", lambda: ak.stock_hk_profit_forecast_et(symbol="02269"))
tryit("hk_val_comp", lambda: ak.stock_hk_valuation_comparison_em(symbol="02269"))
