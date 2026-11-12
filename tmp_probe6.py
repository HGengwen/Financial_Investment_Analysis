# -*- coding: utf-8 -*-
import akshare as ak
print([x for x in dir(ak) if "forecast" in x.lower() or "profit" in x.lower()])
print([x for x in dir(ak) if "hk" in x.lower() and ("indicator" in x.lower() or "valuation" in x.lower())])
