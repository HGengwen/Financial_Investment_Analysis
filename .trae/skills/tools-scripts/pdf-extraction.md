---
name: pdf-extraction
description: "PDF 结构化提取技能：首选 tools/common/pdf_extract.py（云端 MinerU VLM 为主、本地 PyMuPDF 自动降级，无 OCR、不导出图片）提取文字、表格与公式，适用于从下载的年报、财报等 PDF 获取一手数据。"
disable-model-invocation: true
---
# PDF 文档内容提取技能

## 一、能力定位

`tools/common/pdf_extract.py` 是本项目 **PDF 结构化提取的唯一入口**，采用「云端 VLM 为主 + 本地降级」双引擎：

| 路径 | 引擎 | 启用条件 | 特点 |
|------|------|---------|------|
| 主路径 | 云端 MinerU VLM | 已配置 `MINERU_API_KEY` 且 `PDF_EXTRACT_UPLOAD_ACK=true`（或本次加 `--ack-upload`） | 页面转图像后由视觉模型识别文字、表格、公式与阅读顺序；字体编码层不参与解析，从机理上消除乱码；表格输出 HTML（保留 `rowspan`/`colspan`） |
| 降级 | 本地 PyMuPDF 文本层 | 无 Key、未确认外发；`--engine auto` 下云端运行期失败（网络/配额/结构异常）自动降级 | 读取 PDF 文本层 + `find_tables()` 转 HTML；响应标记 `degraded=true`，`warnings` 说明降级原因；**不做块排序与跨页表格合并**，跨页表格按页断开，表格结构可能不完整。`--engine mineru` 强制云端时失败直接报错（`success=false` + `fallback_cmd`），不降级 |

**能力边界（重要）**

- **无 OCR**：不存在本地文字识别兜底，也不提供 OCR 相关参数；乱码问题由云端 VLM 承担。
- **不导出图片**：不生成 `assets/` 目录、Markdown 中不含 `![]()` 图片引用；页面图片仅作为统计量参与路由判断（图表页标记为待人工复核）。
- 旧版 Poppler 回退流程已废弃，不再推荐；工具返回失败时先用 `diagnose` 排查引擎与前置条件。

---

## 二、七个子命令

| 子命令 | 用途 | 示例 |
|--------|------|------|
| `detect` | 快速分类检测，不提取内容；返回 `pdf_type` / `page_count` / `pages_needing_ocr`（语义为"建议改用云端解析的页"）/ `confidence` / `scanned` / `engine` / `degraded` | `python tools/common/pdf_extract.py detect ./cninfo_reports/601899_2025年报.pdf` |
| `text` | 提取纯文本，仅输出 JSON、不落盘；适合快速定位目录页与章节页码 | `python tools/common/pdf_extract.py text ./cninfo_reports/601899_2025年报.pdf --pages 0-10` |
| `markdown` | 主路径：提取含表格的 Markdown，可写盘、可输出目录包与质量报告 | `python tools/common/pdf_extract.py markdown ./cninfo_reports/601899_2025年报.pdf --save-md` |
| `all` | 依次执行 分类 + 纯文本 + Markdown 全流程 | `python tools/common/pdf_extract.py all ./cninfo_reports/601899_2025年报.pdf --save-md` |
| `extract` | 一步输出目录包（正文 + 质量报告），stdout 输出 JSON 摘要（正文全文见落盘文件） | `python tools/common/pdf_extract.py extract ./cninfo_reports/601899_2025年报.pdf` |
| `diagnose` | 预检 + 引擎路由 + 配额探测，不上传、不消耗额度 | `python tools/common/pdf_extract.py diagnose ./cninfo_reports/601899_2026半年报.pdf` |
| `usage` | 查询 MinerU 云端配额与单文件限制 | `python tools/common/pdf_extract.py usage` |

**按场景选择**

```bash
# 想先知道这份 PDF 是文本版还是扫描版
python tools/common/pdf_extract.py detect 报告.pdf

# 只想看某几页的文字（不落盘，用于定位财务报表章节）
python tools/common/pdf_extract.py text 报告.pdf --pages 0-10

# 日常提取（推荐）：目录包 + 质量报告
python tools/common/pdf_extract.py extract 报告.pdf

# 只要一个单文件 Markdown（兼容旧消费方）
python tools/common/pdf_extract.py markdown 报告.pdf --save-md

# 排查云端是否可用、当前会走哪个引擎
python tools/common/pdf_extract.py diagnose 报告.pdf
```

---

## 三、参数表

| 参数 | 语义 | 备注 |
|------|------|------|
| `--pages` | 0 基页码表达式，如 `0-5,10`、`0,1,2` | 子集提取不改写输出文件名 |
| `--page-range` | 1 基区间（如 `1-3`、`1-2,5`），与 `--pages` 互斥 | 内部转换为 0 基；`--page-range 0-2` 会被拒绝 |
| `--engine {auto,mineru,local}` | 引擎选择，默认 `auto` | `auto`：有 Key 且已确认外发 → 云端；否则本地。`mineru`：无 Key 直接报错 |
| `--ack-upload` | 本次显式确认允许上传第三方，等价 `PDF_EXTRACT_UPLOAD_ACK=true` | 仅本次生效，不写入 `.env` |
| `--save-md` | 写盘为 Markdown 单文件 | `markdown` / `all` 支持 |
| `--bundle` | 输出目录包（正文 + 质量报告） | `markdown` 支持；`extract` 默认开启 |
| `--emit-json` | 额外输出 `content_list.json` + `document.json`（隐含 `--bundle`） | `markdown` / `extract` 支持 |
| `--quality-report` | 额外输出质量报告 | 不加 `--bundle` 时写 `{stem}.quality_report.md` |
| `--out-dir` | 输出根目录，默认 `reports/pdf` | 页码子集需与全量结果并存时用它分目录 |

> `detect` 支持 `--engine`（输出 `engine` / `degraded`，仅用于展示路由结果，不做提取）；`all` 仅支持 `--pages` / `--save-md` / `--out-dir` / `--engine` / `--ack-upload`。

---

## 四、输出结构（严格按方案 §8）

### 4.1 默认单文件

```bash
python tools/common/pdf_extract.py markdown 报告.pdf --save-md
```

| 产物 | 路径 |
|------|------|
| 正文 Markdown | `reports/pdf/{stem}.md` |
| 响应 JSON | stdout，`data.file` 给出上述文件绝对路径 |

输出根目录固定为仓库根下 `reports/pdf`，**与 PDF 所在目录无关**；`--out-dir` 可覆盖。

### 4.2 目录包（`extract` 或 `markdown --bundle`）

| 产物 | 路径 | 生成条件 |
|------|------|---------|
| 正文 Markdown | `reports/pdf/{stem}/{stem}.md` | 始终 |
| 质量报告 | `reports/pdf/{stem}/quality_report.md` | 始终 |
| 结构化明细 | `reports/pdf/{stem}/content_list.json` | `--emit-json` |
| 文档模型 | `reports/pdf/{stem}/document.json` | `--emit-json` |

### 4.3 仅质量报告（`--quality-report` 且不加 `--bundle`）

| 产物 | 路径 |
|------|------|
| 质量报告 | `reports/pdf/{stem}.quality_report.md` |
| 正文 Markdown | `reports/pdf/{stem}.md` |

### 4.4 不生成 `assets/`

任何模式下都不导出图片素材，Markdown 中无图片引用，JSON 中无 `assets_dir`。

### 4.5 缓存语义

本工具**没有提取缓存**：重复运行会**覆盖同名文件**。需要同时保留多份产物（如全量 + 章节子集）时，显式指定不同 `--out-dir`：

```bash
# 全量
python tools/common/pdf_extract.py extract 报告.pdf

# 章节子集，另存分目录
python tools/common/pdf_extract.py extract 报告.pdf --pages 40-60 --out-dir reports/pdf/601899_2025年报-ch40-60
```

PDF 复用由下载端目录保证（`stock_equity.py --report-dir`，同名文件不重复下载）。

---

## 五、质量报告字段

`quality_report.md` 用于判断本次结果能否直接采信，必看以下字段：

| 字段 | 含义 | 使用建议 |
|------|------|---------|
| 引擎 | 实际执行引擎（`mineru` / `local`）与模型版本 | `local` 说明为降级结果 |
| 降级原因 | 云端不可用的具体原因（无 Key、未确认外发、网络/配额/任务失败） | 与 `degraded=true`、`warnings` 对应 |
| 表格数 | 识别到的表格总数（含跨页合并表） | 与年报实际表格规模比对，明显偏少需复核 |
| 列一致性 | 每张表的列一致性评分，合格线 0.80 | 低于 0.80 视为结构可疑，回原文核对 |
| 乱码告警页 | 页级三项判据命中的疑似乱码页（JSON 字段 `garbled_pages`） | 出现即不可直接采信该页数据 |
| 无文本层页 | 字符数为 0 的页面（扫描图页 / 纯图表页） | 结合原始 PDF 人工查阅，必要时仅对这些页走云端 |

其余章节（页面级质量明细、表格明细、重解析记录、跨页表格合并、复核建议、告警、阈值与口径）用于深查；待复核页字段为 `review_pages`。

---

## 六、无 Key 期间的调试约定

1. `MINERU_API_KEY` 留空（当前调试期默认状态）→ `--engine auto` 固定走本地引擎，响应 `degraded=true`，`warnings` 含「`MINERU_API_KEY` 未配置，已降级本地引擎」。
2. 验收口径：流程可跑通、产物按第 4 章路径落盘、质量报告可读；不评判表格还原度。
3. 显式指定 `--engine mineru` 而无 Key 时**直接报错**，并按提示改用 `--engine local`。
4. Key 到位后无需改代码，只改 `.env`：写入 `MINERU_API_KEY=<key>`（`PDF_EXTRACT_UPLOAD_ACK` 保持 `true`），先 `usage` 验配额，再 `diagnose` 验路由（`engine` 应为 `mineru`）。

```bash
# 无 Key 时确认降级链路
python tools/common/pdf_extract.py diagnose ./cninfo_reports/601899_2026半年报.pdf
python tools/common/pdf_extract.py extract ./cninfo_reports/601899_2026半年报.pdf --engine local
```

---

## 七、标准流程（年报一手数据提取）

```bash
# 步骤1：下载原始 PDF（A股，巨潮资讯）
python tools/a_share/stock_equity.py --code 601899 --download-report --report-type annual --report-dir ./cninfo_reports
# 产物：./cninfo_reports/601899_2025年报.pdf（半年报/季报改 --report-type semiannual/quarterly）

# 步骤2：结构化提取（云端 VLM；无 Key 自动降级本地）
python tools/common/pdf_extract.py extract ./cninfo_reports/601899_2025年报.pdf
# 产物：reports/pdf/601899_2025年报/601899_2025年报.md + quality_report.md

# 步骤3：目录页定位（仅 stdout，不落盘）
python tools/common/pdf_extract.py text ./cninfo_reports/601899_2025年报.pdf --pages 0-10

# 步骤4：按目录页码提取目标章节（分目录保存，避免覆盖全量结果）
python tools/common/pdf_extract.py extract ./cninfo_reports/601899_2025年报.pdf --pages 40-60 --out-dir reports/pdf/601899_2025年报-ch40-60
```

**流程检查点**

1. 步骤1 后确认 PDF 路径存在，再进入提取。
2. 步骤2 后先读 `quality_report.md`：`degraded=true` 或存在乱码告警页时，相关数据须回原文核对。
3. 大文档优先用「目录页定位 → 章节提取」两步法，避免整篇重复解析。

---

## 八、退出码与 JSON 契约

所有子命令在 stdout 输出 `{"success": bool, "data": {...}, "meta": {...}}`。

| 退出码 | 含义 |
|--------|------|
| 0 | 成功（含降级成功，`degraded=true`） |
| 1 | 处理失败（引擎异常、配额不足、结构异常等） |
| 2 | 文件不存在 |

新增字段（只增不减）：`engine`、`degraded`、`table_count`、`invalid_tables`、`review_pages`、`garbled_pages`、`quality_report`、`warnings`、`model_version`、`task_id`、`duration_ms`。

---

## 九、常见问题

**Q1：如何判断 PDF 是文本版还是扫描版？**
`detect` 返回 `pdf_type`：`text_based` 可直接提取；`scanned` / `mixed` 或 `scanned=true` 说明存在无文本层页，质量报告「无文本层页」会列出具体页码。扫描页不影响整体流程，但该页内容须人工核对原始 PDF。

**Q2：没有 `MINERU_API_KEY` 能用吗？**
能。`auto` 自动走本地引擎并标记 `degraded=true`；此时表格结构可能不完整、疑似乱码页会进入 `garbled_pages`，不要直接把降级结果当作精确数据。

**Q3：重复提取会不会读到旧结果？**
不会。没有缓存，每次都是重新解析并覆盖同名文件；要并存多份用 `--out-dir`。

**Q4：表格列串行 / 出现疑似乱码怎么办？**
先看质量报告的「列一致性」与「乱码告警页」，低于 0.80 或命中告警的页回原始 PDF 核对；确认云端可用时可只对这些页重跑（`--pages` + `--out-dir` 另存）。

**Q5：年报超过云端单文件上限（约 200 页 / 200 MB）怎么办？**
按章节用 `--pages` 分段提取，各自 `--out-dir` 分目录保存；不要一次性整篇上传。

---

## 十、与其他技能的集成

| 技能 | PDF 提取应用场景 | 集成方式 |
|------|----------------|---------|
| **financial-data** | 从年报 PDF 提取财务数据做交叉验证 | 作为数据源之一，与东方财富等对比 |
| **management-deep-dive** | 提取管理层承诺与发言 | 定位「管理层讨论与分析」章节 |
| **investment-research** | 提取业务数据、行业分析 | 按章节 `--pages` 定向提取 |
| **earnings-review** | 从季报 / 年报提取最新财务数据 | `extract` 后读财务报表章节 |

```bash
# 集成示例（financial-data）
python tools/a_share/stock_equity.py --code 601899 --download-report
python tools/common/pdf_extract.py extract ./cninfo_reports/601899_2025年报.pdf
python tools/a_share/stock_financial.py --code 601899   # 交叉验证，误差>1% 须标记
```

**数据验证原则**：从 PDF 提取的数据必须与其他独立来源交叉验证，重点关注数字、单位与小数点位置；误差 >1% 必须标记，参见 [全局约束规范](./global-constraints.md)。
