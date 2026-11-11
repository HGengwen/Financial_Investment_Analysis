---
name: a-share-data
description: "A股数据获取工具：提供A股股票信息查询、财务指标、行情数据、质量筛选、股权结构与财报PDF下载等工具的使用规范。"
disable-model-invocation: true
---

# A股数据获取工具

数据源：东方财富、新浪财经、巨潮资讯

---

## Python 环境

- **Python 路径**：`F:/Anaconda3/envs/Python_3_12_3/python.exe`
- **工作目录基准**：`F:/Financial_Investment_Analysis/`

---

## 工具清单

| 工具 | 功能 | 命令示例 |
|------|------|---------|
| `tools/a_share/stock_info.py` | A股信息查询 | `python tools/a_share/stock_info.py --search {公司名}` |
| `tools/a_share/stock_financial.py` | A股财务指标（ROE、毛利率等，支持报表科目与 EBIT） | `python tools/a_share/stock_financial.py --code {股票代码}` |
| `tools/a_share/stock_quote.py` | A股行情数据（含 `--realtime` 实时快照） | `python tools/a_share/stock_quote.py --realtime {股票代码}` |
| `tools/a_share/stock_screen.py` | 质量筛选7条指标 | `python tools/a_share/stock_screen.py --code {股票代码}` |
| `tools/a_share/stock_equity.py` | 股权结构、分红历史与财报PDF下载 | `python tools/a_share/stock_equity.py --code {股票代码}` |

---

## 实时快照（news-pulse / mid-news-pulse 实时取价）

```bash
# 新浪全市场快照，返回当日实时「最新价 / 涨跌幅 / 开高低 / 成交额」（A股盘中实时，拉取约 15 秒）
python tools/a_share/stock_quote.py --realtime {代码}

# 也支持 --realtime --code {代码} 写法
```

---

## 高级财务科目（mid-trend-tech-screen 阶段二）

```bash
# 暴露资产负债表/营运指标/员工数等高级科目
python tools/a_share/stock_financial.py --code {代码} --advanced 合同负债,存货,研发费用,员工总数
```

可用科目：合同负债、存货、开发支出、无形资产、应付账款、应付票据及应付账款、预付款项、研发费用、营业成本、支付给职工现金、购建固定资产现金、存货周转天数、应收账款周转天数、应付账款周转天数、员工总数。**无直接接口的科目（员工数/应付账款周转天数等）统一标注缺口，不静默使用错误数据**。

### `--indicator` 报表科目与 EBIT（ROIC / WACC 投入资本口径）

```bash
# 三大报表原始科目 + EBIT（摘要接口 stock_financial_abstract 不含，自动回退报表缓存）
python tools/a_share/stock_financial.py --code {代码} --indicator 资产总计,负债合计,所有者权益合计,货币资金,EBIT,所得税费用,利息费用
```

- 财务摘要接口只含约 80 个衍生指标，**不含报表原始科目**；`--indicator` 在摘要匹配失败后自动回退 `a_stock_cache` 的资产负债表 / 利润表科目（`资产总计`、`负债合计`、`所有者权益合计`、`货币资金`、`营业利润`、`利润总额`、`所得税费用`、`利息费用`）。
- `EBIT` 为计算项：**EBIT = 利润总额 + 利息费用**（逐期计算；利息费用缺失的期次跳过，不补零猜测）。
- 输出仍为 `data.indicators.{指标名}.{报告期}`，与其他指标同构，可直接喂给 `financial_rigor.py roic`。

---

## 动量与技术面（mid-trend-tech-screen 阶段三）

```bash
# 计算 250日 SMR 相对强度（同板块百分位）、RSI(50)、MA50/MA200、量能、ATR(14)
python tools/a_share/stock_quote.py --code {代码} --momentum

# 自动获取申万一级行业成分做 SMR 截面排名
python tools/a_share/stock_quote.py --code {代码} --momentum --auto-peers
```

申万一级行业映射（`sw_index_first_info` + `index_component_sw`）一次性构建全市场"代码→行业"映射并缓存至 `data/a_share/sector/sw_industry_map.json`（覆盖 5000+ 只，远优于东财行业缓存的当季披露口径）。成分 250 日涨幅距 `stock_zh_a_daily`（新浪）优先、`stock_zh_a_hist`（东财）回退批量。

动量输出中的 `atr14` 为 Wilder 口径 ATR(14)（2 位小数），供 GARP 框架高波动科技股动态跟踪止损使用；该字段由 `tools/common/momentum.py` 的 `atr()` 计算。

## 汇率影响分析（--fx-impact）

```bash
# 自动映射（代码白名单 → 行业先验 → 默认 USDCNY）
python tools/a_share/stock_quote.py --code {代码} --fx-impact

# 手动指定货币对 / 窗口 / 情景
python tools/a_share/stock_quote.py --code {代码} --fx-impact --fx-pairs USDCNY,USDJPY --fx-window 120 --fx-shock -5,-3,3,5
```

输出 `beta / corr / r2 / t_stat / vol_share / roll_corr_latest / regime_flip / scenarios / summary`。

- 触发条件、字段口径、解读纪律与禁用场景：见 [fx-impact.md](./fx-impact.md)（单一事实源，勿在本文件复述）；
- 一期仅 A 股；港股/美股二期；
- 汇率长序列走 `fx_rate.fetch_rate_series()`，上限由 `.env` 的 `FX_IMPACT_MAX_RECORDS`（默认 400）控制，不影响快照口径 10/50 条。

## 完整画像（mid-trend-tech-screen 阶段三）

```bash
# 输出总市值/流通市值 + 机构覆盖度/研报数
python tools/a_share/stock_info.py --code {代码} --profile
```

- 总市值：百度 `stock_zh_valuation_baidu`（主源）；流通市值：东财 `stock_individual_info_em`（东财不稳时置 None 并标缺口）
- 机构覆盖：东财 `stock_research_report_em`，含研报总数/去重机构/最新日期/近一月研报数

---

## 分红历史（income-investment / garp-management 分红持久性口径）

```bash
# 最近 8 期分红记录 + 连续分红年数 + 近 3 年支付率 + 最新股息率
python tools/a_share/stock_equity.py --code {代码} --dividend
```

输出 `data` 含 `records`（报告期/方案进度/每股派息/股息率/每股收益/股利支付率/除权除息日）、`continuous_dividend_years`（从最近年报期向前连续有现金分红的年数）、`payout_ratio_3y`（近 3 个年报期平均支付率，%）、`latest_dividend_yield`（**最近一条有股息率的记录**，跳过预披露等空值行）。

- 数据源：东方财富 `stock_fhps_detail_em`（每 10 股派息口径已折算为每股派息）；
- 预披露方案（尚无每股派息/股息率）保留在 `records` 中，但不参与最新股息率取值。

---

## 财报PDF下载

```bash
# 下载年报/半年报/季报（从巨潮资讯网）
python tools/a_share/stock_equity.py --code {股票代码} --download-report

# 下载的文件默认保存在 ./cninfo_reports/ 目录
# 文件命名：{股票代码}_{年份}年报.pdf，如 601899_2025年报.pdf
```

下载后的 PDF 提取流程详见 [PDF文档提取技能](./pdf-extraction.md)。

---

## 相关技能

- [港股数据获取](./hk-share-data.md)
- [财务计算与验证](./financial-calc.md)
- [公共工具索引](./common-tools-guide.md)

---

## 版本信息

- **版本**：1.3.0（v1.3 新增 `stock_financial --indicator` 报表科目回退与 EBIT 计算口径、`stock_equity --dividend` 分红历史能力登记）
- **创建日期**：2026-07-31
- **最近更新**：2026-11-09（补登 `--indicator` 报表科目/EBIT 与 `--dividend` 分红历史）