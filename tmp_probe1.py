# -*- coding: utf-8 -*-
import akshare as ak
import pandas as pd

def tryit(name, fn):
    try:
        df = fn()
        print("=== OK", name, type(df))
        if isinstance(df, pd.DataFrame):
            print(df.head(10).to_string())
            print("shape", df.shape)
        else:
            print(df)
    except Exception as e:
        print("=== FAIL", name, repr(e)[:300])

tryit("individual_info_em", lambda: ak.stock_individual_info_em(symbol="603259"))
tryit("a_indicator_lg", lambda: ak.stock_a_indicator_lg(symbol="603259"))
tryit("valuation_baidu_pe", lambda: ak.stock_zh_valuation_baidu(symbol="603259", indicator="市盈率(TTM)", period="近五年"))
