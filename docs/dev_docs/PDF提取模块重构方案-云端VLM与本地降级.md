# PDF 提取模块重构方案：云端 MinerU VLM 为主 + 本地降级

> 对象：`tools/common/pdf_extract.py`
> 参考实现：`F:\Python_tool\test_code\learning_langchain_example\example38 含复杂表格与图文 PDF 结构化提取测试软件`
> 状态：**v9 已定稿；P0~P8 全部完成并验收通过（P8 见 §14.8；统一缓存见 §14.9）**
> 撰写日期：2026-11-11
> 修订：v9 —— 新增云端调用失败重试：可配置延迟、最多 3 次、指数退避（§5.1.2 / §7.1 / A7 / P8），2026-11-12
> 修订：v8 —— 明确分段（`allow_chunking`）与页级重解析（`allow_reparse` / `max_reparse_pages`）**仅云端真实链路生效**，本地降级不读取（§5.1.1 / §7.1 / §14.3）
> 修订：v7 —— 明确**本地降级路径不做版面精修**（不跨页合并、不块排序），A3 验收仅约束云端路径（§4.2 / §2.2 / §9 / §8.6）
> 修订：v6 —— 确认 `report_hub.py` 采用方案 A 退场，新增 10.4-D 引用改造清单与 10.9 替代流程，同步调整技能必改/仅核对数量

---

## 一、问题定位

### 1.1 现象

含复杂格式表格、图表、图文混排的财报 PDF，提取结果出现"乱码"（错字、错语系字形、列串行、表格结构塌陷），且现有自动回退机制无法稳定兜住。

### 1.2 现有实现（v1.3.0）

单文件 `pdf_extract.py`（889 行），链路为：

```
pdf_inspector.classify_pdf → pdf_inspector.extract_text / process_pdf
      ↓ 若 _is_garbled_text(text) 为真
pymupdf 渲染整篇 → pytesseract 整篇 OCR
```

### 1.3 根因分析

| 编号 | 根因 | 证据 / 机理 | 改造点 |
|---|---|---|---|
| R1 | **字体编码层缺陷** | `pdf-inspector`（Rust 自研解析器）对 Adobe-CNS1、自定义 CID、Identity-H 且缺 `ToUnicode` 的字体映射不完整，按内码直接输出，得到其他语系字形。已在 [PDF提取乱码检测Bug修复记录.md](PDF提取乱码检测Bug修复记录.md) 记录 | 改用**视觉模型（VLM）识别**，字体编码层不参与解析，从机理上消除该类乱码 |
| R2 | **检测粒度过粗** | `_is_garbled_text()` 以「整篇/整段 CJK 占比 < 30%」判定。财报中英文封面、纯数字财务表天然 CJK 占比低 → **误判**；单页局部乱码在全文占比摊薄 → **漏判** | 不再用全文占比作为自动决策依据；改为页级三项硬判据，仅用于**告警**（见 4.3） |
| R3 | **回退代价过高** | 一旦判定乱码，**整篇**（年报 352 页）全部走 300dpi OCR：耗时长，且表格结构全部丢失（OCR 只产出纯文本） | 彻底移除 OCR 能力；云端 VLM 直接从页面图像识别版面，保留表格结构 |
| R4 | **版面重建能力缺失** | 无表格质量量化、无异常页复检、无跨页表格合并；多栏与图文混排易串行 | 引入参考实现的 Block 模型、质量扫描、路由、页级重解析、跨页表合并 |

### 1.4 实测量化（本次调研，样本文档 `tests/common/601899_2025年报.pdf`，352 页 / 80 MB）

| 指标 | 实测值 | 说明 |
|---|---|---|
| 文本层为空页 | 17 页（p108、p113–p128） | 扫描图页，现有流程直接产出空内容，不报错 |
| CJK 占比 < 20% 页 | 41 页 | 多为英文 + 数字密集的财务附表页，正是 R2 误判来源 |
| p19 表格页 | 1561 字符 / 0 图片 | 储量资源量表，单页含 10+ 列，最易出现"列串行" |
| p10–p11 提取验证 | 2971 字符，`_is_garbled_text` 返回 False | 说明现有检测对"局部错乱"不敏感 |

> 结论：现有实现既会误判（英文页），也会漏判（局部乱码/扫描页），而兜底手段（整篇 OCR）破坏结构。

---

## 二、目标与验收标准

### 2.1 功能目标

1. **乱码根治**：以云端 VLM 为唯一默认提取路径，字体编码问题不再影响输出。
2. **结构还原**：表格保留 HTML（含 `rowspan`/`colspan`），公式保留定界符。
3. **可复核**：输出页级质量报告，标注引擎、路由、表格异常页、疑似乱码页。
4. **兼容旧命令**：`detect` / `text` / `markdown` / `all` 四个子命令与退出码语义保持不变；除 `ocr_fallback` / `ocr_reason` 外，JSON 字段只增不减。
5. **不提取图形**：不导出图片素材、不在 Markdown 中输出图片引用；图片仅作为页级统计参与路由判断。
6. **不含 OCR 能力**：删除本地 OCR（tesseract）相关代码、参数、配置、依赖与 JSON 字段，乱码问题完全由云端 VLM 承担。

### 2.2 验收标准（可执行）

| 编号 | 验收项 | 判定方式 |
|---|---|---|
| A1 | 样本文档无乱码 | 三份样本（`601899_2025年报.pdf`、`601899_2025年报-p10-22.pdf`、`601899_2026半年报.pdf`）经云端解析后，抽检年报 p10–p22、p178–p212 财务附表区无错语系字形、无列串行。**已于 2026-11-11 完成（见 §14.6）** |
| A2 | 无 OCR 依赖 | 代码中无 `pytesseract` 引用，CLI 无 `--force-ocr`，JSON 无 `ocr_fallback` / `ocr_reason`，`requirements.txt` 无 OCR 包 |
| A3 | 表格结构完整（**仅云端**） | `--bundle` 的 `quality_report.md` 中表格「列一致性」≥ 0.80 视为合格；`601899_2025年报-p10-22.pdf` 样本表格数不低于参考实现的 18 张。本地降级路径**不设张数与一致性门槛**，仅要求不崩溃、表格文本可读，指标只做记录。**云端实测：18 张 / 列一致性 1.0，见 §14.6** |
| A4 | 不输出图形 | Markdown 中无 `![...]()` 图片引用，输出目录中不生成 `assets/`；JSON 中无 `assets_dir` |
| A5 | 旧命令兼容 | 四个旧子命令的 JSON 顶层结构（`success` / `data` / `meta`）与退出码（0 / 1 / 2）不变 |
| A6 | 降级可用 | 清空 `MINERU_API_KEY` 后，`--engine auto` 自动走本地引擎并标记 `degraded=true`、`warnings` 说明原因 |
| A7 | 瞬时故障自愈 | mock 500/429 与轮询 403：3 次指数退避内成功则正常返回；401/400/413/422 不重试；重试耗尽时 `engine=auto` 降级本地、`engine=mineru` 退出码 1（§5.1.2） |

---

## 三、总体架构

### 3.1 分层设计

```
tools/common/pdf_extract.py                # CLI 薄壳：参数解析、JSON 输出、退出码（路径不变）
tools/common/pdf_extract_core/             # 新增内部包
├── __init__.py
├── config.py          # Settings：dataclass + python-dotenv，读取 .env / 环境变量 / CLI 覆盖
├── models.py          # Block / PageInfo / TableMetrics / PageQuality / Document / RawParseResult
├── preflight.py       # 预检：页数、体积、扫描页、页眉页脚候选、章节边界、API 配额
├── normalizer.py      # layout.json / middle_json / content_list(_v2) → 统一 Block（忽略图片块）
├── quality.py         # 表格指标、页级质量、页级乱码告警
├── router.py          # keep / reparse_page / needs_manual_review / drop_boilerplate
├── merger.py          # 页眉页脚清理、同页重复表格去重、页级重解析回填、跨页表格合并
├── exporters.py       # Markdown 渲染、质量报告、可选 JSON
├── pipeline.py        # 三阶段编排：预检 → 解析/质检/路由 → 合并导出
└── engines/
    ├── __init__.py    # get_engine(settings) 工厂
    ├── base.py        # 引擎协议 + 异常族
    ├── mineru_api.py  # MinerU v4 官方 REST（主引擎，参照片段）
    └── local.py       # PyMuPDF 文本层 + 表格（降级引擎）
```

### 3.2 为什么拆包而非单文件

- 新实现预计 2000–2800 行，单文件 `Write` 存在截断与 CRLF 风险（见 CLAUDE.md 文件落盘纪律）。
- 引擎、归一化、质量、导出职责差异大，拆包便于单测（每个模块可独立 mock）。
- `pdf_extract.py` 保持文件名不变，`python tools/common/pdf_extract.py ...` 的调用方式对 65 个技能文档零改动。
- 包名 `pdf_extract_core` 与库 `pdf_inspector` 不冲突，规避同名遮蔽问题。

---

## 四、提取路径（单一主路径 + 单一降级）

### 4.1 主路径：MinerU 云端 VLM

默认且唯一的结构化提取路径，直接采用参考实现的方式：

- 服务端把 PDF 页面转成图像，由视觉模型识别文字、表格、公式与阅读顺序。
- **字体、CMap、ToUnicode 均不参与解析**，R1 类乱码从机理上消失。
- 表格由模型直接输出 HTML（保留合并单元格），无需本地重建。
- 不做本地二次乱码判定与修补：VLM 的识别结果直接采信，异常只通过质量扫描标记复核。

### 4.2 降级路径：本地 PyMuPDF 文本层（允许不完美）

仅在以下情况启用：无 `MINERU_API_KEY`、未确认外发（`UPLOAD_ACK=false`）、网络不可达、配额不足、云端任务失败。

- 只做 `page.get_text("dict")` 文本层提取 + `page.find_tables()` 表格转 HTML。
- 不导出图片、不做 OCR（无 OCR 能力）、不做页级重解析。
- **不做版面精修**：不执行跨页表格合并（`merge_cross_page_tables`）、不执行块重排序（`sort_blocks`）。跨页表格在降级输出中按页断开，属预期行为，不在降级路径修补。
- 仅保留零成本的页眉页脚/页码清理（`cleanup_blocks`）：纯文本行级过滤，不涉及版面重建。
- 输出 `degraded=true`，`warnings` 写明降级原因；质量报告注明"降级路径未执行跨页合并与块排序"。
- 设计原则：**降级结果的目标是"可读、可检索"，不是"结构完美"**。不为追求表格张数或版面还原度在降级路径投入高成本算法；相关指标只做记录，不做验收门槛。

### 4.3 乱码告警（只告警，不自动修复）

仅作用于本地降级路径，用于告知调用方"这份结果可能不可信"：

| 判据 | 规则 | 说明 |
|---|---|---|
| 替换字符 | 含 `U+FFFD` ≥ 3 个 | 明确解码失败 |
| 私用区字符 | `U+E000–U+F8FF` 占比 ≥ 5% | 字体缺映射的典型表现 |
| 语系异常 | 藏文/埃塞俄比亚文/阿拉伯文/西里尔字符占比 ≥ 5%，且文档语言为 `ch`/`en` | 对应 Adobe-CNS1 错映射 |

命中页写入 `garbled_pages` 与质量报告；**不触发任何自动 OCR 或重解析**。

### 4.4 明确不做的事

| 不做项 | 原因 |
|---|---|
| 多级阶梯修复（云 → 本地 → 局部 OCR → 旧引擎） | 云端 VLM 已能解决问题，阶梯只增加复杂度与不确定性 |
| 人工 OCR 兜底（`--force-ocr`） | 需求明确不保留任何 OCR 路径 |
| 自动整篇 OCR 回退 | 破坏表格结构，且耗时不可控 |
| 自动页级/块级 OCR 修补 | 同上 |
| 图片素材导出与 Markdown 图片引用 | 本次需求明确不提取图形内容 |
| 保留 `pdf-inspector` 作为第三引擎 | 彻底替换，避免维护三套解析路径 |

---

## 五、引擎设计

### 5.1 云端引擎 `engines/mineru_api.py`

沿用参考实现的官方 v4 契约：

| 步骤 | 接口 | 说明 |
|---|---|---|
| 配额探测 | `GET /v1/usage` | 提取 `max_pages_per_file` / `max_file_size_bytes` |
| 创建任务 | `POST /v4/file-urls/batch` | 请求体含 `files[].name/data_id/page_ranges`、`model_version`、`language`（不再传 `is_ocr`） |
| 上传 | `PUT <预签名地址>` | 不携带 `Authorization`（避免破坏签名） |
| 轮询 | `GET /v4/extract-results/batch/{batch_id}` | 状态收敛；单次请求失败按 §5.1.2 重试，重试耗尽计入连续失败，上限 5 次 |
| 下载 | `GET <full_zip_url>` | ZIP 内取 `layout.json` → `middle_json.json` → `content_list(_v2).json` 依次回退 |

**要点**

- ZIP 内的 `images/` 素材**直接忽略**，不落盘、不引用。
- `PDF_EXTRACT_UPLOAD_ACK=false` 时拒绝上传（数据外发需显式确认），`--engine auto` 自动降级本地。
- 单文件上限：参考实测 200 页 / 200 MB；超页数时按章节边界分段（`--allow-chunking`），段间页码偏移由 pipeline 校正。
- 错误码映射：鉴权 / 配额 / 超限 / 结构异常分别抛出独立异常，CLI 翻译为可执行提示。
- 瞬时故障（5xx / 429 / 超时 / 轮询 403）按 §5.1.2 指数退避重试，最多 3 次。

### 5.1.1 分段与页级重解析的适用范围（v8 明确）

**分段（`allow_chunking`）与页级重解析（`allow_reparse` / `max_reparse_pages`）只服务于云端真实链路，本地降级路径不实现、不校验、不读取。**

| 能力 | 云端 `engine=mineru`（真实链路） | 本地降级 `engine=local` |
|---|---|---|
| 分段上传 `allow_chunking` | 生效：超单文件页数上限时按章节边界切段；关闭且超限则报错并提示开启 | 不适用：无上传动作，整篇本地读取 |
| 章节边界来源 | `preflight.profile_pdf` 的 TOC / 标题候选；无边界时按等页数兜底 | 不使用 |
| 页级重解析 `allow_reparse` | 生效：对质量路由为 `reparse` 的页单独重解析，最多 `max_reparse_pages` 页 | 不适用：降级结果允许不完美（见 §4.2），不做任何重解析 |
| 配置项读取 | 读取并按上述规则执行 | **忽略**：本地引擎代码不引用这三个配置项 |

> 约束：本地引擎（`engines/local.py`）与降级分支（`pipeline.run` 的 `engine == "local"` 分支）不得出现上述配置项的任何读取或分支判断，避免把云端成本带入降级路径。

### 5.1.2 云端调用的失败重试（v9 新增）

适用于云端引擎的**每一次 HTTP 请求**（配额探测、创建任务、上传、轮询单次请求、下载），不做整段或整任务重跑。

**退避公式**

```
delay(n) = min(base × factor^(n-1), max_delay) × (1 ± jitter)
```

- `n` 为第 n 次重试（从 1 起），首次调用不等待。
- 默认 `base=2.0 s`、`factor=2.0`、`max_delay=30.0 s`、`jitter=0.2`（±20% 随机抖动，避免多段并发同时重试）。
- 默认最多 **3 次重试**（合计 4 次尝试），等待序列约 `2 s → 4 s → 8 s`。

**重试判定**

| 类别 | 处理 | 说明 |
|---|---|---|
| 连接失败 / 读超时 / DNS 失败 | 重试 | `requests.ConnectionError`、`Timeout` |
| HTTP 408、425、429、500、502、503、504 | 重试 | 429 若带 `Retry-After` 且 ≤ `max_delay`，优先采用该值 |
| 轮询阶段 HTTP 403 | 重试 | 2026-11-11 实测首次 403 后重试成功，判为服务端瞬时鉴权异常（§14.6） |
| 创建/上传阶段 HTTP 401、403 | **不重试** | 凭证或签名问题，重试无意义 |
| HTTP 400、404、413、422 | **不重试** | 参数、路径、体积超限、结构异常 |
| ZIP 缺载荷 / `EngineSchemaError` | **不重试** | 结果结构问题，重试只会重复计费 |

**行为与可观测性**

- 每次重试输出一条 warning：`云端请求失败（阶段=轮询，HTTP 503），2.0 s 后第 1/3 次重试`。
- `meta.retry_count` 记录累计重试次数，`meta.retries` 记录 `[{"stage","attempt","status","delay_s","error"}]`。
- 质量报告第 1 章「任务概览」增加"重试次数"与"重试明细（阶段/状态码/等待）"。
- 重试耗尽：`engine=auto` 走本地降级，`degraded=true`、`degraded_reason="cloud_retry_exhausted"`；`engine=mineru` 抛 `EngineError`，退出码 1，CLI 提示"已重试 3 次仍失败：<阶段/状态码>"。
- 分段提取时每段独立计数、互不阻塞；某段耗尽后按上述规则整体降级或报错。

**参数来源**

- `.env`：`PDF_EXTRACT_RETRY_MAX_ATTEMPTS`、`PDF_EXTRACT_RETRY_BASE_DELAY_S`、`PDF_EXTRACT_RETRY_MAX_DELAY_S`、`PDF_EXTRACT_RETRY_BACKOFF_FACTOR`、`PDF_EXTRACT_RETRY_JITTER`、`PDF_EXTRACT_RETRY_STATUS_CODES`（§7.1）。
- CLI 覆盖：`--retry-attempts`、`--retry-base-delay`、`--no-retry`（仅本次运行生效，不写回 `.env`）。
- 重试只加在云端引擎；本地引擎无网络请求，不读取这些配置（延续 §5.1.1 的隔离原则）。

### 5.2 本地引擎 `engines/local.py`

| 能力 | 实现 |
|---|---|
| 文本块 | `page.get_text("dict")` 逐 span 拼接，保留 bbox 与字号（标题弱识别） |
| 表格 | `page.find_tables()` 转 HTML（`<tr><td>`），保留单元格文本 |
| 页级统计 | `page.get_images(full=True)` **仅计数**，用于图表页路由判断，不导出像素 |
| 乱码 | 调用 4.3 页级三项判据，输出告警标记 |
| 降级标记 | `degraded=true`，`warnings` 说明"表格结构可能不完整" |

### 5.3 图片相关字段处理

- `Block` 模型**不保留** `image_path`；`normalizer` 丢弃所有 `image` / `figure` / `chart` 类型的块。
- 页面统计仍保留 `image_count`（来自页面元数据），用于 `needs_manual_review` 路由。
- Markdown 渲染器中删除图片分支。

---

## 六、CLI 兼容矩阵

### 6.1 子命令

| 子命令 | 状态 | 行为 | 新增可选参数 |
|---|---|---|---|
| `detect` | 保留 | 返回 `pdf_type` / `page_count` / `pages_needing_ocr` / `confidence` / `scanned` | `--engine` |
| `text` | 保留 | 返回纯文本（云端取 Block 文本拼接；本地取文本层） | `--engine`、`--ack-upload` |
| `markdown` | 保留 | 主路径，返回结构化 Markdown + 结构字段 | `--engine`、`--bundle`、`--quality-report`、`--emit-json`、`--allow-chunking`、`--no-reparse`、`--language`、`--model-version`、`--tier` |
| `all` | 保留 | 依次执行三段并返回汇总 | 同 `markdown` |
| `extract` | **新增** | 对标参考实现：默认输出目录包（md + quality_report），stdout 回显 Markdown | `--input`、`--page-range`、`--quiet`、`--no-print` |
| `diagnose` | **新增** | 预检 + 配额探测，不上传、不消耗额度 | `--input` |
| `usage` | **新增** | 查询 MinerU 配额 | — |

### 6.2 参数语义

| 参数 | 语义 | 备注 |
|---|---|---|
| `--pages` | 0 基逗号列表（沿用旧语义） | 内部转换为 1 基区间下发给云端 |
| `--page-range` | 1 基区间（如 `1-3`、`1-2,5`） | 与 `--pages` 互斥；同时给出时报错 |
| `--engine` | `auto` / `mineru` / `local` | `auto`：有 Key 且已确认外发 → 云端；否则本地 |
| `--ack-upload` | 显式确认上传 | 等价于 `PDF_EXTRACT_UPLOAD_ACK=true`，仅本次生效 |
| `--bundle` | 输出目录包 | 默认单文件，保持旧路径 |
| `--quality-report` | 额外输出质量报告 `reports/pdf/{stem}.quality_report.md` | `--bundle` 时自动开启（改写入目录包） |
| `--retry-attempts` | 覆盖云端重试次数 | 默认取 `PDF_EXTRACT_RETRY_MAX_ATTEMPTS`（3），仅云端生效 |
| `--retry-base-delay` | 覆盖首次退避基数（秒） | 默认 2.0；仅本次运行生效 |
| `--no-retry` | 关闭重试 | 等价于 `--retry-attempts 0`，用于快速失败排查 |

### 6.3 退出码（保持不变）

| 退出码 | 含义 |
|---|---|
| 0 | 成功（含降级成功，`degraded=true`） |
| 1 | 处理失败（引擎异常、配额不足、结构异常等） |
| 2 | 文件不存在 |

### 6.4 JSON 兼容策略

- 顶层结构 `{"success", "data", "meta"}` 不变；`meta.tool` / `meta.command` / `meta.pdf` / `meta.timestamp` 不变。
- 旧字段全部保留，**只做增量新增**：

| 子命令 | 新增字段 |
|---|---|
| `markdown` / `all` | `engine`、`degraded`、`table_count`、`invalid_tables`、`review_pages`、`garbled_pages`、`quality_report`、`warnings`、`model_version`、`task_id`、`duration_ms`、`retry_count`、`retries` |
| `detect` | `engine`、`section_source`、`repeated_lines_count` |
| `text` | `engine`、`garbled_pages` |

- 旧字段 `ocr_fallback` / `ocr_reason` **删除**（OCR 能力已移除），依赖这两个字段的调用方需同步调整；这是本次唯一的破坏性字段变更。
- `detect` 的旧字段 `pages_needing_ocr` 保留字段名，语义调整为"建议改用云端解析的页"（扫描页 / 无可信文本层页），不再表示将执行 OCR。

---

## 七、配置与依赖

### 7.1 新增环境变量（写入 `.env` 与 `.env.example`）

```dotenv
# ===== PDF 提取模块（tools/common/pdf_extract.py）=====
MINERU_API_KEY=
MINERU_API_URL=https://mineru.net/api/v4
PDF_EXTRACT_ENGINE=auto            # auto / mineru / local
PDF_EXTRACT_MODEL_VERSION=vlm      # auto / pipeline / vlm
PDF_EXTRACT_LANGUAGE=ch            # ch / en / ch_tra
PDF_EXTRACT_ENABLE_TABLE=true
PDF_EXTRACT_ENABLE_FORMULA=true
PDF_EXTRACT_UPLOAD_ACK=true        # 已确认置 true，允许上传（数据外发确认）
PDF_EXTRACT_POLL_INTERVAL_S=1.0
PDF_EXTRACT_TASK_TIMEOUT_S=3600
PDF_EXTRACT_MAX_PAGES_PER_CHUNK=200
PDF_EXTRACT_OUTPUT_DIR=reports/pdf
PDF_EXTRACT_LOG_LEVEL=INFO

# 云端请求失败重试（仅 engine=mineru 生效，见 §5.1.2）
PDF_EXTRACT_RETRY_MAX_ATTEMPTS=3         # 最多重试次数（不含首次）
PDF_EXTRACT_RETRY_BASE_DELAY_S=2.0       # 首次退避基数（秒）
PDF_EXTRACT_RETRY_MAX_DELAY_S=30.0       # 单次等待上限（秒）
PDF_EXTRACT_RETRY_BACKOFF_FACTOR=2.0     # 指数因子
PDF_EXTRACT_RETRY_JITTER=0.2             # ±20% 随机抖动
PDF_EXTRACT_RETRY_STATUS_CODES=408,425,429,500,502,503,504

# ===== P2/P3 预留（云端引擎与重解析落地时启用，P0 不生效）=====
# PDF_EXTRACT_TIER=standard                # flash / basic / standard / advanced
# PDF_EXTRACT_EMPTY_RATIO_THRESHOLD=0.30
# PDF_EXTRACT_COL_CONSISTENCY_THRESHOLD=0.80
# —— 以下三项仅云端真实链路（engine=mineru）生效，本地降级忽略，见 §5.1.1 ——
# PDF_EXTRACT_ALLOW_REPARSE=true
# PDF_EXTRACT_MAX_REPARSE_PAGES=5
# PDF_EXTRACT_ALLOW_CHUNKING=false
```

> 现有 `TESSERACT_PATH` 一并删除，不再保留任何 OCR 相关配置。

### 7.2 依赖登记

`requirements.txt` 实际登记（2026-11-11 核实现行代码引用）：

```
httpx           # 云端引擎 HTTP 客户端（含 MockTransport 注入）
pymupdf         # 本地降级引擎（fitz）
beautifulsoup4  # 表格 HTML 解析
```

- `loguru`、`lxml` 最终未被代码引用（日志沿用标准库，HTML 解析用 `bs4` 默认解析器），故不登记，避免引入无用依赖。
- 配置模块使用 `dataclass` + 已有的 `python-dotenv`（L27）读取仓库根 `.env`，不引入 pydantic / pydantic-settings，保持与 `anysearch.py`、`em_gate.py` 一致的轻量做法。

- `pdf-inspector` 从依赖中移除（代码不再引用）。
- `PyMuPDF` 升级为本地引擎必需依赖；`pytesseract`、`Pillow` 从依赖中移除（不再需要）。

---

## 八、输出结构

### 8.1 输出根目录

- 默认根目录：`<仓库根>/reports/pdf`，本机即 `f:\Financial_Investment_Analysis\reports\pdf`。
- 该路径由 `Path(__file__).resolve().parent.parent.parent / "reports" / "pdf"` 推导，**与 PDF 文件所在目录无关**。
- `--out-dir` 可覆盖根目录（旧参数保留），`extract` 子命令同样支持。
- 文件名基准为源 PDF 的 `stem`，如 `601899_2025年报`。
- 页码子集（`--pages` / `--page-range`）**不改写文件名**，以保持既有消费方兼容；若需与全量结果并存，请显式指定 `--out-dir`。

### 8.2 默认单文件（兼容旧行为）

命令：`python tools/common/pdf_extract.py markdown <pdf> --save-md`

| 产物 | 保存路径 |
|---|---|
| 正文 Markdown | `f:\Financial_Investment_Analysis\reports\pdf\{stem}.md` |
| 响应 JSON | stdout；`data.file` 返回上述文件的绝对路径 |

### 8.3 `--bundle` 目录包（新增）

命令：`python tools/common/pdf_extract.py extract <pdf>` 或 `markdown <pdf> --bundle`

| 产物 | 保存路径 | 生成条件 |
|---|---|---|
| 正文 Markdown | `f:\Financial_Investment_Analysis\reports\pdf\{stem}\{stem}.md` | 始终 |
| 质量报告 | `f:\Financial_Investment_Analysis\reports\pdf\{stem}\quality_report.md` | 始终 |
| 结构化明细 | `f:\Financial_Investment_Analysis\reports\pdf\{stem}\content_list.json` | `--emit-json` |
| 文档模型 | `f:\Financial_Investment_Analysis\reports\pdf\{stem}\document.json` | `--emit-json` |

> 不生成 `assets/`，Markdown 中不含图片引用。

### 8.4 仅质量报告（`--quality-report` 且不加 `--bundle`）

| 产物 | 保存路径 |
|---|---|
| 质量报告 | `f:\Financial_Investment_Analysis\reports\pdf\{stem}.quality_report.md` |
| 正文 Markdown | 仍按 8.2 写入 `reports\pdf\{stem}.md` |

### 8.5 三份验收样本的预期落盘位置

| 样本 | 默认单文件 | `--bundle` / `extract` |
|---|---|---|
| `tests\common\601899_2025年报.pdf` | `reports\pdf\601899_2025年报.md` | `reports\pdf\601899_2025年报\601899_2025年报.md` + `quality_report.md` |
| `tests\common\601899_2025年报-p10-22.pdf` | `reports\pdf\601899_2025年报-p10-22.md` | `reports\pdf\601899_2025年报-p10-22\601899_2025年报-p10-22.md` + `quality_report.md` |
| `tests\common\601899_2026半年报.pdf` | `reports\pdf\601899_2026半年报.md` | `reports\pdf\601899_2026半年报\601899_2026半年报.md` + `quality_report.md` |

### 8.6 质量报告固定章节

1. 任务概览（文件、页数/体积、引擎/档位、模型版本、降级、任务 ID、耗时、API 基址、限额快照、分段策略、重试次数与明细）
2. 汇总（内容块、表格数、不合格表格、跨页合并表、公式、旋转表格、待复核页、疑似乱码页）
3. 页面级质量（页、字符数、图片数、表格、空值率、列一致性、路由、说明）
4. 表格明细（页、行、列、空值率、列一致性、数值占比、合并单元格、判定、原因）
5. 重解析记录
6. 跨页表格合并（本地降级路径固定写"降级路径不执行跨页合并与块排序"）
7. 复核建议
8. 告警
9. 阈值与口径

---

## 九、流程编排（pipeline）

```
阶段一 预检
  profile_pdf：页数、体积、文本层字符、图片数（仅计数）、扫描页、页眉页脚候选、章节边界
  probe_api：配额与限制（仅云端引擎）；超限 → 分段规划或报错

阶段二 解析 → 归一化 → 质检 → 路由 → 页级重解析
  逐段调用 engine.parse → normalize（丢弃图片块）→ Block[]
  quality.scan_document：表格指标 + 页级乱码告警 + 图表页标记
  router.decide：keep / reparse_page / needs_manual_review / drop_boilerplate
  对 reparse_page 页单页重解析（上限 5 页，仅云端）

阶段三 清理 →（仅云端）排序/合并 → 导出
  strip_boilerplate（页眉/页脚/页码）—— 两条路径都执行
  仅云端（degraded=false）：
    sort_blocks（页 → y → x）
    merge_cross_page_tables（列数一致 + 表头相似度 ≥ 0.8 + 页尾接页首）
  本地降级（degraded=true）：跳过排序与跨页合并，按引擎返回顺序直接导出
  render_markdown / write_outputs / 终端回显
```

---

## 十、变更影响清单（已全仓核实，2026-11-11）

### 10.1 影响面总览

| 类别 | 数量 | 引用点 | 处理策略 |
|---|---|---|---|
| 代码 · 重写 | 1 个文件 | — | `pdf_extract.py` 改为 CLI 薄壳 |
| 代码 · 新增 | 14 个文件 | — | `pdf_extract_core/` 内部包 |
| 测试 · 重写 | 2 个文件 | 31 个用例 | 改造 mock 层 + 新增用例 |
| 测试 · 新增 | 1 个文件 | — | 云端引擎 mock 单测 |
| 技能 · 必改 | 28 个文件 | 114 处 + `report_hub` 13 处 | 删除废弃参数与 OCR/pdf-inspector 表述；替换 `report_hub.py` 引用（方案 A） |
| 技能 · 仅核对 | 16 个文件 | 剩余引用 | 命令形式不变，预期零改动 |
| 文档 · 必改 | 4 个文件 | 47 处 | 三份工具指南 + `CLAUDE.md` |
| 文档 · 标注 | 2 个文件 | 34 处 | 乱码修复记录、缓存方案，加"已废弃/已取代"提示 |
| 配置 | 3 个文件 | — | `requirements.txt`、`.env`、`.env.example` |
| 历史归档 · 不改 | `upgrade1.0/`、`research/` | — | 仅存档，不修改 |

> 全仓共 44 个技能文件、299 处 `pdf_extract` 引用；其中 **28 个文件需修改**（27 个含过时能力描述 + `earnings-review/README.md` 的 `report_hub` 引用），其余 16 个只调用命令。

### 10.2 代码模块

| 文件 | 动作 | 具体修改 |
|---|---|---|
| `tools/common/pdf_extract.py` | 重写 | 保留 4 个子命令与旧函数名兼容封装；新增 `extract`/`diagnose`/`usage`；移除 `--force-ocr`、`--ocr-langs`、`_is_garbled_text` 全文判定、整篇 OCR、`pytesseract` 导入 |
| `tools/common/pdf_extract_core/__init__.py` | 新增 | 包入口，导出 `run_*` 高层函数 |
| `tools/common/pdf_extract_core/config.py` | 新增 | Settings 与 `.env` 加载 |
| `tools/common/pdf_extract_core/models.py` | 新增 | Block / PageInfo / Document 等模型 |
| `tools/common/pdf_extract_core/preflight.py` | 新增 | 预检与配额探测 |
| `tools/common/pdf_extract_core/normalizer.py` | 新增 | 三种云端结构 → Block，丢弃图片块 |
| `tools/common/pdf_extract_core/quality.py` | 新增 | 表格指标 + 页级乱码告警 |
| `tools/common/pdf_extract_core/router.py` | 新增 | 页级路由决策 |
| `tools/common/pdf_extract_core/merger.py` | 新增 | 页眉页脚清理、同页重复表格去重、跨页表合并 |
| `tools/common/pdf_extract_core/exporters.py` | 新增 | Markdown / 质量报告 / JSON |
| `tools/common/pdf_extract_core/pipeline.py` | 新增 | 三阶段编排 |
| `tools/common/pdf_extract_core/engines/__init__.py` | 新增 | 引擎工厂 |
| `tools/common/pdf_extract_core/engines/base.py` | 新增 | 引擎协议与异常族 |
| `tools/common/pdf_extract_core/engines/mineru_api.py` | 新增 | MinerU v4 全链路 |
| `tools/common/pdf_extract_core/engines/local.py` | 新增 | PyMuPDF 文本层 + 表格 |
| `tools/common/annual_report_parser.py` | 改注释 | 第 4 行 docstring：`pdf_extract / report_hub.py extract` 改为 `pdf_extract.py`；`cninfo_reports/extracted/` 改为 `reports/pdf/` |
| `tools/a_share/stock_equity.py` | 不改 | 作为 `report_hub` 退场后的 PDF 下载入口，命令 `--download-report --report-type {annual,semiannual,quarterly}` 已在技能文档中替换 |
| `tools/common/report_hub.py` | **不恢复** | 按方案 A 退场，引用改造见 10.4-D |

### 10.3 测试

| 文件 | 动作 | 具体修改 |
|---|---|---|
| `tests/common/test_pdf_extract.py` | 重写 | 现有 25 个用例全部以 `pdf_inspector` 为 mock 对象，改为 mock `engines.get_engine`；保留分类/文本/Markdown/参数校验/异常/退出码用例；删除 OCR 与图片断言；新增乱码告警、路由、跨页合并、导出路径用例 |
| `tests/common/test_pdf_extract_integration.py` | 重写 | 样本改为三份（含 `601899_2025年报-p10-22.pdf`）；`--engine local` 无 Key 可跑；`--engine mineru` 无 Key 时 `skip`；断言产物路径与第 8 章一致 |
| `tests/common/test_pdf_extract_mineru_mock.py` | 新增 | mock HTTP：配额、创建任务、上传、轮询、下载、ZIP 解析、结构回退、异常映射 |
| `tests/common/test_annual_report_parser.py` | 不改 | 仅测试 Markdown 解析，与提取引擎无依赖 |

### 10.4 技能文件 · 必改（28 个，114 处 + `report_hub` 13 处）

统一改法：删除 `--force-ocr`、`--ocr-langs` 参数与"自动乱码检测 + OCR 回退"描述；"基于 pdf-inspector"改为"云端 VLM 解析 + 本地降级"。**命令主体（`python tools/common/pdf_extract.py markdown ...`）保持不变**。

**A. SKILL.md（17 个）**

| 文件 | 待改点 |
|---|---|
| `.trae/skills/financial-data/SKILL.md` | 18 处引用中含 11 处 OCR/pdf-inspector 描述 |
| `.trae/skills/wechat-article/SKILL.md` | 21 处引用中含 6 处 |
| `.trae/skills/management-deep-dive/SKILL.md` | 14 处引用中含 5 处 |
| `.trae/skills/earnings-review/SKILL.md` | 12 处引用中含 6 处 |
| `.trae/skills/earnings-team/SKILL.md` | 12 处引用中含 6 处 |
| `.trae/skills/mid-earnings-review/SKILL.md` | 11 处引用中含 5 处 |
| `.trae/skills/mid-earnings-team/SKILL.md` | 11 处引用中含 5 处 |
| `.trae/skills/garp-earnings-review/SKILL.md` | 10 处引用中含 4 处 |
| `.trae/skills/garp-earnings-team/SKILL.md` | 9 处引用中含 5 处 |
| `.trae/skills/investment-team/SKILL.md` | 8 处引用中含 5 处 |
| `.trae/skills/garp-investment-team/SKILL.md` | 7 处引用中含 2 处 |
| `.trae/skills/mid-management-deep-dive/SKILL.md` | 7 处引用中含 2 处 |
| `.trae/skills/industry-funnel/SKILL.md` | 6 处引用中含 1 处 |
| `.trae/skills/industry-research/SKILL.md` | 6 处引用中含 1 处 |
| `.trae/skills/garp-wechat-article/SKILL.md` | 6 处引用中含 2 处 |
| `.trae/skills/mid-investment-team/SKILL.md` | 6 处引用中含 2 处 |
| `.trae/skills/mid-wechat-article/SKILL.md` | 5 处引用中含 2 处 |

**B. 技能 README（8 个）**

`.trae/skills/{earnings-review, earnings-team, garp-earnings-review, garp-wechat-article, management-deep-dive, mid-earnings-team, mid-wechat-article, wechat-article}/README.md` —— 各 1 处，均为"pdf-inspector + OCR 回退"能力描述。

**C. 工具指南（2 个）**

| 文件 | 具体修改 |
|---|---|
| `.trae/skills/tools-scripts/pdf-extraction.md` | 68 处引用，**整篇重写**：新的子命令、参数表、三种引擎、输出路径（第 8 章）、质量报告说明、无 OCR 声明 |
| `.trae/skills/tools-scripts/common-tools-guide.md` | 1 处工具表描述，去掉 OCR 回退表述 |

**D. `report_hub.py` 引用改造（方案 A，2 个文件）**

`report_hub.py` 不恢复；下述引用改为"`stock_equity.py` 下载 + `pdf_extract.py` 提取"两段式。

| 文件 | 行号 | 原内容 | 改为 |
|---|---|---|---|
| `.trae/skills/earnings-review/README.md` | L64 | 使用 `report_hub.py` 获取年报PDF（ensure） | 使用 `stock_equity.py --download-report` 获取年报 PDF |
| 同上 | L144 | 工具表：`report_hub.py` 统一入口 | 拆为两行：`stock_equity.py`（下载）、`pdf_extract.py`（提取） |
| 同上 | L164 | 链接 `../tools-scripts/report-hub.md` | 改链 `../tools-scripts/pdf-extraction.md`，删除"统一入口/缓存"表述 |
| 同上 | L168–170 | `ensure --report-type annual/semiannual/quarterly` | `python tools/a_share/stock_equity.py --code 601899 --download-report --report-type annual`（半年报/季报同理） |
| 同上 | L175 | 确认 `report_hub ensure` 返回 `success=true` | 确认 `stock_equity.py` 输出的 PDF 路径存在 |
| 同上 | L177、L179 | 首选 `report_hub.py extract`；pdf-inspector + OCR 回退 | 首选 `pdf_extract.py extract`（云端 VLM，无 OCR） |
| 同上 | L183 | `report_hub.py extract --code 002465 --report-type annual` | `python tools/common/pdf_extract.py extract ./cninfo_reports/002465_2025年报.pdf` |
| 同上 | L208、L213、L235 | "必须优先使用 `report_hub.py ensure`" | "必须先使用 `stock_equity.py --download-report` 获取原始 PDF" |
| `证券AI中长期价值成长（GARP）投资研究工作步骤.md` | L500 | 并列 `report_hub.py` / `ensure` / `extract` | 改为 `stock_equity.py`（下载）、`pdf_extract.py`（`extract` 提取） |

> `tools-scripts/report-hub.md` 从未存在，无需删除文件，只需移除引用；`tests/common/test_report_hub.py` 同样不存在，不新建。

### 10.5 技能文件 · 仅核对（16 个，预期零改动）

这些文件只调用 `pdf_extract.py` 命令，未出现 OCR/pdf-inspector 描述；实现时逐条确认参数未被删除即可：

`.trae/skills/financial-data/README.md`、`era-alpha/README.md`、`garp-earnings-team/README.md`、`garp-valuation/SKILL.md`、`garp-valuation/README.md`、`garp-management/README.md`、`industry-funnel/README.md`、`industry-research/README.md`、`garp-investment-team/README.md`、`mid-era-alpha/README.md`、`garp-investment-research/SKILL.md`、`garp-investment-research/README.md`、`mid-management-deep-dive/README.md`、`mid-earnings-review/README.md`、`tools-scripts/annual-report-parser.md`、`证券AI价值投资研究工作步骤.md`。

> GARP 工作步骤文档含 `report_hub.py` 引用，已移入 10.4-D 必改清单。

### 10.6 文档与配置

| 文件 | 引用点 | 具体修改 |
|---|---|---|
| `CLAUDE.md` | 4 处 | L13 通用工具描述、L23 依赖列举（去掉 `pdf-inspector`）、L259 工具表行（改为"云端 VLM + 本地降级"）；"配置文件"段落补充 MinerU 相关键 |
| `docs/A股工具使用指南.md` | 23 处 | §十五整节重写：工具表行、4 个子命令、参数表、输出示例、保存路径、扫描页说明、删除乱码/OCR 小节 |
| `docs/港股工具使用指南.md` | 10 处 | L68 工具表行；§7.5（L652–669）改为新引擎与路径说明，删除"走 OCR 流程"表述 |
| `docs/美股工具使用指南.md` | 10 处 | L67 工具表行；§6.5（L630–647）同上 |
| `docs/dev_docs/A股财报下载与提取统一缓存方案.md` | 21 处 | **正文不改**，顶部加废弃声明："`report_hub.py` 未落地并已退场，本文仅存档；现行流程见《PDF提取模块重构方案》10.9" |
| `docs/dev_docs/PDF提取乱码检测Bug修复记录.md` | 13 处 | **正文不改**，顶部加一行："本记录描述 v1.x 实现，已被《PDF提取模块重构方案》取代，仅作存档" |
| `requirements.txt` | L30–34 | 删除 `pdf-inspector`、`pytesseract`、`pillow`；保留 `pymupdf`（本地引擎）；新增 `httpx`、`beautifulsoup4`。`loguru` / `lxml` 实际未使用，不登记（2026-11-11 核实）。`python-dotenv` 已在 L27，配置模块直接复用 |
| `.env.example` | — | 当前无 PDF/OCR 键；按 7.1 新增全部键（不含 `TESSERACT_PATH`） |
| `.env` | — | 新增同上键，`MINERU_API_KEY` 留空，`PDF_EXTRACT_UPLOAD_ACK=true` |

### 10.7 遗留问题与处置（已决策：方案 A）

1. **`tools/common/report_hub.py` 已删除（提交 `ef8428f`），不再恢复**。现仅剩 `tools/common/__pycache__/report_hub.cpython-312.pyc` 孤儿缓存，随 P0 一并清理。
   - 引用改造清单见 10.4-D；替代流程见 10.9。
   - 配套文件 `tests/common/test_report_hub.py`、`.trae/skills/tools-scripts/report-hub.md` 均不存在，不新建。
2. **输出路径口径不一**：`annual_report_parser.py` docstring 与 `tools-scripts/annual-report-parser.md` 使用 `cninfo_reports/extracted/{stem}.md`，与本次 `reports/pdf/` 约定不同。处理：仅修正文字说明，不改解析逻辑（该模块接收任意 md 路径）。
3. **技能文档重复内联命令块**：缓存方案文档统计 42 个文件、559 处下载/提取命令复制。本次只清理能力描述、废弃参数与 `report_hub` 引用，不统一收敛入口。

### 10.8 变更执行规则

- **禁止全局正则批量替换** 299 处引用；按 10.4 / 10.5 清单逐文件处理，避免误伤历史归档与只调用命令的文件。
- 技能与文档修改走确定性写入范式（读入 → 断言无 BOM / 行尾一致 / 锚点唯一 → 写入 → 回读断言）。
- 每批改完执行校验：在 `.trae/skills`、`docs`、`tools`、`tests` 中检索 `force-ocr|ocr_fallback|ocr_reason|TESSERACT|pytesseract|pdf-inspector`，活跃文件应仅剩"已废弃"说明或历史存档。
- 文档更新与代码实现同批复核，避免"代码改了、技能仍教旧用法"。

### 10.9 `report_hub` 退场后的标准流程（替代原 `ensure` / `extract`）

> **2026-11-12 更新**：本节下载路径与提取落盘已由《[PDF下载与提取统一缓存管理方案](./PDF下载与提取统一缓存管理方案.md)》统一：下载默认落 `reports/pdf/source/a_share/`（保留原文件名），提取默认开启缓存、产物落 `reports/pdf/{stem}__{fingerprint[:12]}/`。下表已按新口径订正，`--report-dir ./cninfo_reports` 写法废弃。

| 步骤 | 命令 | 产物 |
|---|---|---|
| 1. 下载 PDF | `python tools/a_share/stock_equity.py --code 601899 --download-report --report-type annual` | `reports/pdf/source/a_share/{原文件名}.pdf`（`data/pdf/download_index.json` 登记 sha256） |
| 2. 提取 | `python tools/common/pdf_extract.py markdown <pdf> --bundle --emit-json --out-dir reports/pdf` | `reports/pdf/{stem}__{fingerprint12}/{stem}.md` + `quality_report.md` + `extract_meta.json` |
| 3. 目录页定位（两步法） | `python tools/common/pdf_extract.py text <pdf> --pages 0-10`（仅 stdout） | 无落盘 |
| 4. 章节提取 | `python tools/common/pdf_extract.py markdown <pdf> --pages 177-211 --bundle --emit-json` | `reports/pdf/{stem}__{fingerprint12}/`（页范围入指纹，与全量目录并存） |

**缓存语义（2026-11-12 起）**：`report_hub` 退场后一度无缓存，现由统一缓存层接管——下载层按 `sha256` 判定是否重下（`--force-download` 强制重下）；提取层按「源摘要 + 参数」指纹命中目录（`--cache-status` 预检、`--force` 重跑、`--no-cache` 关闭缓存、`--cache-only` 未命中退出码 3）。详见 §14.9。

---

## 十一、实施计划（按依赖顺序，不含时间估计）

| 阶段 | 内容 | 交付物 |
|---|---|---|
| P0 | 拆包骨架：config / models / engines 协议 / CLI 薄壳（旧命令先走本地引擎，保证可运行） | 结构落地，旧测试改造后可通过 |
| P1 | 本地引擎：PyMuPDF 文本层 + 表格 HTML + 页级统计 + 乱码告警 | 无 Key 状态下三份样本全流程跑通，产物与质量报告按第 8 章路径落盘 |
| P2 | 云端引擎：v4 全链路（配额、创建、上传、轮询、下载）+ 分段解析 | 请求/轮询/下载/归一化 mock 单测通过；Key 到位后可端到端运行 |
| P3 | 质量/路由/合并/重解析：quality、router、merger、pipeline | `quality_report.md` 可产出 |
| P4 | CLI 兼容层：四个旧子命令字段映射、`extract` / `diagnose` / `usage`、`--bundle` | JSON 契约回归通过 |
| P5 | 测试：重写 2 个测试文件 + 新增云端 mock 单测 | 全量测试通过 |
| P6 | 文档同步（按第 10 章清单）：技能 28 个文件（含 `report_hub` 引用改造）→ 三份工具指南与 `CLAUDE.md` → `requirements.txt` / `.env` → 清理孤儿 `report_hub.pyc` | 活跃文件无过时参数、OCR 表述与 `report_hub` 引用 |
| P8（v9 追加，接 P7） | 云端重试：`engines/mineru_api.py` 的 `_request`（重试循环 + 指数退避 + 抖动 + 阶段化判定）与 `_send`（单次请求）、`config.py` 六个重试配置项、CLI 三个覆盖参数、`meta.retry_*` 与质量报告 | A7 通过：mock 500/429/轮询 403 在 3 次内成功、401 与 422 不重试、耗尽后按引擎策略降级或报错 |

---

## 十二、风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| **未配置 `MINERU_API_KEY`** | 云端主引擎不可用，默认体验退回本地（当前调试期的既定状态） | `auto` 自动降级本地并标记 `degraded=true`；`diagnose` 明确提示；Key 到位后仅改 `.env` 即可切换（见 13.2） |
| **财报外发合规** | 财务原始 PDF 上传第三方 | 代码安全默认 `PDF_EXTRACT_UPLOAD_ACK=false` 硬拦截；本项目 `.env` 已按确认置 `true`，新环境部署时需显式开启或加 `--ack-upload` |
| 大文件超限（>200 页 / >200 MB） | 云端拒绝 | 预检硬校验 + `--allow-chunking` 按章节边界分段；80 MB / 352 页样本需分 2 段 |
| 服务端结果结构变更 | 解析失败 | `layout.json` → `middle_json` → `content_list(_v2)` 四级回退；结构异常抛 `EngineSchemaError` |
| 云端瞬时故障（5xx / 429 / 轮询 403） | 单次失败即降级或报错，浪费已上传的配额 | 指数退避重试最多 3 次（§5.1.2）；403 仅轮询阶段重试，避免掩盖凭证问题 |
| 云端耗时/成本 | 单份年报数十秒到数分钟 | 支持 `--page-range` 增量解析；本地引擎作为零成本兜底 |
| 不提取图片导致图表页信息缺失 | 纯图表页只有页级统计 | 质量报告标记 `needs_manual_review`，提示人工查阅原始 PDF |
| 本地降级仍有乱码 | 降级结果不可直接采信 | `garbled_pages` 明确列出，`degraded=true`；调用方按告警决定是否改用云端（无 OCR 兜底） |
| 旧调用方依赖 `ocr_fallback` / `ocr_reason` | 字段删除后解析报错或取值缺失 | 一次性搜索仓库内引用点并同步修改；技能文档与测试同步清理 |
| **技能文档面广（44 文件 / 299 处引用）** | 批量替换误伤历史归档或只调用命令的文件 | 严格按 10.4（28 个必改）/ 10.5（16 个仅核对）分档处理；禁止全局正则；改后跑关键词校验 |
| **`report_hub.py` 缺失（已决策方案 A）** | 技能仍教用户调用不存在的模块 | 按 10.4-D 逐处替换为 `stock_equity.py` 下载 + `pdf_extract.py` 提取；替代流程见 10.9；同步把缓存方案文档标注为存档 |

---

## 十三、已确认事项与无 Key 调试约定

| 编号 | 事项 | 结论 |
|---|---|---|
| 1 | MinerU API Key | **暂不赋值**。先在无 Key 状态下把本地降级链路调试通过；云端引擎以 mock 单测覆盖，Key 到位后再做端到端验收 |
| 2 | 外发确认 | `PDF_EXTRACT_UPLOAD_ACK=true`，写入 `.env` 与 `.env.example` |
| 3 | 验收样本 | `tests\common\601899_2026半年报.pdf`、`tests\common\601899_2025年报-p10-22.pdf`、`tests\common\601899_2025年报.pdf`；暂不验证港股繁体 / 美股英文样本 |

### 13.1 无 Key 期间的调试约定

- `PDF_EXTRACT_ENGINE=auto` 在缺少 Key 时固定走 `local`，响应 `degraded=true`，`warnings` 含 `MINERU_API_KEY 未配置，已降级本地引擎`。
- 验收以"流程可跑通 + 产物按第 8 章路径落盘 + 质量报告可读"为准，不评判表格还原度。
- 云端引擎的创建/上传/轮询/下载/归一化由 mock 单测覆盖（`tests/common/test_pdf_extract_mineru_mock.py`）。
- 三份样本的本地产物写入 `reports/pdf/`，可作为后续云端结果的对照基线。

### 13.2 后续赋值 Key 的步骤（无需改代码）

1. 在 MinerU 开放平台申请 API Key。
2. 编辑仓库根 `.env`，写入 `MINERU_API_KEY=<key>`（`PDF_EXTRACT_UPLOAD_ACK` 保持 `true`）。
3. 验证配额：`python tools/common/pdf_extract.py usage`。
4. 验证引擎路由：`python tools/common/pdf_extract.py diagnose tests/common/601899_2026半年报.pdf`，`engine` 应为 `mineru`。
5. 端到端复跑：`python tools/common/pdf_extract.py extract tests/common/601899_2025年报-p10-22.pdf`，检查 `reports/pdf/601899_2025年报-p10-22/` 下正文与 `quality_report.md`。

### 13.3 已确认：`report_hub.py` 采用方案 A（不恢复）

| 项目 | 结论 |
|---|---|
| 模块 | `tools/common/report_hub.py` 不恢复，保持删除状态 |
| 下载入口 | 改为 `python tools/a_share/stock_equity.py --code {code} --download-report --report-type {annual/semiannual/quarterly}` |
| 提取入口 | 改为 `python tools/common/pdf_extract.py extract <pdf>` |
| 引用改造 | 按 10.4-D 逐处替换（`earnings-review/README.md` 13 处、GARP 工作步骤 L500） |
| 死链处理 | `tools-scripts/report-hub.md` 未被引用为文件，只在 README L164 有链接，改指 `pdf-extraction.md` |
| 缓存 | 不新增缓存层；PDF 由 `--report-dir` 复用，提取结果以输出文件为产物（见 10.9） |
| 存档 | `docs/dev_docs/A股财报下载与提取统一缓存方案.md` 顶部加废弃声明，正文保留 |

> 本节结论已并入第 10 章清单，无剩余待确认事项，可进入 P0。

---

## 附：与参考实现的差异（落地适配）

| 维度 | 参考实现 | 本方案 | 原因 |
|---|---|---|---|
| 入口 | `main.py` + `src/pdf_extract/` 包 | `tools/common/pdf_extract.py` + `pdf_extract_core/` | 保持 65 个技能文档的既有调用路径 |
| CLI | `extract` / `diagnose` / `usage` | 旧四命令 + 新三命令 | 兼容优先 |
| 输出 | 固定目录包 | 默认单文件，`--bundle` 目录包 | 兼容 `reports/pdf/{stem}.md` 既有消费方 |
| 图片 | 导出 `assets/` 并在 Markdown 引用 | **不提取图片**，仅保留页级计数 | 本次需求明确排除图形内容 |
| 配置 | pydantic-settings，`.env` 前缀 `PDF_EXTRACT_` | 同语义，改用 `dataclass` + 已有 `python-dotenv` | 不再新增依赖，与仓库现有 `anysearch.py` / `em_gate.py` 机制一致 |
| 日志 | loguru 输出 stderr | 同 | stdout 仅保留 JSON，避免污染调用方解析 |
| 乱码 | 依赖云端 VLM | 云端 VLM + 本地降级页级告警 | 降级路径也需明确告知结果可信度 |

---

## 十四、实施状态（2026-11-11）

| 阶段 | 状态 | 说明 |
|---|---|---|
| P0 | 完成 | 核心包骨架 + 本地引擎 + CLI 薄壳；三份紫金矿业样本跑通 |
| P1 | 完成 | 13 页 / 3 页 / 352 页样本本地全流程通过，产物按第 8 章落盘 |
| P2 | 完成 | MinerU v4 全链路 + 分段 + 归一化；Mock 27 例 + 真实链路三样本验收通过（§14.6） |
| P3 | 完成 | 质量报告、乱码告警、页眉页脚清理已生效 |
| P4 | 完成 | 旧四命令 + `extract` / `diagnose` / `usage` 契约回归通过 |
| P5 | 完成 | `pytest tests/common -k pdf_extract` → **90 passed**（其中云端 Mock 27 例，其余为本地/Mock 补充用例） |
| P6 | 完成 | 28 个技能/README、3 份工具指南、`CLAUDE.md`、两份存档声明、`requirements.txt`、孤儿 `report_hub.pyc` 已处理 |
| P7 | 完成 | v8 补齐：CLI 12 参数、JSON 8 字段、`--quality-report` 写正文、质量报告 9 章节、`preflight.profile_pdf` / `plan_chunks`、章节边界分段、页级重解析、`task_id`、乱码判据 3 口径；本地降级不读分段/重解析配置；**§8.6 缺失字段补齐 + 模块落点对齐 §3.1/§9（见 §14.4）**；**审计补漏：auto 云端失败降级、`EngineSchemaError`（见 §14.5）**；**真实链路验收见 §14.6**；**报告口径修正与同页表格去重见 §14.7** |
| P8 | 完成 | v9 增补：云端每请求指数退避重试（§5.1.2），`_request` 重试循环 + `_send` 单次请求、6 个环境变量、3 个 CLI 参数、`meta.retry_count` / `meta.retries`、质量报告重试明细；**验收见 §14.8** |

### 14.1 落地后的接口事实（与正文个别表述的差异）

| 项 | 正文表述 | 实际实现 |
|---|---|---|
| `--page-range` | 1 基、与 `--pages` 互斥 | 已按此实现 |
| `--bundle` | 始终写正文 | 已按此实现（`--bundle` 隐含写 Markdown） |
| `--quality-report` | 额外输出质量报告 | 已实现，且单独使用时也写正文（`write_md = save_md or bundle or quality_report`） |
| `extract` stdout | 回显 Markdown | 输出 JSON 摘要，`data.content` 默认携带正文；`--quiet` / `--no-print` 置空正文 |
| `all` 的 `--bundle` / `--emit-json` / `--quality-report` | 同 `markdown` | **v8 已支持** |
| `detect --engine` | 支持 | 已支持，输出 `engine` / `degraded` / `section_source` / `repeated_lines_count` |
| `diagnose` | 预检 + 配额探测 | 已输出 `profile_pdf` 全量字段与 `planned_chunks` 预览，不上传 |
| `requirements.txt` | 新增 httpx / loguru / bs4 / lxml | 实际仅需 httpx + beautifulsoup4（HTML 解析走标准库 `html.parser`，未引入 lxml / loguru） |

### 14.2 v7 修订：降级路径不参与版面精修（2026-11-11）

| 项 | v6 口径 | v7 口径 |
|---|---|---|
| 块排序 `sort_blocks` | 全路径执行 | **仅云端**执行；本地降级跳过 |
| 跨页表格合并 `merge_cross_page_tables` | 全路径执行 | **仅云端**执行；本地降级跳过，`Document.merges` 为空 |
| 页眉页脚/页码清理 `cleanup_blocks` | 全路径执行 | 保持全路径执行（纯文本行级过滤，零版面成本） |
| A3 表格数量/列一致性 | 全路径验收 | **仅云端验收**；本地降级只记录指标，不设门槛 |
| 页面空间统计 | 含「跨页合并表」计数 | 本地降级该计数固定为 0，并在质量报告注明未执行 |

> 依据：降级路径的存在意义是"无 Key 时仍能拿到可读文本"，而非复刻云端版面还原度。跨页合并与块重排序属于高成本版面重建，放在降级路径既拖慢大文档（352 页实测 +62s），也无法保证正确性，故按本条退出降级链路。

### 14.3 v8 修订：分段与页级重解析仅云端生效（2026-11-11）

| 能力 | 云端 `engine=mineru` | 本地降级 `engine=local` | 代码落点 |
|---|---|---|---|
| `allow_chunking` | 生效：超单段上限时按章节边界切段；关闭且超限 → `EngineQuotaError` | **不读取** | `engines/mineru_api.py::_plan_ranges` |
| 章节边界来源 | `preflight.profile_pdf` 的 TOC / 标题候选；无边界等页数硬切 | **不读取** | `preflight.profile_pdf` / `engines/mineru_support.plan_ranges_by_sections` |
| `allow_reparse` / `max_reparse_pages` | 生效：仅对路由为 `reparse` 的页单页重解析，受上限约束 | **不读取**，`reparse_pages` 恒为空 | `engines/mineru_api.py::_reparse_invalid_pages` |
| `task_id` | 记录 `batch_id`（多段以逗号连接） | 恒为空串 | `ExtractionResult.task_id` |

**状态（2026-11-11 复核）**

1. 云端真实链路端到端验收**已完成**：A1 乱码抽检（p10–p22、p178–p212）与 A3 表格列一致性均通过，见 §14.6。
2. 章节边界取 TOC 优先、标题正则兜底；**352 页全量分段已于 2026-11-11 实测通过**（2 段、`task_id` 逗号聚合、页码连续，见 §14.6）。该样本无 TOC（`section_source=heading`），标题候选被 `min_chunk` 过滤后等价硬切；TOC 覆盖率结论为 0%（无 TOC 可覆盖），阈值维持不变。

> 降级路径不读取上述三项配置已由 `test_local_engine_ignores_chunk_and_reparse_settings` 锁定；云端分段与重解析行为由 `httpx.MockTransport` 单测覆盖（`test_section_boundary_chunking` / `test_chunking_disabled_over_limit_raises` / `test_reparse_invalid_page_in_cloud`）。

### 14.4 v8 补充：§8.6 报告字段补齐与模块落点对齐（2026-11-11）

**报告字段（§8.6 缺失项，已补齐）**

| 章节 | 新增字段 | 数据来源 |
|---|---|---|
| 1 任务概览 | 文件体积 / 解析档位 / API 基址 / 限额快照 / 分段策略 | `Path.stat().st_size`、`Settings.tier`、`settings_snapshot.base_url`、`settings_snapshot.limits`、`settings_snapshot.chunks` |
| 2 汇总 | 内容块数 / 公式数 / 旋转表格数 | `len(doc.blocks)`、`block.type == "equation"`、`block.is_table and block.rotated` |
| 4 表格明细 | 数值占比 / 合并单元格 / 原因 | `TableMetrics.numeric_ratio`（千分位 / 百分号 / 货币符号 / 括号负数）、`_count_merged`（`rowspan`/`colspan` ≥ 2）、`table_records.reason` |

- 本地路径第 1 章「分段策略」固定为“不适用（本地整篇读取）”，与 §14.3 口径一致。
- 旋转表格依赖 `Block.rotated`：本地引擎按 `page.rotation` 填充；云端归一化暂无旋转字段，云端该计数通常为 0（报告如实展示）。
- 字段渲染由 `test_quality_report_includes_v8_extra_fields` / `test_table_metrics_numeric_ratio_and_merged_cells` 锁定。

**模块落点（§3.1 / §9）**

| 能力 | 落点 | 说明 |
|---|---|---|
| 引擎选择 `decide` | `router.py` | 不变 |
| 页级路由 `needs_manual_review` / `reparse_page` / `route_page` | `router.py` | `quality.page_metrics` 改为调用 `router.route_page`，判定口径单一出口 |
| 页眉页脚清理 `drop_boilerplate` | `router.py`（委托 `merger.cleanup_blocks`） | `pipeline.run` 统一经此入口调用 |
| 页级重解析回填 `apply_page_reparse` | `merger.py` | `mineru_api._reparse_invalid_pages` 改为提交替换集，不再就地拼块 |
| 阶段一预检 `profile_pdf` | `pipeline._stage_one_profile` → `engine.extract(..., profile=...)` | 仅 `engine=mineru` 执行；预检异常退化为 `None`，由云端引擎按等页数硬切兜底 |
| 本地引擎 `extract` | `engines/local.py` | 新增 `profile=None` 形参并显式忽略；表格块按 `page.rotation` 标记 `rotated` |

### 14.5 v8 审计补漏（2026-11-11）

| 项 | 方案要求 | 本轮修正 |
|---|---|---|
| `auto` 云端失败降级 | §4.2：网络不可达 / 配额不足 / 云端任务失败也应启用本地降级 | `pipeline.run` 捕获 `EngineError`，`engine=auto` 时本地重试并置 `degraded=true` / `degraded_reason`、首条告警写明原因；`engine=mineru` 仍直接抛错（`test_auto_cloud_failure_falls_back_to_local` / `test_forced_mineru_cloud_failure_raises`） |
| 结构异常独立异常 | §5.1：鉴权 / 配额 / 超限 / 结构异常分别抛独立异常 | `engines/base.py` 新增 `EngineSchemaError(EngineError)`；ZIP 损坏、缺少结果文件、JSON 非法统一使用该类 |
| 表格明细列序 | §8.6 第 4 章：空值率 → 列一致性 → 数值占比 → 合并单元格 | 报告表头与数据列已按此顺序输出 |
| `all` 顶层 JSON | §6.4：`markdown` / `all` 均含 `quality_report` | `run_all` 顶层新增 `quality_report`（`data.markdown.quality_report` 保留） |
| 技能文档降级口径 | 与实际实现一致 | `tools-scripts/pdf-extraction.md` 更正降级触发条件与强制云端语义 |
| 云端链路 Mock 覆盖 | §2.2 排除云端实跑，其余需 Mock 验证 | `FakeMineruServer` 支持体积超限、创建 5xx、轮询传输失败、ZIP 缺载荷/坏包；新增 9 例覆盖配额/网络/超时后失败/任务 failed/探测降级/`content_list_v2` 回退/`EngineSchemaError`/云端快照入报告 |

回归：`pytest tests/common -k pdf_extract` → **86 passed**（Mock 27 例）。

### 14.6 云端真实链路验收（2026-11-11，API Key 已配置）

| 样本 | 页数 | 表格数 | 无效表 | 最小列一致性 | 最大空值率 | 乱码页 | 待复核页 | 耗时 | 任务 ID |
|---|---|---|---|---|---|---|---|---|---|
| `601899_2026半年报.pdf` | 3 | 1 | 0 | 1.0 | 0.0 | 0 | 0 | ~20 s | `a0c66519…` |
| `601899_2025年报-p10-22.pdf` | 13 | 18 | 0 | 1.0 | 0.1 | 0 | 0 | 45.7 s | `53ce3f9a…` |
| `601899_2025年报.pdf`（p178–p212） | 35 | 56 | 0 | 1.0 | 0.1944 | 0 | 0 | 75.2 s | `d6f8ef25…` |
| `601899_2025年报.pdf`（全量 1–352，2 段） | 352 | 423 | 2 | 1.0 | 0.3399 | 0 | 12 | 471.6 s | `6475fc65…`,`58b3fa04…` |

- **A1 通过**：三份样本 `garbled_pages=[]`、`review_pages=[]`；p10–p22 与 p178–p212 抽检无错语系字符、无列串行；28 张表含 `rowspan`/`colspan` 且展开后列数对齐。全量 352 页 `garbled_pages=[]`。
- **A3 通过**：13 页样本 18 张（≥18）；56 张财务附表最小列一致性 1.0（≥0.80），最大空值率 0.1944（<0.30）。全量 423 张表**列一致性最低 1.0**，仅 p326 / p327 两张空值率 0.3399 超阈值，已写入第 5 章重解析记录，重解析后仍不达标故保留原结果。
- **A4 通过**：云端 Markdown 无 `![...]()`、目录无 `assets/`。
- **分段端到端通过（2026-11-11 补跑）**：352 页 > 单段上限 200，报告第 1 章为「2 段（按章节边界）」，`task_id` 为两个 UUID 逗号聚合，页码 1–352 连续、无缺口/重复。另用 222 页合成件（7.8 MB）独立复验：2 段、222/222 页连续，表格 74 张全部合格。
- **首次 403 属瞬时故障**：首次全量在轮询阶段返回 403，`auto` 自动降级本地（127.9 s、`degraded=true`、17 页无文本层）；随后重试成功。同文件 20 页与 200 页单段均成功，可排除文件体积（79.9 MB）与单段页数上限。
- **TOC 现状**：该 PDF 无书签/TOC，`section_source=heading`，标题候选 226 个但均不满足 `min_chunk = limit // 2` 约束，实际切点 p200 等价于等页数硬切；TOC 覆盖率 0%，阈值无需调整（仅对有 TOC 的文档走 TOC 优先）。
- **配额接口现状**：真实环境 `GET /api/v4/usage` 返回 404（v4 未开放该接口），`usage` 命令输出 `available=false` + 原因；提取流程仅记录告警「配额探测失败，未校验上传限制」，不阻断解析。
- 备注：页级「字符数」只统计文本块，纯表格页显示 0 由「表格数」体现，不影响 `keep` 路由；MinerU 页内图片仅计数、不落盘。

### 14.7 报告口径修正与表格去重（2026-11-11）

| 项 | 修正 |
|---|---|
| 文本页标签 | 本地引擎保留「文本层页数」（PDF 原生文本层）；云端改为「有文本页数」（VLM 识别文本），避免把识别结果误读为源 PDF 文本层 |
| 文档分类口径 | 抽样提取（`len(pages) < page_count`）时标注「（按参与页推断）」，避免被读成全文分类 |
| 第 9 章口径 | 新增「文本页口径」「文档分类口径」两行，写明两种引擎的判定依据 |
| 同页表格去重 | 新增 `merger.deduplicate_tables`：同页且 HTML（忽略空白）或 rows 序列完全相等才剔除，保留首张；`pipeline.run` 在两引擎分支前调用，同步 `PageInfo.table_count` 并写告警「已剔除 N 张同页重复表格」 |
| 文档同步 | `docs/A股工具使用指南.md` 的报告章节由「五章」更正为「九章」、乱码判据同步为四类现行口径；`.trae/skills/tools-scripts/annual-report-parser.md` 的示例路径由 `cninfo_reports/extracted/` 更正为 `reports/pdf/` |
| 回归 | `pytest tests/common -k pdf_extract` → **90 passed**；年报 `content_list.json` 重放去重 `56 → 56`（`dropped={}`，p179 两张表数值不同，非重复输出） |

### 14.8 v9 增补：云端指数退避重试（P8，2026-11-12）

| 项 | 落地事实 |
|---|---|
| 退避参数 | `Settings` 新增 `retry_max_attempts=3` / `retry_base_delay=2.0` / `retry_max_delay=30.0` / `retry_backoff_factor=2.0` / `retry_jitter=0.2` / `retry_status_codes=(408,425,429,500,502,503,504)`；`retry_delay(n)=min(base×factor^(n-1), max_delay)×(1±jitter)` |
| 重试范围 | `MineruEngine._request` 拆为「重试循环」+ `_send`（单次请求与传输异常翻译）；配额探测、创建任务、上传、轮询单次请求、下载均经过；**不做整段或整任务重跑** |
| 重试判定 | 传输层 `EngineTimeoutError` / `EngineNetworkError` 重试；状态码命中 `retry_status_codes` 重试；**轮询阶段 403** 重试（`_POLL_403_ACTIONS`）；429 优先采用 `Retry-After`（受 `max_delay` 约束）；创建/上传 401/403、400/404/413/422、`EngineSchemaError` 不重试 |
| 耗尽行为 | 异常携带 `retry_exhausted=True` 与 `retries`；429 → `EngineQuotaError`，其余 → `EngineNetworkError`；`pipeline` 降级时透传重试记录并置 `degraded_reason="cloud_retry_exhausted"`；`engine=mineru` 直接报错（退出码 1） |
| 可观测性 | 每次重试输出 `logging.warning("云端请求失败（阶段=%s，%s），%.1f s 后第 %d/%d 次重试")`；JSON `meta.retry_count` / `meta.retries[{stage,attempt,status,delay_s,error}]`；质量报告第 1 章新增「重试次数」「重试明细」 |
| 配置入口 | `.env.example` 六个变量；CLI `--retry-attempts` / `--retry-base-delay` / `--no-retry`（后两者与前者的互斥组）；本地引擎不读取任何重试配置（延续 §5.1.1 隔离） |
| 与轮询保护的关系 | 轮询层「连续失败 5 次」保护保留，与每请求重试并存；原有 Mock 用例显式 `retry_max_attempts=0` 以隔离两层；默认配置下重试等待计入 `poll_timeout` 预算（默认 3600 s，影响可忽略） |
| 测试 | `pytest tests/common -k pdf_extract` → **101 passed**；新增 11 例覆盖退避序列与上限、5xx 后成功、耗尽标记、401 不重试、轮询 403 与创建 403 区分、429→配额、传输异常重试、CLI 覆盖、JSON 字段、报告明细 |
| 真实链路 | 未做人为故障注入（无法稳定构造服务端 5xx）；A7 由 Mock 覆盖；轮询 403 的实际依据为 2026-11-11 全量样本首轮 403 后重试成功（§14.6） |

### 14.9 统一缓存管理落地（2026-11-12）

> 依据：《[PDF下载与提取统一缓存管理方案](./PDF下载与提取统一缓存管理方案.md)》v8（§0.2 / §11.8 / §11.9）。

| 项 | 落地事实 |
|---|---|
| 提取缓存 | 新建 `tools/common/pdf_extract_core/cache.py`：`build_fingerprint`（缓存键 `v=1`）、`check_hit`（12 类原因）、`build_meta` / `write_meta` / `read_meta`、`upsert_index`、`acquire_lock`；默认启用（`PDF_EXTRACT_CACHE_ENABLED=true`、`TTL=0`） |
| 产物布局 | `reports/pdf/{stem}__{fingerprint[:12]}/`：`{stem}.md`、`quality_report.md`、`extract_meta.json`；`--emit-json` 时附 `content_list.json` / `document.json`。`{stem}` 优先业务键（`data/pdf/download_index.json` 反查），否则源文件名 |
| CLI | 新增 `--force` / `--no-cache` / `--cache-status` / `--cache-only`；JSON 增 `cache` 对象（`enabled/hit/reason/fingerprint/target_dir/meta_path/created_at/source_sha256`）；`--cache-only` 未命中退出码 3 |
| 下载层 | `stock_equity.py`：默认目录 `reports/pdf/source/a_share/`、保留原文件名、`data/pdf/download_index.json`（`code|year|report_type` → 路径 + sha256 + size）、`{name}.pdf.part` 原子替换、同名不同 sha 加 `__{sha8}`、`--force-download`；`cninfo_reports/` 旧口径退场 |
| 并发 | `data/.locks/pdf_extract_{fingerprint}.lock`（`O_CREAT|O_EXCL`），取锁后二次探测；陈旧锁按 `max(60, timeout)` 回收 |
| 配置 | `.env` / `.env.example` 新增 `PDF_EXTRACT_CACHE_ENABLED` / `PDF_EXTRACT_CACHE_TTL_DAYS` / `PDF_EXTRACT_LOCK_TIMEOUT` / `PDF_EXTRACT_CACHE_ROOT` 与 `PDF_DOWNLOAD_ROOT`；测试隔离用 `PDF_EXTRACT_CACHE_ROOT` / `PDF_EXTRACT_LOCK_DIR` / `PDF_DOWNLOAD_INDEX` |
| 测试 | 新建 `tests/common/test_pdf_cache.py`（15 例）；`test_pdf_extract.py` 增 5 例 CLI 缓存用例；`test_pdf_extract_integration.py` 增 3 例 + `isolate_cache` fixture；`test_stock_equity.py` 增下载层离线用例 |
| 文档 | `pdf-extraction.md`（§1.1 前置三步、`extract_meta.json` 字段、退出码 3）、`docs/A股工具使用指南.md` §五/§十七、`CLAUDE.md` 工作规范、30+ 技能文档路径与命令行改写 |
| 偏差 | ① 集成测试新增 `isolate_cache` fixture（方案 §11.5 称无需新增，实际不隔离索引与锁目录会跨用例串扰）；② `extract_meta.json` 的 `result` 额外记录 `pdf_type`，不参与命中判定 |
