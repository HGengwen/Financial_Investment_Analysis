# 外汇汇率影响分析（--fx-impact）

> 适用市场：**A 股（一期）**。港股/美股二期上线。
> 单一事实源：本文件定义口径、触发条件与解读规范，各技能只引用、不复制。

---

## 1. 何时使用

### 强触发（必算，满足任一）

1. 行业属：有色金属（含工业金属/贵金属/小金属/能源金属）、石油石化、电子（含半导体/消费电子）、家用电器、电力设备（含光伏/电池）、机械设备、汽车、轻工制造、纺织服饰、交通运输（航空机场/航运港口）、房地产（含房地产开发）、建筑装饰；
2. 海外收入占比 ≥ 20%（年报口径）；
3. 外币有息负债 / 总资产 ≥ 10%；
4. 股价单日涨跌 ≥ 3%，且当日 `USDCNY` 变动 ≥ 0.5%（异动归因场景）。

### 弱触发（可选）

其余行业，仅在**组合层汇率敞口检查**或**股价异动归因**时计算，不进入常规打分。

### 禁用

- 未上市公司（无连续行情）；
- 上市不足 60 个交易日或长期停牌；
- 港美股（一期未上线 `--fx-impact`）。

---

## 2. 命令

```bash
# 最简：按"代码白名单 → 行业先验 → 默认 USDCNY"自动映射
python tools/a_share/stock_quote.py --code 601899 --fx-impact

# 手动指定货币对（优先级最高）
python tools/a_share/stock_quote.py --code 601899 --fx-impact --fx-pairs USDCNY,USDJPY

# 调整回归窗口与滚动窗口（交易日）
python tools/a_share/stock_quote.py --code 601899 --fx-impact --fx-window 120 --fx-roll 60

# 自定义情景冲击（百分比）
python tools/a_share/stock_quote.py --code 601899 --fx-impact --fx-shock -5,-3,3,5

# 关闭自动映射（必须同时给 --fx-pairs）
python tools/a_share/stock_quote.py --code 601899 --fx-impact --fx-no-auto-map --fx-pairs USDCNY
```

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--fx-impact` | 关闭 | 开关，需配合 `--code` |
| `--fx-pairs` | 自动 | 逗号分隔，须在 `fx_rate.SYMBOL_MAP` 内 |
| `--fx-window` | `120` | 回归窗口（交易日），合法 60~400，越界裁剪并告警 |
| `--fx-roll` | `60` | 滚动相关窗口（交易日） |
| `--fx-shock` | `-5,-3,3,5` | 情景冲击百分比，必须 > -100 |
| `--fx-no-auto-map` | `False` | 关闭行业自动映射 |

---

## 3. 输出字段

| 字段 | 含义 |
| --- | --- |
| `exposure_basis` | 敞口解析来源：`manual` / `code` / `industry:<名称>` / `default` |
| `quote_currency` | 个股计价货币，一期固定 `CNY` |
| `note` | 敞口解析说明（行业映射依据、先验提示、降级提示） |
| `pairs[].pair` | 货币对（如 `USDCNY`） |
| `pairs[].prior_direction` | 先验方向，仅用于解读，**不参与计算** |
| `pairs[].beta` | 汇率每上行 1%，股票统计上平均变动（%） |
| `pairs[].corr` | Pearson 相关系数 |
| `pairs[].r2` | 汇率对股价波动的解释力 |
| `pairs[].t_stat` / `significant` | t 统计量与近似显著性（`\|t\| > 1.96`） |
| `pairs[].vol_share` | 汇率波动贡献度 `\|β\|·σ_fx / σ_stock` |
| `pairs[].roll_corr_latest` | 近端滚动相关系数 |
| `pairs[].roll_corr_percentile` | 近端值在历史滚动相关中的分位 |
| `pairs[].regime_flip` | 近端相关方向与全样本 beta 相反 |
| `pairs[].status` | `ok` / `insufficient_data`（对齐样本 < 60）/ `invalid_series`（序列为空或无效） |
| `pairs[].scenarios` | 冲击 → 隐含股价变动（对数口径） |
| `window` / `roll_window` | 实际生效的回归窗口与滚动窗口（交易日） |
| `align_start` / `align_end` | 个股与汇率对齐后的起止日期 |
| `n_obs` | 有效对齐样本数 |
| `warnings` | 样本不足、极端收益、取数失败等提示 |
| `summary` | 一句话中文结论 |

---

## 4. 解读规范

1. **符号**：货币对按"1 单位外币兑人民币"报价。`USDCNY` 上行 = 人民币贬值。
   - `beta > 0`：人民币贬值时股价统计上上行（出口链 / 美元计价商品）；
   - `beta < 0`：人民币贬值时股价统计上下行（美元负债 / 进口成本）。
2. **先验不覆盖实测**：`prior_direction` 只是行业常识，结论一律以 `beta` 符号为准；二者冲突时在报告中说明冲突原因。
3. **先看 R²**：`R² < 0.1` 时汇率解释力很弱，不得把 beta 写成"主要驱动"；`R² ≥ 0.3` 才可称为"较强解释力"。
4. **看 `regime_flip`**：为 `true` 说明近端关系已反转，全样本 beta 可能失真，报告中必须提示。
5. **情景表是敏感度**：`implied_return_pct = beta × ln(1 + shock)`，不是预测值，不得写成"汇率贬值 3% 将导致股价上涨 X%"的确定性表述。
6. **共线性提示**：商品股（如紫金矿业）的汇率与金铜价格同受美元驱动，单因子 beta 可能高估；必要时结合商品价格另行分析。

---

## 5. 数据与降级

- 个股：前复权日线，东财 → 腾讯 → 新浪依次回退；
- 汇率：`fx_rate.fetch_rate_series()`，Akshare 优先、yfinance 回退；
- 汇率长序列上限由 `.env` 的 `FX_IMPACT_MAX_RECORDS`（默认 400）控制，**不影响** `fx_rate.py --code` 的 10/50 条快照口径；
- 取数失败时返回 `success=false` 并附 `fallback_cmd`，**不得伪造数据**；
- 对齐后样本 < 60 时该货币对返回 `insufficient_data`。

---

## 6. 相关文件

- 计算核心：`tools/common/fx_impact.py`（纯计算、可离线单测）
- 汇率取数：`tools/common/fx_rate.py`
- 命令行入口：`tools/a_share/stock_quote.py`
- 单测：`tests/common/test_fx_impact.py`、`tests/common/test_fx_rate_series.py`

---

## 版本信息

- **版本**：1.1.0（自本版起纳入版本登记）
- **最近更新**：2026-11-09（补输出字段表 `quote_currency` / `note` / `status` / 窗口与对齐区间；技能引用块补齐港美股禁用与异动触发边界）
- **维护状态**：活跃维护
