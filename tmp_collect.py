# -*- coding: utf-8 -*-
import akshare as ak
import pandas as pd, json, time

codes = {
    "603259": "药明康德",
    "300759": "康龙化成",
    "300347": "泰格医药",
    "002821": "凯莱英",
    "300363": "博腾股份",
    "603456": "九洲药业",
    "688131": "皓元医药",
}

out = {}

# profit forecast table once
fc = ak.stock_profit_forecast_em()
fc.to_csv("tmp_forecast.csv", index=False, encoding="utf-8-sig")
print("forecast rows", len(fc))

for code, name in codes.items():
    rec = {"code": code, "name": name}
    try:
        pe = ak.stock_zh_valuation_baidu(symbol=code, indicator="市盈率(TTM)", period="近五年")
        pe.to_csv(f"tmp_pe_{code}.csv", index=False, encoding="utf-8-sig")
        rec["pe_last"] = (str(pe.iloc[-1, 0]), float(pe.iloc[-1, 1]))
        rec["pe_n"] = len(pe)
    except Exception as e:
        rec["pe_err"] = repr(e)[:200]
    try:
        pb = ak.stock_zh_valuation_baidu(symbol=code, indicator="市净率", period="近五年")
        pb.to_csv(f"tmp_pb_{code}.csv", index=False, encoding="utf-8-sig")
        rec["pb_last"] = (str(pb.iloc[-1, 0]), float(pb.iloc[-1, 1]))
    except Exception as e:
        rec["pb_err"] = repr(e)[:200]
    try:
        mv = ak.stock_zh_valuation_baidu(symbol=code, indicator="总市值", period="近五年")
        mv.to_csv(f"tmp_mv_{code}.csv", index=False, encoding="utf-8-sig")
        rec["mv_last"] = (str(mv.iloc[-1, 0]), float(mv.iloc[-1, 1]))
    except Exception as e:
        rec["mv_err"] = repr(e)[:200]
    try:
        h = ak.stock_zh_a_hist(symbol=code, period="daily", start_date="20261015", end_date="20261111", adjust="")
        rec["close_1111"] = float(h.iloc[-1]["收盘"]) if len(h) else None
        rec["close_date"] = str(h.iloc[-1]["日期"]) if len(h) else None
        rec["chg"] = float(h.iloc[-1]["涨跌幅"]) if len(h) else None
    except Exception as e:
        rec["hist_err"] = repr(e)[:200]
    out[code] = rec
    print(json.dumps(rec, ensure_ascii=False))

# HK 02269
rec = {"code": "02269", "name": "药明生物"}
try:
    pe = ak.stock_hk_valuation_baidu(symbol="02269", indicator="市盈率(TTM)", period="近五年")
    pe.to_csv("tmp_pe_02269.csv", index=False, encoding="utf-8-sig")
    rec["pe_last"] = (str(pe.iloc[-1, 0]), float(pe.iloc[-1, 1]))
    rec["pe_n"] = len(pe)
except Exception as e:
    rec["pe_err"] = repr(e)[:200]
try:
    mv = ak.stock_hk_valuation_baidu(symbol="02269", indicator="总市值", period="近五年")
    mv.to_csv("tmp_mv_02269.csv", index=False, encoding="utf-8-sig")
    rec["mv_last"] = (str(mv.iloc[-1, 0]), float(mv.iloc[-1, 1]))
except Exception as e:
    rec["mv_err"] = repr(e)[:200]
try:
    q = ak.stock_hk_hist(symbol="02269", period="daily", start_date="20261015", end_date="20261111", adjust="")
    rec["close_1111"] = float(q.iloc[-1]["收盘"]) if len(q) else None
    rec["close_date"] = str(q.iloc[-1]["日期"]) if len(q) else None
except Exception as e:
    rec["hist_err"] = repr(e)[:200]
try:
    ind = ak.stock_hk_financial_indicator_em(symbol="02269")
    ind.to_csv("tmp_hkind_02269.csv", index=False, encoding="utf-8-sig")
    rec["hk_ind"] = {k: (None if pd.isna(v) else (float(v) if isinstance(v, (int, float)) else str(v))) for k, v in ind.iloc[0].items()}
except Exception as e:
    rec["ind_err"] = repr(e)[:200]

out["02269"] = rec
print(json.dumps(rec, ensure_ascii=False))

with open("tmp_val.json", "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)
print("DONE")
