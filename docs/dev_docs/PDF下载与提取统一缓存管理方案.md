# PDF 下载与提取统一缓存管理方案

> 对象：`tools/a_share/stock_equity.py`（下载层）、`tools/common/pdf_extract.py` + `tools/common/pdf_extract_core/`（提取层）、`.trae/skills/`（使用层）
> 状态：**v8 · 已实施完成**（2026-11-12 完成 P0~P4，执行记录见 §11.9）
> 撰写日期：2026-11-11
> 当前版本：v8（版本号规则、修订记录与变更控制见 §0）
> 前置方案：[PDF提取模块重构方案-云端VLM与本地降级.md](./PDF提取模块重构方案-云端VLM与本地降级.md)（v8，已完成）

---

## 〇、版本管理

### 0.1 版本号规则

| 变更类型 | 版本位 | 实例 |
|---|---|---|
| 目标、范围、缓存键（§4.1 的 `v`）、产物布局变化 | **主版本** vX | 统一带指纹目录包 → v2 |
| 设计细节、文件清单、测试用例调整，不影响已有缓存键 | 次版本 vX.Y | 补充测试用例 |
| 措辞、错别字、链接修正 | 修订 vX.Y.Z | — |

### 0.2 修订记录

| 版本 | 日期 | 状态 | 变更摘要 | 缓存键 | 产物布局 |
|---|---|---|---|---|---|
| v1 | 2026-11-11 | 已取代 | 初稿：三层缓存、fingerprint、并发锁、下载索引 | 建立 `v=1` | `{stem}` 与 `{stem}__{fp}` 双形态 |
| v2 | 2026-11-11 | 已取代 | 放弃旧版兼容：删除 legacy 迁移、删除同名+体积判断、统一带指纹目录包 | 不变 | 改为单一 `{stem}__{fp}` |
| v3 | 2026-11-11 | 已取代 | 增加版本管理（本节）、schema 版本联动、变更控制清单 | 不变 | 不变 |
| v4 | 2026-11-11 | 已取代 | 明确下载原文统一存储路径 `data/pdf/files/{market}/`，`cninfo_reports/` 退出使用 | 不变 | 不变 |
| v5 | 2026-11-11 | 已取代 | 下载原文改存 `reports/pdf/source/{market}/`，与提取产物同区 | 不变 | 不变 |
| v6 | 2026-11-11 | 已取代 | 源 PDF 保留原链接文件名；业务键改由索引维护，产物目录 stem 仍用业务键 | 不变 | 不变 |
| v7 | 2026-11-11 | 已取代 | 按统一布局复查清单：补 4 个遗漏文件（两个测试、`.gitignore`、旧方案文档）、3 处行数修正、归档文件列入不改动、补 `reports/{公司名}/` 存量 PDF 处理 | 不变 | 不变 |
| v8 | 2026-11-11 | **设计已确认** | 落实 §12 六项结论：默认开缓存、TTL=0、放弃兼容、不执行清理、不记配额估算、接受索引反查 | 不变 | 不变 |
| v8-实施 | 2026-11-12 | **已完成** | 状态回填：P0~P4 全部落地并通过测试，执行记录与 3 项偏差见 §11.9；设计未变更 | 不变 | 不变 |

### 0.3 状态流转

```
草稿 → 待审核 → 已批准 → 开发中（P0~P4）→ 已完成
```

- **只有"已批准"状态可进入开发**；每个阶段完成后回填 §11.8 与本节状态。
- 审核意见导致设计变更时，先改文档并升版本，再更新状态；不在开发过程中直接改设计。
- 状态行位于文件头，任何版本变更都必须同步该行。

### 0.4 文档版本 / 工具版本 / 元数据版本

| 版本载体 | 取值位置 | 变更触发 |
|---|---|---|
| 文档版本 | 本文件 §0.2 | 任何设计变更 |
| 工具版本 | `meta.tool_version`（如 `pdf_extract/2.0`） | 代码行为变化 |
| 元数据 schema | `meta.schema_version`（当前 `1`） | meta 字段增删或语义变化 |
| 缓存键 | §4.1 `canonical["v"]`（当前 `1`） | 参与指纹的字段增删或语义变化 |

联动规则：

1. `schema_version` 与实现常量不一致 → 直接 miss(`schema_mismatch`)，**不做向下兼容解析**；
2. 缓存键 `v` 变更 → 所有旧产物自然失效，无需清理脚本；
3. 文档升主版本时，必须至少命中「`schema_version` / 缓存键 `v` / 产物布局」之一，并在 §3.2 与 §4.1 同步；
4. 三者均不变、仅调整章节编号或措辞 → 按次版本或修订处理。

### 0.5 变更控制清单（提交设计变更前逐项核对）

- [ ] 是否改动 §4.1 `canonical` 的字段集合或语义？→ 是：`v` +1，文档升主版本
- [ ] 是否改动产物目录名或文件名（§3.1）？→ 是：文档升主版本
- [ ] 是否改动 CLI 参数语义或退出码（§6.3 / §6.5）？→ 是：文档升主版本
- [ ] 是否改动 `extract_meta.json` 字段（§3.2）？→ 是：`schema_version` +1
- [ ] 仅文件清单、测试用例、措辞调整？→ 次版本或修订
- [ ] 变更后是否回填 §0.2 修订记录与文件头状态行？

### 0.6 归档

- 文件路径固定为 `docs/dev_docs/PDF下载与提取统一缓存管理方案.md`，历史版本由 git 承载，**不保留 `_v1` / `_v2` 副本**，避免技能文档引用多份路径。
- 已批准版本在 §0.2 标注批准日期；被取代的版本保留行记录，不删除。

---

## 一、审计结论（现状核对）

结论：**三层中只有下载层实现了「粗粒度」去重，提取层与使用层完全没实现；且三层之间没有共享的事实来源（索引/元数据），无法互相告知"这份 PDF 已经处理过"。**

| 层 | 期望行为 | 实际实现 | 判定 |
|---|---|---|---|
| 下载层 | 下载前先查本地是否已有该 PDF | `stock_equity.py` L849-864：同名文件存在且体积 ≥ 类型阈值（年报/半年报 >1MB、季报 >100KB）即跳过；过小删后重下 | **部分实现** |
| 提取层 | 提取前先查是否已有提取产物 | `pdf_extract.py` 全文只有 L154 的「输入 PDF 是否存在」与 L668 的体积统计，**无任何产物存在性判断、无 `--force`、无跳过分支**；每次调用都重新走引擎并覆盖输出 | **未实现** |
| 使用层 | 调用方先查已有产物再决定是否提取 | 12+ 个技能直接写 `python tools/common/pdf_extract.py markdown ... --bundle --emit-json --out-dir reports/pdf`，无前置检查、无"已有则直接读"约定 | **未实现** |
| 索引/元数据 | 能回答"这份年报提取过没有、用的什么参数" | `data/` 有 `a_share`、`hk_stock`、`us_stock`、`search_raw`、`geo_policy` 等缓存，**无任何 PDF 相关缓存目录或索引**；产物目录内无元数据文件 | **未实现** |

### 1.1 已完成的部分（下载层）

```python
# stock_equity.py L849-864
min_full_size = self._get_min_full_report_size_kb(report_type) * 1024
if os.path.exists(pdf_path):
    file_size = os.path.getsize(pdf_path)
    if file_size >= min_full_size:
        ...  # 跳过下载
        return pdf_path
    else:
        os.remove(pdf_path)  # 过小视为摘要版，删后重下
```

可用但不足：

- 只按**文件名 + 体积**判断，同名不同版本（更正后的年报）会被误判为已下载；同内容改了名字会被重复下载。
- 默认落盘 `./cninfo_reports`，与 `reports/pdf` 无关联，**提取层看不到下载层的判断依据**。
- 直接写目标路径，下载中断会留下半截 PDF（下次因体积过小被删，属侥幸兜底）。
- 无并发锁，并行子代理会同时发起同一下载。

### 1.2 提取层的具体缺口

1. **无跳过机制**：`_run_extract`（L606-639）、`markdown` 分支（L778-808）、`run_all`（L258-353）都是「先 `run()` 再 `write_outputs()`」，无条件覆盖。
2. **产物路径不含参数**：`exporters.py` L96-107 `_resolve_target(base, stem, bundle)` 只用源文件名 stem；L142/L147/L154/L160 写出的 `{stem}.md`、`quality_report.md`、`content_list.json`、`document.json` 也只用 stem。**页范围、引擎、模型版本、阈值全部不参与命名。**
3. **抽样与全量互相覆盖**（已实际发生）：`reports/pdf/601899_2025年报/` 是 35 页抽样（`--page-range 178-212`）产物，若按同一 stem 跑全量会直接覆盖；上一轮验收只能手工改名的 `-full2` 目录才保住全量结果。
4. **无元数据自证**：产物目录里没有任何字段记录「源 PDF 是谁、sha256、多少页、什么引擎、什么阈值」。存量产物无法判断能否复用。
5. **无并发锁**：并行子代理对同一 PDF 各自提交云端任务，直接放大 LLM 成本（全量 352 页单次 471.6 s + 一次配额消耗）。

### 1.3 现状混乱的实证（`reports/pdf` 目录扫描）

| 现象 | 证据 | 说明 |
|---|---|---|
| 命名不统一 | `002594_2025年报.md`、`300274_2025年报_markdown.md`、`300274_2025年报_full_markdown.md` | 不同时期不同人的命名习惯并存 |
| 空壳/抽样产物混存 | `300274_2025年报_markdown.md` 仅 817 B；`601899_2026半年报.md` 仅 4170 B | 与同公司 40 万~90 万 B 的产物并列，无法从文件名区分可信度 |
| 目录与单文件混存 | 目录 `601899_2025年报/`、`601899_2025年报-p10-22/`、`601899_2026半年报/`；单文件 `601899_2026半年报.md` | bundle 与非 bundle 输出混放 |
| 临时残留 | `reports/pdf/_probe`、`data/tmp_pdf_smoke`、`data/tmp_pdf_smoke2`、`data/tmp_*.txt/json/py` | 无统一临时区约定 |

---

## 二、目标与设计原则

### 2.1 目标

1. **同源同参零重复**：同一 PDF + 同一提取参数，第二次调用**不发任何网络请求**，直接返回既有产物路径。
2. **不同参数不互相覆盖**：抽样/全量、云端/本地、不同阈值各自独立成目录，可并存。
3. **可判定**：产物自带元数据，能机械回答「能否复用」，不依赖人眼或 LLM 猜测。
4. **可强制重跑**：任何自动判断都必须能被 `--force` 覆盖。
5. **失败不污染缓存**：降级产物、失败产物不被当作正常命中。

### 2.2 设计原则

- **产物即缓存**：不自建二进制缓存层，`reports/pdf` 下的产物目录本身就是缓存体，加元数据即可。
- **元数据是唯一事实来源**：局部 `extract_meta.json` 为准，全局索引 `data/pdf/extract_index.json` 只是可重建的加速表（丢了不影响正确性）。
- **复用 `a_stock_cache` 范式**：TTL + 原子写（`.tmp` → `os.replace`，见 `a_stock_cache.py` L190-201）+ miss 触发重取，避免新造一套风格。
- **默认开启、可关可绕**：默认读缓存，`--force` 强制重跑，`--no-cache` 完全不读写，`PDF_EXTRACT_CACHE_ENABLED=false` 全局关闭。

---

## 三、统一存储布局

```
data/pdf/
├── extract_index.json        # 全局索引（可由目录扫描重建）
├── download_index.json       # 下载索引（code+year+type → 本地路径/sha256）
└── .locks/                   # 已存在（em_gate 同款）

reports/pdf/
├── source/                   # ★ 下载原文的唯一存储位置（§3.3，保留目录名）
│   └── a_share/
│       └── 1212345678.pdf     # 保留原链接文件名（§3.3）
└── {stem}__{fingerprint[:12]}/    # 所有提取产物（全量、默认参数同样带指纹）
    ├── {stem}.md
    ├── quality_report.md
    ├── content_list.json
    ├── document.json
    └── extract_meta.json        # ★ 新增：缓存元数据
```

### 3.1 目录命名规则

| 条件 | 目录名 |
|---|---|
| 任何提取（全量、抽样、默认或非默认参数） | `{stem}__{fingerprint[:12]}` |

`fingerprint = sha256(canonical_json)[:12]`，`canonical_json` 见 §4.1。**不存在"默认参数省略指纹"的特例。**

其中 `{stem}` 取业务键 `{code}_{year}_{report_type}`（如 `601899_2025_annual`），**不取源 PDF 文件名**——源文件保留原始链接命名（§3.3），两者解耦。

**统一产物形态**（不兼容旧版：旧 `reports/pdf/{stem}/`、`reports/pdf/{stem}.md` 一律不再识别）：

| 项 | 规则 |
|---|---|
| 产物目录 | `reports/pdf/{stem}__{fingerprint[:12]}/`，**全量与默认参数同样带指纹**，无特例 |
| 目录内容 | `{stem}.md`、`quality_report.md`、`content_list.json`、`document.json`、`extract_meta.json` |
| 输出形态 | 只保留目录包；`--save-md` 保留为 `--bundle` 的别名，不再写单文件 |

> 全量也带指纹，代价是路径不如原来"好看"，收益是**命中判定只有一条路径**：抽样与全量天然隔离，不存在"默认参数走这套、非默认走那套"的分支。

### 3.2 元数据结构（`extract_meta.json`）

元数据与产物同目录，`artifacts` 内的文件名与产物一致（stem 取自统一后的 PDF 文件名，见 §3.3）。

```json
{
  "schema_version": 1,                 # meta 结构版本，读取时不等即 miss
  "created_at": "2026-11-11T15:20:31+08:00",
  "status": "ok",
  "degraded": false,
  "degraded_reason": null,
  "fingerprint": "3f9a1c7b2d40",
  "source": {
    "path": "f:/Financial_Investment_Analysis/reports/pdf/source/a_share/1212345678.pdf",
    "name": "1212345678.pdf",
    "business_key": "601899_2025_annual",
    "size_bytes": 83932160,
    "mtime_ns": 1762745123000000000,
    "sha256": "9d3f... (64 hex)",
    "page_count": 352
  },
  "request": {
    "page_scope": "full",
    "pages": null,
    "engine": "mineru",
    "model_version": "vlm",
    "language": "ch",
    "enable_table": true,
    "enable_formula": true,
    "allow_chunking": true,
    "allow_reparse": true,
    "max_reparse_pages": 5,
    "empty_ratio_threshold": 0.3,
    "col_consistency_threshold": 0.8
  },
  "result": {
    "task_id": "6475fc65...,58b3fa04...",
    "duration_ms": 471600,
    "table_count": 423,
    "invalid_tables": 2,
    "review_pages": 12,
    "garbled_pages": []
  },
  "artifacts": {
    "markdown": "601899_2025_annual.md",
    "quality_report": "quality_report.md",
    "content_list": "content_list.json",
    "document_json": "document.json"
  },
  "tool_version": "pdf_extract/2.0"
}
```

- 不设可信度兼容字段：旧产物没有 meta，直接判 miss，不存在"半可信"状态。
- `status`：`ok` / `degraded` / `failed`。**只有 `ok` 参与命中**；`degraded` 仅在请求引擎同为 `local` 时命中（云端请求不认本地产物）。
- `extract_index.json` 只记录 `fingerprint → 目录 / 状态 / 产物名`，**不记录云端配额估算**（已确认，见 §12-5）。

### 3.3 下载原文的存储路径（唯一）

**唯一规则**：`reports/pdf/source/{market}/{原文件名}`

| 字段 | 取值规则 | 示例 |
|---|---|---|
| `market` | `a_share` / `hk` / `us`（后两者预留） | `a_share` |
| `原文件名` | URL 路径最后一段，percent-decode 后原样保留 | `1212345678.pdf` |

绝对路径示例：`f:/Financial_Investment_Analysis/reports/pdf/source/a_share/1212345678.pdf`

规则：

1. **文件名不做任何改写**：不加代码、年份、`_v2`、`(1)` 等前后缀，大小写保持原样；仅做 URL percent-decode、去掉 query/fragment，缺扩展名时补 `.pdf`。
2. `cninfo_reports/` 立即退出使用：不再是默认目录，不再读取其中旧文件，也不迁移。
3. `--report-dir` 变为可选覆盖，默认值即 `reports/pdf/source/a_share/`；只有显式指定时才偏离统一路径。
4. 业务键 `code + year + report_type` 由 `download_index.json` 维护，**不从文件名反推**；索引缺失即视为未下载。
5. 同一业务键出现多个文件（如更正版换了文件名）时全部保留：索引标最新为 `active`，其余标 `superseded`，不删除。
6. 同名冲突（basename 相同但 `sha256` 不同）仅在此时允许后缀：`{stem}__{sha256[:8]}{ext}`，并记 `collision=true`。
7. 下载先写 `{原文件名}.part`，校验 `sha256` 后 `os.replace` 到最终名，半成品不会出现在 `source/` 下。
8. 提取层在 `extract_meta.json` 的 `source.path` / `source.name` 记录该绝对路径与原始文件名，`source.business_key` 记录业务键，形成「下载 → 提取 → 使用」可追溯链路。
9. `reports/pdf/source/` 是原始数据区，**只由下载工具写入**；人工改名会使索引失配，按"未下载"处理。`source` 为保留目录名，不得用于存放提取产物。

> 原始 PDF 单份可达 80 MB。若 `reports/` 纳入 git，`reports/pdf/source/` 应加入 `.gitignore`；索引 `data/pdf/download_index.json` 体积小且可重建，保留在 `data/` 下。

---

## 四、缓存键与命中判定

### 4.1 缓存键（canonical）

```python
canonical = {
    "v": 1,                                  # 缓存键版本，变更规则见 §0.5
    "source_sha256": sha256_of_pdf,        # 必填；计算失败则拒绝写缓存
    "page_scope": page_scope,              # "full" | 规范化区间串 "pages:178-212"
    "engine": engine,                      # mineru | local（auto 先解析为实引擎）
    "model_version": ..., "language": ...,
    "enable_table": ..., "enable_formula": ...,
    "allow_chunking": ..., "allow_reparse": ..., "max_reparse_pages": ...,
    "empty_ratio_threshold": ..., "col_consistency_threshold": ...,
}
fingerprint = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
```

**页范围规范化**：`--pages`（0 基）与 `--page-range`（1 基）先统一转 0 基列表 → 排序去重 → 合并连续区间 → 输出 `pages:178-212` 形式。保证 `--pages 177-211` 与 `--page-range 178-212` 产生同一 fingerprint。

**`engine=auto` 的处理**：先用既有 `decide(settings)` 解析为实引擎（mineru/local），再用实引擎参与指纹。这样"有 Key 走云端"与"无 Key 走本地"不会命中同一份产物。

### 4.2 命中判定流程

```
1. cache_enabled? 否 → 直接提取
2. 计算 fingerprint → 唯一定位 reports/pdf/{stem}__{fp12}/
3. 读 extract_meta.json
   ├─ 不存在 → miss(no_meta)
   ├─ status != ok（且非 local↔local 的 degraded） → miss(status)
   ├─ request.* 与当前请求不等 → miss(param_drift)
   ├─ source.sha256 不等（或 size/mtime 不等） → miss(source_changed)
   └─ 产物完整性校验失败（见下） → miss(artifact_broken)
4. 全通过 → hit：直接返回产物路径，不调用引擎
```

**产物完整性校验**：
- `artifacts.markdown` 存在且 `size > 0`；`quality_report.md` 含 9 个章节标题（复用现有报告结构校验）；`content_list.json` / `document.json` 能被 `json.load` 且非空；
- 任一产物 `mtime` 晚于 `meta.created_at` 视为被手工改动 → miss(artifact_modified)。

### 4.3 失效策略

| 触发 | 动作 |
|---|---|
| 源 PDF `sha256`/`size`/`mtime` 变化 | miss，重跑并**新建 fingerprint 目录**（旧产物保留，不删除） |
| 参数变化 | 新 fingerprint，天然 miss |
| 产物缺失/损坏/被改 | miss，原地重写（先写 `.tmp` 再 `os.replace`） |
| `PDF_EXTRACT_CACHE_TTL_DAYS > 0` 且超期 | miss；**默认 0 = 不按时间失效**（年报内容不变，时间失效只会浪费云端配额） |
| 云端失败降级本地 | 产物 `status=degraded`、`engine=local`，**不写 `ok`**；下次云端可用时自动重跑 |

---

## 五、下载层改造（`tools/a_share/stock_equity.py`）

不再保留「同名文件 + 体积阈值」的旧判断（无兼容需求），直接改为「索引 + 内容哈希」：

1. **sha256 + 索引**
   - 下载成功后计算 `sha256`，写入 `data/pdf/download_index.json`：
     ```json
     {"601899|2025|annual": {"path": "...", "size": 83932160, "sha256": "...", "source_url": "...", "announcement_title": "...", "downloaded_at": "..."}}
     ```
   - 下载请求前先查索引：路径存在且 `sha256` 一致 → 跳过；索引缺失即视为未下载。
2. **原子落盘**：下载到 `{name}.pdf.part`，完成后 `os.replace`；中断不会留下"看起来完整"的半文件。
3. **并发锁**：`data/.locks/pdf_download_{code}_{year}_{type}.lock`，`os.O_CREAT|O_EXCL` 建立，超时 60 s。

新增参数：`--force-download`（忽略索引强制重下）；`--report-dir` 改为可选覆盖，默认 `reports/pdf/source/a_share/`（§3.3）。

> 索引只记录**来源事实**，不记录"是否提取过"——提取状态归 `extract_index.json`，两层职责分离。

---

## 六、提取层改造（`tools/common/pdf_extract.py` + `pdf_extract_core/`）

### 6.1 新增模块

```
tools/common/pdf_extract_core/
├── cache.py        # ★ 新增：fingerprint 计算、meta 读写、命中判定、索引维护、锁
```

`cache.py` 对外接口（供 CLI 与测试调用）：

```python
def build_fingerprint(pdf_path: Path, settings: Settings, pages: list[int] | None) -> dict
def resolve_target_dir(base: Path, stem: str, fingerprint: str, page_scope: str) -> Path
def read_meta(target_dir: Path) -> dict | None
def check_hit(target_dir: Path, fingerprint: str, canonical: dict, need_json: bool) -> tuple[bool, str]
def write_meta(target_dir: Path, meta: dict) -> None          # 原子写
def upsert_index(entry: dict) -> None                         # data/pdf/extract_index.json
def acquire_lock(key: str, timeout: float) -> contextmanager  # data/.locks/
```

### 6.2 接入点

| 位置 | 改动 |
|---|---|
| `_run_extract`（L606-639） | `run()` 之前做 `check_hit`；命中则跳过引擎，按 meta 的 `artifacts` 回填 `data` 并 `cache.hit=true` |
| `markdown` 分支（L778-808） | 同上；`--save-md` 在 CLI 层映射为 `bundle=True`，走同一条缓存路径 |
| `run_all`（L258-353） | 同上 |
| `write_outputs`（`exporters.py` L110） | 落盘后调用 `write_meta` + `upsert_index`（写 `extract_meta.json`）；写文件改为 `.tmp` → `os.replace` |
| `_resolve_target`（`exporters.py` L96） | 接收 `fingerprint/page_scope`，按 §3.1 决定目录名 |

### 6.3 CLI 新增参数

| 参数 | 语义 |
|---|---|
| `--force` | 忽略已有产物强制重跑（仍写 meta，覆盖同 fingerprint 目录） |
| `--no-cache` | 既不读也不写缓存/索引 |
| `--cache-only` | 只查缓存；miss 直接退出码 3，不发任何网络请求 |
| `--cache-status` | 只输出命中信息（`hit/reason/meta/path`），不提取、不落盘 |

环境变量（写入 `.env` 与 `.env.example`）：

```dotenv
PDF_EXTRACT_CACHE_ENABLED=true
PDF_EXTRACT_CACHE_TTL_DAYS=0        # 0 = 不按时间失效，仅按内容与参数校验
PDF_EXTRACT_LOCK_TIMEOUT=900        # 云端全量 471.6 s，留足余量
```

### 6.4 JSON 输出增量（不破坏既有字段）

`markdown` / `extract` / `all` 的 `data` 新增：

```json
"cache": {
  "enabled": true,
  "hit": true,
  "reason": "hit",
  "fingerprint": "3f9a1c7b2d40",
  "target_dir": "reports/pdf/601899_2025_annual__3f9a1c7b2d40",
  "meta_path": ".../extract_meta.json",
  "created_at": "2026-11-11T15:20:31+08:00",
  "source_sha256": "9d3f..."
}
```

`reason` 取值：`hit` / `no_meta` / `schema_mismatch` / `status` / `param_drift` / `source_changed` / `artifact_broken` / `artifact_modified` / `disabled` / `forced` / `locked`。

### 6.5 退出码

| 退出码 | 含义 |
|---|---|
| 0 / 1 / 2 | 不变（成功 / 处理失败 / 文件不存在） |
| **3（新增）** | `--cache-only` 未命中 |

---

## 七、使用层约定（技能文件）

命令统一收敛为目录包（`--save-md` → `--bundle --emit-json`），并加缓存前置步骤：

### 7.1 在 `.trae/skills/tools-scripts/pdf-extraction.md` 增加「标准前置三步」

```
1. 查：  python tools/common/pdf_extract.py markdown <pdf> --cache-status
         → cache.hit=true 且 request.page_scope 与需求一致 → 直接读取 cache.target_dir，禁止重新提取
2. 提取：命中则跳过；未命中才执行（缓存默认开启，无需额外参数）
         python tools/common/pdf_extract.py markdown <pdf> --bundle --emit-json --out-dir reports/pdf
         # <pdf> = reports/pdf/source/a_share/{原文件名}.pdf（§3.3，如 1212345678.pdf）
3. 取路径：一律以 JSON 的 cache.target_dir / data.file 为准，禁止按 {stem} 手工拼路径
4. 复核：需要更新数据时才加 --force（须在报告中注明"已强制重提取"）
```

### 7.2 调用技能统一追加一句硬约束

在 11.6 列出的 17 个 SKILL.md 中，首次出现 PDF 提取命令处统一插入：

> **缓存优先**：提取前先执行 `--cache-status`；`cache.hit=true` 且页范围一致时直接读取 `cache.target_dir`，禁止重复调用云端引擎。产物路径一律以 JSON 返回为准，不得按 `{stem}` 手工拼接。确需重跑须使用 `--force` 并在报告中注明。

### 7.3 抽样与全量口径

技能文档注明：

- 只要某页范围的抽样数据 → 产物落在 `{stem}__{fingerprint}`，**不得**用抽样产物冒充全量结论；
- 需要全量结论时必须存在 `page_scope=full` 且 `page_count` 与源 PDF 一致的 `ok` 产物。

---

## 八、并发控制

| 场景 | 锁键 | 行为 |
|---|---|---|
| 同 fingerprint 提取 | `data/.locks/pdf_extract_{fingerprint}.lock` | 拿不到锁 → 等待最多 `PDF_EXTRACT_LOCK_TIMEOUT`；超时返回 `cache.reason=locked` + `cache.locked=true`，并给出可执行提示 |
| 同名下载 | `data/.locks/pdf_download_{code}_{year}_{type}.lock` | 等待 60 s 后报错，提示串行 |

实现参照 `em_gate` 的锁文件风格：`os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)`，锁内写 pid + 时间戳，异常退出后按超时判定为陈旧锁并回收。

> 这一条直接对应"并行子代理放大云端成本"的已知风险：4 个 Agent 同时对同一份年报提取，改造后只有 1 个真正提交任务，其余读缓存。

---

## 九、存量产物的处理（不迁移、不清理）

**本方案不对任何既有文件做删除或迁移操作**（已确认：§9 清理清单不执行）。旧版产物与既有 PDF 都没有元数据，一律视为**不存在**，不参与命中判断，也不做格式转换或索引回填。

| 目标 | 处理 |
|---|---|
| `reports/pdf/` 下所有无 `extract_meta.json` 的旧产物 | 不识别、不迁移、**不删除**；首次按新规则请求时在带指纹目录重新提取 |
| `reports/pdf/_probe`、`601899_2025年报-full`（空目录） | 原地保留，不清理 |
| `reports/pdf/300274_2025年报_markdown.md`、`601899_2026半年报.md` 等旧文件 | 原地保留，不清理；不再被任何流程读取 |
| `data/tmp_pdf_smoke*`、`data/tmp_*.txt/json/py/html` | 原地保留，不清理 |
| `cninfo_reports/` 整个目录 | 退出使用：不索引、不迁移、不删除；新下载一律写入 `reports/pdf/source/a_share/`（§3.3） |
| `reports/{公司名}/*.pdf`（现存 12 份，如 `reports/紫金矿业/601899_2025年报.pdf`） | 不索引、不迁移、**不删除**（原地保留）；首次运行会重新下载一份到 `source/`。不提供登记命令——旧文件名非链接原名，登记会破坏 §3.3 命名规则 |

代价：`601899_2025_annual` 全量需重跑一次（约 471.6 s + 一次云端配额）；另有 `reports/{公司名}/` 下 12 份存量 PDF 需重新下载（合计约 300 MB 流量，不消耗云端提取配额）。这是放弃兼容的必然结果。

---

## 十、测试与验收

### 10.1 单元测试（`tests/common/test_pdf_cache.py`）

| 用例 | 断言 |
|---|---|
| `test_fingerprint_stable_under_key_order` | 同参数不同书写顺序 → 同 fingerprint |
| `test_pages_and_page_range_equivalent` | `--pages 177-211` 与 `--page-range 178-212` → 同 fingerprint |
| `test_fingerprint_changes_on_engine_and_threshold` | 引擎/模型/阈值任一变化 → fingerprint 变化 |
| `test_hit_rejects_missing_meta` | 无 meta → miss(no_meta) |
| `test_ignores_unfingerprinted_dir` | 仅存在 `reports/pdf/{stem}/`（无指纹、无 meta） → miss(no_meta) |
| `test_hit_rejects_source_changed` | sha256 变化 → miss(source_changed) |
| `test_hit_rejects_schema_mismatch` | `schema_version` 与实现常量不等 → miss(schema_mismatch) |
| `test_hit_rejects_broken_content_list` | `content_list.json` 截断 → miss(artifact_broken) |
| `test_degraded_not_hit_for_cloud_request` | `status=degraded, engine=local` + 当前请求 mineru → miss |
| `test_force_bypasses_hit` | `--force` → 必跑引擎 |
| `test_lock_exclusive` | 两进程/两线程 → 仅一个进入引擎 |

### 10.2 集成测试（`tests/common/test_pdf_extract_integration.py` 追加）

- 同一 PDF 连续两次 `markdown --bundle --emit-json`：第二次 `cache.hit=true`、`duration_ms < 500`，且 **monkeypatch 引擎抛异常证明未被调用**。
- 抽样后跑全量：两个目录并存，`extract_meta.json` 的 `page_scope` 分别为 `pages:178-212` 与 `full`，互不覆盖。
- 旧布局目录 `reports/pdf/{stem}/`（无 meta）存在时不命中，仍走引擎。

### 10.3 验收标准

| 编号 | 验收项 | 判定方式 |
|---|---|---|
| C1 | 同源同参零重复 | 全量 352 页连续跑两次，第二次 0 网络请求、耗时 < 1 s |
| C2 | 参数隔离 | 抽样与全量目录并存，`extract_meta.json` 参数可区分 |
| C3 | 源变更可检出 | 替换 PDF 后自动 miss 并重建，旧产物不被删除 |
| C4 | 并发不重复提交 | 两个进程同时提取，`task_id` 只有一个新值，另一个返回 `hit` 或 `locked` |
| C5 | 纯查询可用 | `--cache-status` 在任何情况下不触发网络（断网可运行） |
| C6 | 下载层复用 | 同 code/year/type 二次下载网络传输 0 字节，索引命中日志可见 |
| C7 | 回归不退化 | 既有 90 个用例全部通过；默认开启缓存不影响既有显式 `--force` 语义 |

---

## 十一、需修改文件清单

### 11.1 总览（19 项）

| # | 文件 | 类型 | 阶段 | 改动量（估） |
|---|---|---|---|---|
| 1 | `tools/common/pdf_extract_core/cache.py` | **新建** | P0/P1 | +260 行 |
| 2 | `tools/common/pdf_extract.py` | 修改 | P0/P1 | +130 行 |
| 3 | `tools/common/pdf_extract_core/exporters.py` | 修改 | P0 | +45 行 |
| 4 | `tools/common/pdf_extract_core/config.py` | 修改 | P0/P1 | +18 行 |
| 5 | `tools/common/pdf_extract_core/__init__.py` | 修改 | P0 | +12 行 |
| 6 | `tools/a_share/stock_equity.py` | 修改 | P2 | +90 行 |
| 7 | `tests/common/test_pdf_cache.py` | **新建** | P4 | +220 行 |
| 8 | `tests/common/test_pdf_extract_integration.py` | 修改 | P4 | +45 行 |
| 9 | `.env` | 修改 | P4 | +3 行 |
| 10 | `.env.example` | 修改 | P4 | +3 行 |
| 11 | `.trae/skills/tools-scripts/pdf-extraction.md` | 修改 | P3 | +40 行 |
| 12 | `.trae/skills/tools-scripts/common-tools-guide.md` | 修改 | P3 | +2 行 |
| 13 | `.trae/skills/tools-scripts/annual-report-parser.md` | 核对 | P3 | 0~2 行 |
| 14 | 17 个 `SKILL.md`（见 11.6） | 修改 | P3 | 每文件 +3 行 |
| 15 | `docs/A股工具使用指南.md` | 修改 | P3 | +30 行（9 处旧路径 + 2 处 `--report-dir` 示例 + 命名规则） |
| 16 | `CLAUDE.md` | 修改 | P3 | +3 行（目录结构补 `reports/pdf/source/`、缓存说明补下载索引） |
| 17 | 20 个 `README.md`（见 11.6） | 可选同步（已完成） | P3 第二批 | 每处 +1 参数 + 缓存优先说明 |
| 18 | `docs/dev_docs/PDF提取模块重构方案-云端VLM与本地降级.md` | 修改 | P3 | +20 行（§10.9 下载/提取流程改新路径 + 新增 §14.8） |
| 19 | 本文档（状态行回填） | 修改 | 每阶段末 | 1 行 |
| 20 | `tests/a_share/test_stock_equity.py` | 修改 | P2/P4 | +40 行（默认目录改 `reports/pdf/source/a_share`、原文件名断言、索引命中、`--force-download`） |
| 21 | `tests/common/test_pdf_extract.py` | 修改 | P0/P4 | +30 行（`--save-md` 产物目录带指纹、`extract_meta.json` 落盘断言） |
| 22 | `.gitignore` | 修改 | P2 | +2 行（新增 `reports/pdf/source/`，替换原 `cninfo_reports/`） |
| 23 | `docs/dev_docs/A股财报下载与提取统一缓存方案.md` | 修改（仅标注） | P3 | +6 行（顶部声明已被本方案 v6 取代，`report_hub` 与 `cninfo_reports` 方案作废） |

### 11.2 代码文件逐项改动

#### 1）`tools/common/pdf_extract.py`（现 850 行）

| 位置 | 现有锚点 | 改动 | 行数 |
|---|---|---|---|
| 导入 | L41-50 | 追加导入 `build_fingerprint`、`locate_meta`、`check_hit`、`write_meta`、`upsert_index`、`acquire_lock`、`CacheMiss` | +2 |
| 常量 | L52-54 | 新增 `CACHE_ROOT = REPO_ROOT / "data" / "pdf"` | +1 |
| 参数注册 | `_add_output_args` L476-491 之后 | 新增 `_add_cache_args(parser)`：`--force` / `--no-cache` / `--cache-only` / `--cache-status` | +22 |
| 参数挂载 | `markdown` L543-548、`all` L550-555、`extract` L557-560 | 三处各调一次 `_add_cache_args` | +3 |
| 配置合并 | `_settings_from_args` L359 起 | `--no-cache` → `cache_enabled=False`；`--force` → `force=True` | +6 |
| 缓存分支 | `markdown` 分支 L780 `run()` 前 | 命中则跳过 `run()`，按 meta 回填 `data.cache` 与产物路径 | +18 |
| 缓存分支 | `run_all` L291 `run()` 前 | 同上（服务 `all` 子命令） | +16 |
| 缓存分支 | `_run_extract` L617 `run()` 前 | 同上（`extract` 恒 bundle） | +14 |
| 透传指纹 | L783-791 / L303-311 / L618-626 | 向 `write_outputs` 传 `fingerprint`、`page_scope` | +9 |
| 纯查询 | `main` 各子命令分支入口 | `--cache-status` → 只输出 `cache` 对象后 `return 0` | +12 |
| 退出码 3 | `main` L836-848 异常链 | 新增 `except CacheMiss` → `success=false` + `return 3` | +8 |
| 文档字符串 | L1-30 | Usage 补 4 个新参数示例 | +4 |

#### 2）`tools/common/pdf_extract_core/exporters.py`（现约 210 行）

| 位置 | 改动 |
|---|---|
| `OutputPaths` L19-43 | 新增 `meta` 字段（`Path` 或 `None`），`to_dict` 一并输出 |
| `_resolve_target` L96-107 | 签名加 `fingerprint`；**一律** `output_dir / f"{stem}__{fingerprint[:12]}"`，删除"默认参数用 `{stem}`"分支 |
| `write_outputs` L110-166 | 加 `fingerprint`；L143、L149、L154、L160 四处 `write_text` 改 `_atomic_write`；末尾写 `extract_meta.json` |
| 新增 `_atomic_write` | 约 14 行，参照 `a_stock_cache.py` L576-588 的 `.tmp` → `os.replace` |
| `bundle` 参数 | 保留入参但恒为真（`--save-md` 在 CLI 层映射为 `bundle=True`） |

#### 3）`tools/common/pdf_extract_core/config.py`（现约 160 行）

| 位置 | 改动 |
|---|---|
| `Settings` L95-113 | 新增 `cache_enabled: bool = True`、`cache_ttl_days: int = 0`、`lock_timeout: int = 900`、`cache_root: Path` |
| `load_settings` L144 起 | 读取 `PDF_EXTRACT_CACHE_ENABLED` / `PDF_EXTRACT_CACHE_TTL_DAYS` / `PDF_EXTRACT_LOCK_TIMEOUT` |
| `with_overrides` L131-143 | 不改（已支持任意字段覆盖） |

#### 4）`tools/common/pdf_extract_core/__init__.py`

`import` 段 L8-32 与 `__all__` L34-65 追加 cache 模块的 8 个公开符号。

#### 5）`tools/a_share/stock_equity.py`（现 1100+ 行）

| 位置 | 现有锚点 | 改动 |
|---|---|---|
| 模块常量 | `_get_min_full_report_size_kb` L543 | 新增 `DOWNLOAD_INDEX` 路径常量；删除旧的体积阈值方法（无兼容需求） | +2 |
| 下载根目录 | `download_report` 的 `--report-dir` 默认值 | 新增 `PDF_SOURCE_ROOT = reports/pdf/source/a_share` 作为默认；文件名改为**保留 URL basename**（§3.3） | +10 |
| URL 文件名解析 | 下载分支取得下载链接 | 新增 `_resolve_filename(url)`：取 basename、percent-decode、去 query/fragment、缺扩展补 `.pdf`，不改写其余部分（§3.3） | +12 |
| superseded 标记 | 索引写入处 | 同业务键旧记录标 `superseded`，新记录 `active`；同名不同哈希时写 `collision=true` | +8 |
| 索引读写 | 同上 | 新增 `_load_download_index()` / `_save_download_index()`（原子写） | +45 |
| 并发锁 | 同上 | 新增 `_download_lock(code, year, report_type)` 上下文管理器 | +25 |
| 索引命中 | 替换 `download_report` L849-864 现有判断 | 删除「同名 + 体积阈值」兜底，改为纯索引命中（code+year+type + sha256） | −8 |
| 原子落盘 | `download_report` 下载写入分支 | `.pdf.part` 写完再 `os.replace` | +6 |
| 登记索引 | 下载成功后 | 计算 `sha256` + 写来源元数据 | +15 |
| CLI | `main` L1073-1086 | 新增 `--force-download` | +5 |
| Usage | 文件头 L20-40 | 补一条示例 | +2 |

### 11.3 新建文件职责

| 文件 | 职责 | 对外接口 |
|---|---|---|
| `pdf_extract_core/cache.py` | fingerprint 计算、meta 定位/读写、命中判定、索引维护、锁 | `build_fingerprint`、`locate_meta`、`check_hit`、`write_meta`、`read_meta`、`upsert_index`、`acquire_lock`、`normalize_pages` |
| `tests/common/test_pdf_cache.py` | §10.1 的 11 个单元用例 | pytest |

`cache.py` 只依赖标准库（`hashlib`/`json`/`os`/`time`/`pathlib`），**不导入引擎**，保证 `--cache-status` 断网可用。

### 11.4 配置改动

`.env` 与 `.env.example` 追加 3 行（数值同 §6.3）：

```dotenv
PDF_EXTRACT_CACHE_ENABLED=true
PDF_EXTRACT_CACHE_TTL_DAYS=0
PDF_EXTRACT_LOCK_TIMEOUT=900
```

### 11.5 测试改动

| 文件 | 改动 |
|---|---|
| `tests/common/test_pdf_cache.py` | **新建**，覆盖 §10.1 十一个用例 |
| `tests/common/test_pdf_extract_integration.py` | 追加 2 个用例（二次命中、抽样/全量并存）；复用该文件已有的 `force_local_engine` autouse fixture，无需新增 fixture |
| `tests/common/test_pdf_extract.py` | 不动（旧用例仍需全绿） |

### 11.6 技能与文档清单

**必须修改：17 个 `SKILL.md`，28 处命令**（`--save-md` 统一改为 `--bundle --emit-json`，并在首个提取命令前插入 §7.2 的约束块；`annual_report_parser` 的输入路径改为取 JSON 返回值）

| # | 文件 | 需改行号 | 处数 |
|---|---|---|---|
| 1 | `earnings-review/SKILL.md` | L79、L369 | 2 |
| 2 | `earnings-team/SKILL.md` | L70、L600 | 2 |
| 3 | `financial-data/SKILL.md` | L74、L265 | 2 |
| 4 | `management-deep-dive/SKILL.md` | L527、L552 | 2 |
| 5 | `mid-earnings-review/SKILL.md` | L118、L510 | 2 |
| 6 | `mid-earnings-team/SKILL.md` | L116、L845 | 2 |
| 7 | `mid-management-deep-dive/SKILL.md` | L156、L615 | 2 |
| 8 | `industry-research/SKILL.md` | L393 | 1 |
| 9 | `industry-funnel/SKILL.md` | L518 | 1 |
| 10 | `investment-team/SKILL.md` | L94 | 1 |
| 11 | `mid-investment-team/SKILL.md` | L126 | 1 |
| 12 | `garp-earnings-review/SKILL.md` | L157、L751 | 2 |
| 13 | `garp-earnings-team/SKILL.md` | L133、L985 | 2 |
| 14 | `garp-investment-team/SKILL.md` | L169 | 1 |
| 15 | `garp-wechat-article/SKILL.md` | L214 | 1 |
| 16 | `mid-wechat-article/SKILL.md` | L147 | 1 |
| 17 | `wechat-article/SKILL.md` | L327、L339、L385 | 3 |

**连带替换：22 个文件引用 `cninfo_reports/`**（14 个 SKILL.md、5 个 README.md、`tools-scripts/pdf-extraction.md`、`tools-scripts/a-share-data.md`、`证券AI价值投资研究工作步骤.md`）——全部改为 §3.3 的统一路径（`reports/pdf/source/a_share/{原文件名}.pdf`），自拟中文文件名的说明同步删除。

另：5 个 SKILL.md 含 `--report-dir ./reports/{公司名}` 示例，必须整段删除（统一目录才能命中下载索引），不得改写为其他路径：`earnings-review` L61-64、`earnings-team` L52-55、`mid-earnings-team` L98-101、`garp-earnings-team` L106-109、`garp-investment-team` L158。

**必须修改：工具与规范文档（5 个）**

| 文件 | 改动 |
|---|---|
| `.trae/skills/tools-scripts/pdf-extraction.md` | 新增「标准前置三步」、4 个新参数说明、两种产物形态与元数据位置、`--cache-status` 输出示例 |
| `.trae/skills/tools-scripts/common-tools-guide.md` | `pdf_extract.py` 一行命令示例补缓存说明 |
| `docs/A股工具使用指南.md` | `stock_equity.py` 行补 `--force-download`；下载章节补默认目录 `reports/pdf/source/a_share/`、原文件名规则与索引复用；L592、L2149 两处 `--report-dir` 示例删除 |
| `CLAUDE.md` | 目录结构补 `reports/pdf/source/`（下载原文）与 `data/pdf/`（两个索引）；「数据缓存」条目补：PDF 提取默认命中缓存，重跑用 `--force` |
| `docs/dev_docs/PDF提取模块重构方案-云端VLM与本地降级.md` | 新增 §14.8，记录缓存层的增量与对 v8 行为的影响（默认不再每次重跑） |

**仅需核对（4 个，通常 0 改动）**

| 文件 | 核对点 |
|---|---|
| `.trae/skills/tools-scripts/annual-report-parser.md` | 输入路径示例需与两种产物形态一致 |
| `.trae/skills/garp-valuation/SKILL.md` | 仅提及工具名，确认是否补缓存说明 |
| `.trae/skills/garp-investment-research/SKILL.md` | 同上 |
| `.trae/skills/证券AI价值投资研究工作步骤.md`、`.trae/skills/证券AI中长期价值成长（GARP）投资研究工作步骤.md` | 流程步骤是否需插入"查缓存"一步 |

**可选同步：20 个 `README.md`**（纯人读文档，含相同命令，P3 第二批）
`earnings-review`、`earnings-team`、`financial-data`、`management-deep-dive`、`mid-earnings-review`、`mid-earnings-team`、`mid-management-deep-dive`、`industry-research`、`industry-funnel`、`garp-earnings-review`、`garp-earnings-team`、`garp-investment-team`、`garp-valuation`、`garp-investment-research`、`garp-management`、`garp-wechat-article`、`mid-wechat-article`、`wechat-article`、`mid-era-alpha`、`era-alpha`

### 11.7 明确不改动

| 范围 | 原因 |
|---|---|
| `pdf_extract_core/engines/*.py`、`pipeline.py`、`preflight.py`、`quality.py`、`merger.py`、`normalizer.py`、`router.py`、`models.py` | 缓存只包裹在引擎调用之外，不侵入提取逻辑 |
| 65 个技能的命令行形态 | 默认开启缓存即可生效，只加约束段落 |
| 旧版 `reports/pdf/{stem}/` 与 `{stem}.md` | 不兼容、不迁移，直接忽略 |
| `data/a_share`、`data/hk_stock`、`data/us_stock` 等既有缓存模块 | 与本方案无耦合 |
| `research/early-version/*.md`、`research/industry-research/SKILL.md`、`upgrade1.0/**` | 历史归档与样例记录，路径仅作史实保留 |
| `docs/dev_docs/stock_equity_年报下载抓取提示性公告Bug修复记录.md`、`docs/dev_docs/📄 Code Review*.md` | 过程记录类文档，不改写 |

### 11.8 实施分期

| 阶段 | 内容 | 涉及清单编号 | 风险 |
|---|---|---|---|
| **P0** | fingerprint + meta + 命中判定 + 两种产物形态 + `--force` / `--cache-status` | 1、2、3、4、5 | **中**：默认启用缓存改变"重跑即刷新"直觉，需同步 P3 文档给出 `--force` 说明 |
| **P1** | 并发锁、`--cache-only` 退出码 3、全局索引 | 1、2、4 | 低 |
| **P2** | 下载层 sha256 + 原子写 + 下载索引 + 原文件名 + `--force-download` + `.gitignore` | 6、20、22 | 低（删除原体积判断兜底） |
| **P3** | 工具文档、17 个 SKILL.md 命令与约束、22 个旧路径替换、20 个 README（已完成） | 11~18、23 | 低（文档为主） |
| **P4** | 单元/集成测试、全量验收、`.env` 同步 | 7、8、9、10、19、20、21 | 低 |

### 11.9 执行记录（2026-11-12）

| 阶段 | 状态 | 落地内容 |
|---|---|---|
| P0 | 完成 | 新建 `tools/common/pdf_extract_core/cache.py`（指纹、meta、命中判定、目标目录、锁、索引）；`config.py` 增 `DEFAULT_CACHE_ROOT` 与 4 个 Settings 字段；`exporters.py` 原子写 + `extract_meta.json` + 索引回填；`pdf_extract.py` 接入 `CacheProbe` / `_cached_command` |
| P1 | 完成 | `data/.locks/pdf_extract_{fingerprint}.lock` 互斥与陈旧回收；`data/pdf/extract_index.json` 全局索引；`--cache-only` 未命中退出码 3；`CacheLocked` 退出码 1 |
| P2 | 完成 | `stock_equity.py` 下载层：原文件名、sha256 索引（`data/pdf/download_index.json`）、`{name}.pdf.part` 原子替换、同名冲突 `__{sha8}`、`--force-download`、默认目录 `reports/pdf/source/a_share/`；`.gitignore` 由 `cninfo_reports/` 改为 `reports/pdf/source/` |
| P3 | 完成 | `pdf-extraction.md` 重写缓存章节；30+ 技能文档路径与命令行改写 + 「缓存优先」硬约束；`docs/A股工具使用指南.md` §一/§五/§十七/场景8；`CLAUDE.md` 工作规范新增缓存条款；旧方案文档加取代批注；重构方案 §10.9 订正 + §14.9 实施记录 |
| P3-补充 | 完成 | 第 17 项（20 个 `README.md` 同步）：`pdf_extract.py extract` 全部改为 `markdown --bundle --emit-json --out-dir reports/pdf`（`earnings-review` 7 处；`earnings-team` / `financial-data` / `mid-earnings-review` / `mid-earnings-team` 各补 `--out-dir`；`garp-earnings-review` 子命令清单改为 `markdown` 首选），其余 13 个纯提及型 README 补标准命令与「缓存优先」（`--cache-status` 预检、`cache.target_dir` 取路径） |
| P4 | 完成 | 新建 `tests/common/test_pdf_cache.py`（17 例）；`test_pdf_extract.py` 增 5 例；`test_pdf_extract_integration.py` 增 5 例 + `isolate_cache` fixture；`test_stock_equity.py` 增下载层离线用例；`.env` / `.env.example` 新增 5 个配置项 |

**验收结果**：`pytest tests/common/test_pdf_extract.py tests/common/test_pdf_cache.py` 全绿（72 + 17）；`pytest tests/common/test_pdf_extract_integration.py` 12 项全绿；`pytest tests/a_share/test_stock_equity.py -k download_layer` 通过。

**CLI 端到端复核（2026-11-12）**：28 项行为断言全部通过——产物目录带指纹、`extract_meta.json` 十二字段、`extract_index` 记录、二次命中不调用引擎、`--cache-status` 只读（文件集合与 mtime 不变）、`--no-cache` 语义、`--pages`/`--page-range` 同指纹、抽样与全量并存、`--cache-only` 退出码 3、`--force` 刷新 meta、锁超时退出码 1、下载索引反查业务键、`all`/`extract`/`--save-md` 均走缓存。

**README 同步校验（2026-11-12）**：20/20 文件按确定性写入范式更新（断言无 BOM、保持原行尾、写后回读一致）；全文残留检查 `pdf_extract.py extract` / `--save-md` / `cninfo_reports` 均 0 命中，11 条 `pdf_extract.py markdown` 命令全部带 `--out-dir reports/pdf`。

**实施偏差**：

1. 集成测试新增 `isolate_cache` fixture（§11.5 原表述为无需新增；实际不隔离 `extract_index.json` 与锁目录会跨用例串扰）。
2. `extract_meta.json` 的 `result` 字段额外记录 `pdf_type`（`plan_chunks` 的分类结果），便于排查路由，不参与命中判定。
3. `quality_report.md` 在非 bundle 模式下也写入指纹目录（§3.1 原仅描述 bundle），保证 artifacts 相对路径可解析。
4. 重构方案新增章节编号用 §14.9 而非 §11.1 第 18 项写的 §14.8——原 §14.8 已被 v9 的 P8 云端重试占用。
5. §4.3「源 PDF `sha256`/`size`/`mtime` 变化」以 `sha256` 为唯一权威：`size` 变化必然导致 `sha256` 变化，`mtime` 变化不代表内容变化（重下同内容会刷新 mtime，据此失效只会白白重跑云端），故 `source.size_bytes` / `source.mtime_ns` 仅作溯源记录、不参与命中判定。
6. 下载锁 `data/.locks/pdf_download_*.lock` 未实现陈旧锁回收（§8 仅对提取锁提出该要求），进程异常退出后需手工删锁才能重试——登记为已知风险，未擅自扩大方案范围。

---

## 十二、确认事项与结论

2026-11-11 逐项确认完毕，结论如下。本节为设计依据的一部分；如需推翻，按 §0.5 升主版本重新审核。

| # | 事项 | 结论 | 落地影响 |
|---|---|---|---|
| 1 | 默认开启缓存 | **批准**：`PDF_EXTRACT_CACHE_ENABLED=true` 默认生效 | 直接调用原子命令即命中缓存，重跑用 `--force`（§6.3） |
| 2 | `PDF_EXTRACT_CACHE_TTL_DAYS` 默认 0 | **批准**：不按时间失效 | 仅 sha256 / 参数 / schema / 产物完整性变化才 miss（§6.4） |
| 3 | 放弃旧版兼容 | **批准**：旧产物不识别、不迁移、不登记 | `601899_2025_annual` 重跑一次（471.6 s + 一次云端配额）；12 份 `reports/{公司名}/` PDF 重新下载（约 300 MB） |
| 4 | §9 清理清单 | **不执行**：不删除任何既有文件 | §9 全部改为"原地保留"；工具不提供 `--prune` 入口 |
| 5 | `extract_index.json` 记录配额估算 | **不记录**：不加"页数 × 分段数"字段 | 成本统计改查云端后台；索引只记定位与命中信息（§3.2） |
| 6 | 业务键靠 `download_index.json` 反查 | **接受**：文件名不承载业务键 | 索引丢失即视为未下载，需重新下载（§3.3 规则 4） |

> 6 项均已确认，设计定稿。进入开发仍需显式批准（§0.3 状态流转）。

---

> 本方案已于 2026-11-12 按 §11.8 完成 P0~P4 实施，代码、测试、文档同步落地（执行记录见 §11.9）。
