# -*- coding: utf-8 -*-
import akshare as ak
import pandas as pd

def tryit(name, fn, n=5):
    try:
        df = fn()
        print("=== OK", name, type(df))
        if isinstance(df, pd.DataFrame):
            print(df.head(n).to_string())
            print(df.tail(n).to_string())
            print("shape", df.shape, "cols", list(df.columns))
        else:
            print(df)
    except Exception as e:
        print("=== FAIL", name, repr(e)[:300])

tryit("baidu_pb", lambda: ak.stock_zh_valuation_baidu(symbol="603259", indicator="市净率", period="近五年"))
tryit("baidu_ps", lambda: ak.stock_zh_valuation_baidu(symbol="603259", indicator="市销率(TTM)", period="近五年"))
tryit("baidu_mv", lambda: ak.stock_zh_valuation_baidu(symbol="603259", indicator="总市值", period="近五年"))
tryit("spot_em", lambda: ak.stock_zh_a_spot_em(), 3)
