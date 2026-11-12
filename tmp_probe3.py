# -*- coding: utf-8 -*-
import akshare as ak
import pandas as pd
pd.set_option("display.width", 200)

def tryit(name, fn, n=3):
    try:
        df = fn()
        print("=== OK", name, type(df))
        if isinstance(df, pd.DataFrame):
            print(df.head(n).to_string())
            print("shape", df.shape, "cols", list(df.columns))
        else:
            print(df)
    except Exception as e:
        print("=== FAIL", name, repr(e)[:300])

tryit("baidu_ps2", lambda: ak.stock_zh_valuation_baidu(symbol="603259", indicator="市销率", period="近五年"))
tryit("profit_forecast", lambda: ak.stock_profit_forecast_em(), 3)
tryit("hk_spot", lambda: ak.stock_hk_spot_em(), 3)
