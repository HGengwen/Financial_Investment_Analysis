# PDF 下载与提取统一缓存管理方案

> 对象：`tools/a_share/stock_equity.py`（下载层）、`tools/common/pdf_extract.py` + `tools/common/pdf_extract_core/`（提取层）、`.trae/skills/`（使用层）
> 状态：**待审核**（未开发）
> 撰写日期：2026-11-11
> 前置方案：[PDF提取模块重构方案-云端VLM与本地降级.md](./PDF提取模块重构方案-云端VLM与本地降级.md)（v8，已完成）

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
├── {stem}/                   # 全量 + 默认参数（保持既有路径，零迁移）
│   ├── {stem}.md
│   ├── quality_report.md
│   ├── content_list.json     # 仅 --emit-json
│   ├── document.json         # 仅 --emit-json
│   └── extract_meta.json     # ★ 新增：缓存元数据
└── {stem}__{fingerprint}/    # 抽样 / 非默认参数
    └── （同上）
```

### 3.1 目录命名规则

| 条件 | 目录名 |
|---|---|
| `page_scope == full` 且参数为默认集 | `{stem}`（兼容存量，不产生迁移） |
| 其它（抽样页、指定引擎、非默认模型/阈值） | `{stem}__{fingerprint[:12]}` |

`fingerprint = sha256(canonical_json)[:12]`，`canonical_json` 见 §4.1。

**两种产物形态都必须能命中**（17 个 SKILL.md 现用 `--save-md` 单文件模式，28 处命令不做改写）：

| 形态 | 触发条件 | 产物路径 | 元数据位置 |
|---|---|---|---|
| 目录包 | `--bundle` / `--emit-json` / `extract` | `{stem}/` 或 `{stem}__{fp}/` | `{stem}/extract_meta.json` |
| 单文件 | 仅 `--save-md`（无 bundle） | `{stem}.md` 或 `{stem}__{fp}.md` | 同目录 sidecar `{stem}.meta.json` / `{stem}__{fp}.meta.json` |

> sidecar 与产物同目录同前缀，删除产物即删除元数据，不会留下"有 meta 无产物"的孤儿状态。两种形态共用 §4.1 同一 fingerprint，互不影响。

### 3.2 元数据结构（`extract_meta.json` / `{stem}.meta.json`）

两种形态共用同一 schema，仅 `artifacts` 内的文件名不同。

```json
{
  "schema_version": 1,
  "created_at": "2026-11-11T15:20:31+08:00",
  "status": "ok",
  "degraded": false,
  "degraded_reason": null,
  "fingerprint": "3f9a1c7b2d40",
  "source": {
    "path": "f:/Financial_Investment_Analysis/cninfo_reports/601899_紫金矿业_2025年报.pdf",
    "name": "601899_紫金矿业_2025年报.pdf",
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
    "markdown": "601899_紫金矿业_2025年报.md",
    "quality_report": "quality_report.md",
    "content_list": "content_list.json",
    "document_json": "document.json"
  },
  "tool_version": "pdf_extract/2.0",
  "legacy": false
}
```

- `legacy: true`：迁移脚本为存量产物补写的标记，**`trusted` 语义为 false**，不参与命中（避免用 35 页抽样冒充全量）。
- `status`：`ok` / `degraded` / `failed`。**只有 `ok` 参与命中**；`degraded` 仅在请求引擎同为 `local` 时命中（云端请求不认本地产物）。

---

## 四、缓存键与命中判定

### 4.1 缓存键（canonical）

```python
canonical = {
    "v": 1,
    "source_sha256": sha256_of_pdf,        # 缺失时回退 f"{size}:{mtime_ns}"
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
2. 计算 fingerprint → 定位候选：目录包看 {stem}/ 与 {stem}__{fp}/，单文件看 {stem}.meta.json 与 {stem}__{fp}.meta.json
3. 读 meta 文件
   ├─ 不存在 → miss(no_meta)
   ├─ legacy=true → miss(legacy)
   ├─ status != ok（且非 local↔local 的 degraded） → miss(status)
   ├─ request.* 与当前请求不等 → miss(param_drift)
   ├─ source.sha256 不等（或 size/mtime 不等） → miss(source_changed)
   └─ 产物完整性校验失败（见下） → miss(artifact_broken)
4. 全通过 → hit：直接返回产物路径，不调用引擎
```

**产物完整性校验**：
- 目录包：`artifacts.markdown` 存在且 `size > 0`；`quality_report.md` 含 9 个章节标题（复用现有报告结构校验）；`emit_json` 时 `content_list.json` / `document.json` 能被 `json.load` 且非空；
- 单文件：`{stem}.md` 存在且 `size > 0`（无质量报告与 JSON 要求）；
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

保留现有体积阈值判断作为第一道低成本闸门，补三道：

1. **sha256 + 索引**
   - 下载成功后计算 `sha256`，写入 `data/pdf/download_index.json`：
     ```json
     {"601899|2025|annual": {"path": "...", "size": 83932160, "sha256": "...", "source_url": "...", "announcement_title": "...", "downloaded_at": "..."}}
     ```
   - 下载请求前先查索引：命中的路径仍存在且 `size` 一致 → 跳过；索引缺失则回退现有同名+体积判断。
2. **原子落盘**：下载到 `{name}.pdf.part`，完成后 `os.replace`；中断不会留下"看起来完整"的半文件。
3. **并发锁**：`data/.locks/pdf_download_{code}_{year}_{type}.lock`，`os.O_CREAT|O_EXCL` 建立，超时 60 s。

新增参数：`--force-download`（忽略索引与体积判断强制重下）、`--report-dir` 保持兼容。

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
| `markdown` 分支（L778-808） | 同上；`bundle=False` 时按单文件 sidecar meta 判定（§3.1） |
| `run_all`（L258-353） | 同上；`save_md` 单文件走 sidecar meta |
| `write_outputs`（`exporters.py` L110） | 落盘后调用 `write_meta` + `upsert_index`（目录包写 `extract_meta.json`，单文件写 `{stem}.meta.json`）；写文件改为 `.tmp` → `os.replace` |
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
  "target_dir": "reports/pdf/601899_紫金矿业_2025年报",
  "meta_path": ".../extract_meta.json",
  "created_at": "2026-11-11T15:20:31+08:00",
  "source_sha256": "9d3f..."
}
```

`reason` 取值：`hit` / `no_meta` / `legacy` / `status` / `param_drift` / `source_changed` / `artifact_broken` / `artifact_modified` / `disabled` / `forced` / `locked`。

### 6.5 退出码

| 退出码 | 含义 |
|---|---|
| 0 / 1 / 2 | 不变（成功 / 处理失败 / 文件不存在） |
| **3（新增）** | `--cache-only` 未命中 |

---

## 七、使用层约定（技能文件）

不改命令形态，只加约束，避免 17 个 SKILL.md（28 处命令）全部重写：

### 7.1 在 `.trae/skills/tools-scripts/pdf-extraction.md` 增加「标准前置三步」

```
1. 查：  python tools/common/pdf_extract.py markdown <pdf> --cache-status
         → cache.hit=true 且 page_scope 与需求一致 → 直接读取 cache.target_path，禁止重新提取
2. 提取：命中则跳过；未命中才执行（缓存默认开启，命令无需额外参数）
         python tools/common/pdf_extract.py markdown <pdf> --save-md --out-dir reports/pdf
         # 需要质量报告与 JSON 时改用 --bundle --emit-json
3. 复核：需要更新数据时才加 --force（须在报告中注明"已强制重提取"）
```

### 7.2 调用技能统一追加一句硬约束

在 11.6 列出的 17 个 SKILL.md 中，首次出现 PDF 提取命令处统一插入：

> **缓存优先**：提取前必须先确认产物元数据存在且 `status=ok`（目录包 `reports/pdf/{stem}/extract_meta.json`，单文件 `reports/pdf/{stem}.meta.json`）；存在则直接读取既有产物，禁止重复调用云端引擎。确需重跑须使用 `--force` 并在报告中注明。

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

## 九、迁移与清理

### 9.1 存量产物迁移（一次性）

脚本：`tools/common/pdf_cache_migrate.py`（用后即删，或保留为 `--migrate` 子命令）

- 扫描 `reports/pdf/*/`（目录包）与 `reports/pdf/*.md`（单文件）：
  - 已有 `extract_meta.json` → 跳过；
  - 无 meta → 写最小 meta：`legacy=true`、`status=unknown`、`sha256=null`、`page_count` 从 `document.json` 或 Markdown 推断（推断不到就置 `null`）。
- **不伪造 `sha256`，不猜测页范围**；`legacy=true` 的产物不参与命中，只用于让 Agent 看见"这里有一份旧产物，可信度未知"。
- 生成迁移报告：目录 → 页数推断 → 是否被认定为可信（本方案下全部不可信）。

### 9.2 清理（需用户确认后执行）

| 目标 | 建议 |
|---|---|
| `reports/pdf/_probe`、`601899_2025年报-full`（空目录） | 删除 |
| `data/tmp_pdf_smoke`、`data/tmp_pdf_smoke2`、`data/tmp_*.txt/json/py/html` | 删除（与本方案无关的历史残留） |
| `reports/pdf/300274_2025年报_markdown.md`（817 B）、`601899_2026半年报.md`（4170 B） | 标记为 legacy 后由用户决定是否重跑，**不自动删除** |
| `reports/pdf/601899_2025年报`（35 页抽样目录） | 迁移后改名为 `601899_2025年报__{fingerprint}`，避免与全量冲突 |

---

## 十、测试与验收

### 10.1 单元测试（`tests/common/test_pdf_cache.py`）

| 用例 | 断言 |
|---|---|
| `test_fingerprint_stable_under_key_order` | 同参数不同书写顺序 → 同 fingerprint |
| `test_pages_and_page_range_equivalent` | `--pages 177-211` 与 `--page-range 178-212` → 同 fingerprint |
| `test_fingerprint_changes_on_engine_and_threshold` | 引擎/模型/阈值任一变化 → fingerprint 变化 |
| `test_hit_rejects_missing_meta` | 无 meta → miss(no_meta) |
| `test_hit_rejects_legacy` | `legacy=true` → miss(legacy) |
| `test_hit_rejects_source_changed` | sha256 变化 → miss(source_changed) |
| `test_hit_rejects_broken_content_list` | `content_list.json` 截断 → miss(artifact_broken) |
| `test_degraded_not_hit_for_cloud_request` | `status=degraded, engine=local` + 当前请求 mineru → miss |
| `test_force_bypasses_hit` | `--force` → 必跑引擎 |
| `test_lock_exclusive` | 两进程/两线程 → 仅一个进入引擎 |

### 10.2 集成测试（`tests/common/test_pdf_extract_integration.py` 追加）

- 同一 PDF 连续两次 `markdown --bundle --emit-json`：第二次 `cache.hit=true`、`duration_ms < 500`，且 **monkeypatch 引擎抛异常证明未被调用**。
- 抽样后跑全量：两个目录并存，`extract_meta.json` 的 `page_scope` 分别为 `pages:178-212` 与 `full`，互不覆盖。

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

### 11.1 总览（20 项）

| # | 文件 | 类型 | 阶段 | 改动量（估） |
|---|---|---|---|---|
| 1 | `tools/common/pdf_extract_core/cache.py` | **新建** | P0/P1 | +260 行 |
| 2 | `tools/common/pdf_extract.py` | 修改 | P0/P1 | +120 行 |
| 3 | `tools/common/pdf_extract_core/exporters.py` | 修改 | P0 | +55 行 |
| 4 | `tools/common/pdf_extract_core/config.py` | 修改 | P0/P1 | +18 行 |
| 5 | `tools/common/pdf_extract_core/__init__.py` | 修改 | P0 | +12 行 |
| 6 | `tools/a_share/stock_equity.py` | 修改 | P2 | +90 行 |
| 7 | `tests/common/test_pdf_cache.py` | **新建** | P4 | +220 行 |
| 8 | `tests/common/test_pdf_extract_integration.py` | 修改 | P4 | +45 行 |
| 9 | `tools/common/pdf_cache_migrate.py` | **新建（一次性）** | P3 | +140 行 |
| 10 | `.env` | 修改 | P4 | +3 行 |
| 11 | `.env.example` | 修改 | P4 | +3 行 |
| 12 | `.trae/skills/tools-scripts/pdf-extraction.md` | 修改 | P3 | +40 行 |
| 13 | `.trae/skills/tools-scripts/common-tools-guide.md` | 修改 | P3 | +2 行 |
| 14 | `.trae/skills/tools-scripts/annual-report-parser.md` | 核对 | P3 | 0~2 行 |
| 15 | 17 个 `SKILL.md`（见 11.6） | 修改 | P3 | 每文件 +3 行 |
| 16 | `docs/A股工具使用指南.md` | 修改 | P3 | +2 行 |
| 17 | `CLAUDE.md` | 修改 | P3 | +1 行 |
| 18 | 20 个 `README.md`（见 11.6） | 可选同步 | P3 第二批 | 每处 +1 参数 |
| 19 | `docs/dev_docs/PDF提取模块重构方案-云端VLM与本地降级.md` | 修改 | P4 | +8 行（新增 §14.8） |
| 20 | 本文档（状态行回填） | 修改 | 每阶段末 | 1 行 |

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
| `_resolve_target` L96-107 | 签名加 `fingerprint=""`、`page_scope="full"`；非默认参数 → `output_dir / f"{stem}__{fingerprint[:12]}"` |
| `write_outputs` L110-166 | 加 `fingerprint` / `page_scope`；L143、L149、L154、L160 四处 `write_text` 改 `_atomic_write`；末尾写元数据 |
| 新增 `_atomic_write` | 约 14 行，参照 `a_stock_cache.py` L576-588 的 `.tmp` → `os.replace` |
| 新增单文件分支 | `bundle=False` 时写 `{stem}.meta.json`（与 md 同目录） |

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
| 模块常量 | `_get_min_full_report_size_kb` L543 附近 | 新增 `DOWNLOAD_INDEX` 路径常量 | +2 |
| 索引读写 | 同上 | 新增 `_load_download_index()` / `_save_download_index()`（原子写） | +45 |
| 并发锁 | 同上 | 新增 `_download_lock(code, year, report_type)` 上下文管理器 | +25 |
| 索引命中 | `download_report` L849 现有判断**之前** | 先查索引（code+year+type），路径存在且 size 一致 → 跳过 | +12 |
| 原子落盘 | `download_report` 下载写入分支 | `.pdf.part` 写完再 `os.replace` | +6 |
| 登记索引 | 下载成功后 | 计算 `sha256` + 写来源元数据 | +15 |
| CLI | `main` L1073-1086 | 新增 `--force-download` | +5 |
| Usage | 文件头 L20-40 | 补一条示例 | +2 |

### 11.3 新建文件职责

| 文件 | 职责 | 对外接口 |
|---|---|---|
| `pdf_extract_core/cache.py` | fingerprint 计算、meta 定位/读写、命中判定、索引维护、锁 | `build_fingerprint`、`locate_meta`、`check_hit`、`write_meta`、`read_meta`、`upsert_index`、`acquire_lock`、`normalize_pages` |
| `tools/common/pdf_cache_migrate.py` | 存量产物补 `legacy` 元数据；输出迁移报告 | CLI：`scan --root reports/pdf`（默认 dry-run）、`apply` |
| `tests/common/test_pdf_cache.py` | §10.1 的 10 个单元用例 | pytest |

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
| `tests/common/test_pdf_cache.py` | **新建**，覆盖 §10.1 十个用例 |
| `tests/common/test_pdf_extract_integration.py` | 追加 2 个用例（二次命中、抽样/全量并存）；复用该文件已有的 `force_local_engine` autouse fixture，无需新增 fixture |
| `tests/common/test_pdf_extract.py` | 不动（旧用例仍需全绿） |

### 11.6 技能与文档清单

**必须修改：17 个 `SKILL.md`，28 处命令**（命令本身不改，仅在首个提取命令前插入 §7.2 的 3 行约束块）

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

**必须修改：工具与规范文档（5 个）**

| 文件 | 改动 |
|---|---|
| `.trae/skills/tools-scripts/pdf-extraction.md` | 新增「标准前置三步」、4 个新参数说明、两种产物形态与元数据位置、`--cache-status` 输出示例 |
| `.trae/skills/tools-scripts/common-tools-guide.md` | `pdf_extract.py` 一行命令示例补缓存说明 |
| `docs/A股工具使用指南.md` | `stock_equity.py` 行补 `--force-download`；下载章节补索引复用说明 |
| `CLAUDE.md` | 「数据缓存」条目补一句：PDF 下载/提取产物缓存位于 `data/pdf/`，提取默认命中缓存，重跑用 `--force` |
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
| `reports/pdf` 既有全量目录路径 `{stem}` | 保证零迁移 |
| `data/a_share`、`data/hk_stock`、`data/us_stock` 等既有缓存模块 | 与本方案无耦合 |

### 11.8 实施分期

| 阶段 | 内容 | 涉及清单编号 | 风险 |
|---|---|---|---|
| **P0** | fingerprint + meta + 命中判定 + 两种产物形态 + `--force` / `--cache-status` | 1、2、3、4、5 | **中**：默认启用缓存改变"重跑即刷新"直觉，需同步 P3 文档给出 `--force` 说明 |
| **P1** | 并发锁、`--cache-only` 退出码 3、全局索引 | 1、2、4 | 低 |
| **P2** | 下载层 sha256 + 原子写 + 下载索引 + `--force-download` | 6 | 低（保留原体积判断为兜底） |
| **P3** | 工具文档、17 个 SKILL.md 约束、存量迁移、20 个 README（可选） | 9、12~18 | 低（文档为主） |
| **P4** | 单元/集成测试、全量验收、`.env` 同步、v8 方案增量记录 | 7、8、10、11、19、20 | 低 |

---

## 十二、待确认事项

1. **默认开启缓存**是否可接受？（替代方案：默认关闭，仅技能显式传 `--cache-status` 时生效——更保守，但达不到"杜绝重复"的目标）
2. **`PDF_EXTRACT_CACHE_TTL_DAYS` 默认 0（不按时间失效）**是否可接受？年报 PDF 内容不变，时间失效只会重复消耗云端配额。
3. **存量产物全部标记 `legacy` 不可信**（包括 `601899_2025年报/full2` 全量产物）——是否需要为已完成验收的全量产物手工补一条 `ok` 记录，避免重跑 471.6 s？
4. §9.2 的清理清单是否执行？`data/tmp_*` 与 `reports/pdf/_probe` 属历史残留，删除不可逆。
5. 是否需要在 `extract_index.json` 中额外记录**云端配额消耗估算**（页数 × 分段数），用于后续成本统计？

---

> 本方案仅描述改造设计，**未修改任何代码**。经确认后再进入 P0 开发。
