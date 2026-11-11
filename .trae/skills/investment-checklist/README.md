# 投资检查清单 (Investment Checklist)

巴菲特价值投资买入前 Checklist：系统过一遍六关，排除坏选择

---

## 快速开始

### 基本调用方式

```
/investment-checklist {公司名}
```

支持单个或多个公司，用逗号/顿号/空格分隔。例如：
- `/investment-checklist 腾讯`
- `/investment-checklist 腾讯, 茅台, 英伟达`
- `/investment-checklist NVDA AAPL MSFT`

---

## 核心功能

对指定公司执行巴菲特价值投资买入前 Checklist 分析，系统过一遍六关，排除坏选择，明确是否可以进入深度研究阶段。

### 七步执行流程

1. **解析输入** — 识别所有待分析公司，确定上市交易所
2. **AI研究偏见预警** — 信息丰富度评级 A/B/C，警惕"资料少≠看不懂"
3. **并行数据收集** — 每家公司启动独立Agent，收集8项数据（盈利/估值/增长/财务/竞争/护城河/管理层/动态）
4. **逐公司六关 Checklist** — 能力圈→好生意→护城河→管理层→安全边际→仓位纪律
5. **镜子测试** — 5句话说不完整买入理由 = 不买
6. **快速否决清单** — 8条红线，触发任意一条直接否决
7. **输出总览对比表** — 多公司时必须输出对比表

### 六关 Checklist

| 关卡 | 核心问题 | 评分 |
|------|---------|------|
| 第一关 | 我能理解这门生意吗（能力圈） | ★1-5 |
| 第二关 | 这是一门好生意吗（经济特征） | ★1-5 |
| 第三关 | 护城河够不够深（竞争优势） | ★1-5 |
| 第四关 | 管理层是否值得信任（人的因素） | ★1-5 |
| 第五关 | 价格是否足够便宜（安全边际） | ★1-5 |
| 第六关 | 仓位与决策纪律（防止情绪失控） | 情绪信号检查 |

### 信息丰富度评级（AI偏见预警）

| 等级 | 判断标准 | 对Checklist的影响 |
|------|---------|-----------------|
| A级 | 上市多年、数据充裕 | 正常执行，但警惕"共识陷阱" |
| B级 | 数据有限需推算 | 每个推算指标标注置信度 |
| C级 | 信息极度稀缺 | 诚实标注"数据不足无法判断"，不勉强填表 |

**核心原则**："数据不足"不等于"不通过"，也不等于"通过"——应诚实标注为"灰色地带，需补充一手信息"。

---

## 使用示例

### 示例1：单公司买入前检查
```
/investment-checklist 茅台
```
 对茅台执行六关 Checklist，输出评分表+镜子测试+明确结论

### 示例2：多公司对比筛选
```
/investment-checklist 腾讯, 美团, 拼多多
```
 三家公司并行数据收集，各自过六关，最后输出总览对比表

---

## 输出报告

报告将保存在以下位置：

| 报告类型 | 文件路径 |
|---------|---------|
| 单公司报告 | `reports/{公司名}/{公司名}-checklist-{YYYYMMDD}.md` |
| 多公司对比 | `reports/多公司对比-checklist-{YYYYMMDD}.md` |

### 报告结构

每家公司独立成章，包含：
- 六关评分表
- 核心数据表
- 关键风险（3-5条）
- 镜子测试（5句话）
- 明确结论

### 最终结论四类

- ✅ **通过 Checklist**（X/6关）— 可以进入深度研究阶段
- ❌ **未通过 Checklist** — 说明哪条红线被触发
- ❓ **灰色地带** — 说明关键争议点，投资者需自行判断
- N/A — 未上市/无法买入

---

## 检查标准

### 镜子测试（不可跳过）

> "我以 ___元 买入 ___公司，因为：
> 1. 这门生意的本质是___，我理解它；
> 2. 它的护城河是___，而且在变宽/变窄；
> 3. 管理层___，值得/不值得信赖；
> 4. 当前价格相当于内在价值的___折，有/无足够安全边际；
> 5. 即使我错了，下行风险可控/不可控，因为___。"

**5句话说不完整 = 不买。** 明确标注"通过"或"未通过"。

### 快速否决清单（8条红线）

触发任何一条直接标注为"否决"：
- 说不清楚这家公司怎么赚钱
- 连续3年自由现金流为负且看不到改善
- 管理层有诚信污点
- 竞争优势正在被不可逆侵蚀
- 需要靠"下一个接盘者出更高价"来赚钱（博傻）
- 无法承受这笔投资归零的后果
- 买入理由主要是"别人都在买"或"最近涨得好"
- 无法用200字以内写清楚买入理由

### 第二关好生意指标参考标准

| 指标 | 参考标准 |
|------|---------|
| ROE（5年均值） | >15%优秀, >20%卓越 |
| 毛利率 | >40%暗示定价权 |
| 自由现金流 | 持续为正、≈净利润 |
| 资本开支强度 | 轻资产优于重资产 |
| 负债水平 | 有息负债/净利润<3年 |

### 第五关安全边际计算

必须通过 `financial_rigor.py` 工具精确计算，禁止心算：
- 三情景估值模型（乐观/中性/悲观）
- 如果判断有误，在当前价格买入最多亏多少？
- 股价腰斩你敢加仓吗？

---

## 工具依赖

### 本地数据获取工具

根据上市地点选择相应的工具：

| 市场 | 工具 | 功能 | 命令示例 |
|------|------|------|---------|
| A股 | `tools/a_share/stock_info.py` | 股票信息查询 | `python tools/a_share/stock_info.py --search 紫金矿业` |
| A股 | `tools/a_share/stock_financial.py` | 财务指标（ROE、毛利率等） | `python tools/a_share/stock_financial.py --code 601899` |
| A股 | `tools/a_share/stock_financial_batch.ps1` | 批量财务指标（多公司对比用） | `powershell -File tools/a_share/stock_financial_batch.ps1 -codes "601899,000960"` |
| A股 | `tools/a_share/stock_quote.py` | 历史股价 | `python tools/a_share/stock_quote.py --code 601899` |
| A股 | `tools/a_share/stock_screen.py` | 质量筛选7条指标 | `python tools/a_share/stock_screen.py --code 601899` |
| 港股 | `tools/hk_stock/stock_financial.py` | 港股信息与财务指标 | `python tools/hk_stock/stock_financial.py --financial 00700` |
| 港股 | `tools/hk_stock/stock_quote.py` | 港股历史K线 | `python tools/hk_stock/stock_quote.py --code 00700` |
| 港股 | `tools/hk_stock/stock_screen.py` | 港股质量筛选 | `python tools/hk_stock/stock_screen.py --code 00700` |
| 美股 | `tools/us_stock/stock_info.py` | 美股信息查询 | `python tools/us_stock/stock_info.py --search Apple` |
| 美股 | `tools/us_stock/stock_financial.py` | 美股财务指标 | `python tools/us_stock/stock_financial.py --code AAPL` |
| 美股 | `tools/us_stock/stock_quote.py` | 美股行情数据 | `python tools/us_stock/stock_quote.py --code AAPL` |

**Python路径**：`F:/Anaconda3/envs/Python_3_12_3/python.exe`

**数据源**：东方财富、新浪财经、巨潮资讯（A股）；东方财富、新浪财经（港股）；yfinance（美股）

详细使用说明请参考：
- **A股工具**：[docs/A股工具使用指南.md](../../docs/A股工具使用指南.md)
- **港股工具**：[docs/港股工具使用指南.md](../../docs/港股工具使用指南.md)
- **美股工具**：[docs/美股工具使用指南.md](../../docs/美股工具使用指南.md)
- **国际货币汇率**（跨市场估值/市值统一口径折算）：`tools/common/fx_rate.py`，详见 A股工具使用指南汇率章节

### 精确计算工具

| 工具 | 功能 | 命令示例 |
|------|------|---------|
| `tools/common/financial_rigor.py` | 精确金融计算（PE、ROE、市值验证、三情景估值） | `python tools/common/financial_rigor.py verify-valuation --pe 25.5 --eps 10.2` |
| `tools/common/report_audit.py` | 报告数据抽检与审核 | `python tools/common/report_audit.py extract --report reports/xxx.md` |

**关键计算命令**：

```bash
# 估值指标验证
python tools/common/financial_rigor.py verify-valuation \
  --price {股价} --eps {EPS} --bvps {每股净资产} --fcf-per-share {每股FCF} --dividend {每股股息}

# 三情景估值模型
python tools/common/financial_rigor.py three-scenario \
  --price {股价} --eps {EPS} --shares {股本亿} \
  --growth {乐观} {中性} {悲观} --pe {乐观PE} {中性PE} {悲观PE} --currency {币种}

# 获取实时汇率（跨币种折算前必用，勿用固定汇率）
python tools/common/fx_rate.py --code USDCNY,HKDCNY
```

### 网络搜索工具

禁止使用 Anthropic 官方 WebSearch/WebFetch（中国大陆不可用），统一使用本地五工具组合。完整角色定位、市场×场景选型矩阵、命令速查、多源验证示例见 [web-search-tools](../tools-scripts/web-search-tools.md)。

**投资清单场景下的搜索选型**：
- A股：`anysearch --count 10 --zone cn` 主 + `doubao --finance` 辅；个股财报定向须 `--count 10 --zone cn.fundamental --symbol {代码} --type income --cn-code {代码}`
- 港股：`doubao --sites hkexnews.hk` 主 + `tavily` 辅；双源 doubao+tavily
- 美股：`exa --type deep` 主 + `doubao` 辅；双源 exa+doubao

**搜索规范**（Checklist 特有）：
- 使用 `--time-range month/week` 限制时间范围，避免使用过时数据
- 从竞争格局、护城河、管理层、最新动态四个维度分别检索，不可依赖单次搜索
- 关键信息缺失时标注"信息不足"，不得用推测填充——C级公司尤其重要
- 非境内上市公司须按市场矩阵双源验证（港股 doubao+tavily；美股 exa+doubao）

---

## 核心原则

1. **宁可错过，不可做错** — Checklist的目标是排除坏选择，不是找到最好的
2. **诚实面对能力圈** — 看不懂就说看不懂，不要勉强分析
3. **安全边际是生命线** — 好公司买贵了也会亏钱
4. **镜子测试不可跳过** — 说不清楚理由就不买，没有例外
5. **数据必须精确计算** — 估值指标用 `financial_rigor.py` 工具计算，禁止心算
6. **AI偏见自觉** — "资料少"不等于"看不懂"，C级公司诚实标注"灰色地带"

---

## 注意事项

- 禁止使用 WebSearch 和 WebFetch 工具（中国大陆地区不可用）
- 关键财务数据必须至少来自两个独立来源进行交叉验证
- 所有估计值必须明确标注"估计"
- 市值必须手算校验：股价 × 总股本
- 货币单位要明确（港币/人民币/美元），防止混淆
- PE/ROE等指标用 `tools/common/financial_rigor.py` 精确计算，禁止心算
- 所有评分必须使用★符号（★1-5），不含半星
- 数据必须标注来源时间
- 报告头部必须明确标注数据截止日期

---

## 局限性说明

- 数据依赖本地工具和API可用性
- 东方财富港股接口在中国大陆网络连接不稳定（已内置重试机制）
- 对于信息稀缺的C级公司，无法保证分析完整性
- AI研究局限：容易把"资料少"和"看不懂"混为一谈
- 非实时数据：工具获取的数据可能有延迟
- 不构成投资建议，仅供学习研究参考

---

## 相关文档

- [SKILL.md](./SKILL.md) — 技能详细指令文件
- [行业漏斗筛选](../industry-funnel/README.md) — 终选标的买入前过一遍
- [投研团队](../investment-team/README.md) — 通过Checklist后进入深度研究
- [管理层纵深研究](../management-deep-dive/README.md) — 对管理层有疑虑时深挖
- [段永平问答](../dyp-ask/README.md) — 段永平投资思想问答

---

## 版本信息

- **版本**：1.1.0
- **创建日期**：2026-07-22
- **最近更新**：2026-11-09（新增「汇率影响分析（--fx-impact）」触发线与禁用边界）
- **维护状态**：活跃维护

---

## 免责声明

本技能仅供学习研究参考，不构成投资建议。投资有风险，入市需谨慎。

---

## 汇率影响分析（--fx-impact，条件触发）

仅当满足强触发条件（出口链/美元计价商品/美元负债密集，或海外收入占比 ≥20%，或外币有息负债/总资产 ≥10%）时执行：

```bash
python tools/a_share/stock_quote.py --code {代码} --fx-impact
```

不满足时不执行，也不进入常规打分。

**禁用与边界**：一期仅 A 股（港美股禁用）；未上市公司、上市不足 60 个交易日或长期停牌禁用；股价单日涨跌 ≥3% 且当日 USDCNY 变动 ≥0.5% 的异动归因按强触发处理。

口径见 [fx-impact.md](../tools-scripts/fx-impact.md)。
