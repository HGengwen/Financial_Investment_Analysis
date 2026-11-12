# -*- coding: utf-8 -*-
import akshare as ak
import pandas as pd
pd.set_option("display.width", 220)

def tryit(name, fn, n=3):
    try:
        df = fn()
        print("=== OK", name, type(df))
        if isinstance(df, pd.DataFrame):
            print(df.head(n).to_string())
            print("shape", df.shape, "cols", list(df.columns)[:30])
        else:
            print(str(df)[:1000])
    except Exception as e:
        print("=== FAIL", name, repr(e)[:300])

tryit("hk_valuation_baidu", lambda: ak.stock_hk_valuation_baidu(symbol="02269", indicator="市盈率(TTM)", period="近五年"))
tryit("financial_abstract", lambda: ak.stock_financial_abstract(symbol="603259"))
tryit("hk_fin_indicator", lambda: ak.stock_hk_financial_indicator_em(symbol="02269"))
