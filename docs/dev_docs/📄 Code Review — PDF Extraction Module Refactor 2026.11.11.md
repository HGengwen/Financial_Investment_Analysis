# 📄 Code Review — PDF Extraction Module Refactor

**Scope:** 57 files changed · 16 new modules · +~4,900 / −~1,100 lines

------

## 1. High-Level Summary (TL;DR)

- **Impact:** 🔴 **High** — The PDF extraction tool `tools/common/pdf_extract.py` is **completely rewritten**. The old `pdf-inspector` (Rust) + Tesseract OCR pipeline is **deleted and replaced** by a new `pdf_extract_core/` package implementing a **cloud-first MinerU VLM engine with an automatic local PyMuPDF fallback**, plus a full quality/repair/metadata layer. This touches the data ingestion path for every A-share/HK/US research skill.
- **Key Changes:**
  - ✨ **New package `tools/common/pdf_extract_core/`** — 16 modules splitting config, data models, engine protocol, MinerU REST client, local PyMuPDF engine, normalizer, merger, quality metrics, router, preflight, and exporters.
  - 🐛 **Root-cause fix for garbled text** — the old "CJK ratio < 30% ⇒ OCR whole 352-page document" heuristic was both over- and under-triggering. Garbling is now detected **per page** with 4 hard criteria and only **warns**; the VLM path eliminates the encoding problem at the source.
  - ⚠️ **OCR capability removed entirely** — no `pytesseract`/`pillow`/`--force-ocr`/`--ocr-langs`; no image export, no `assets/` directory.
  - ✨ **New subcommands**: `extract` (bundle output), `diagnose` (offline preflight + routing), `usage` (cloud quota).
  - ✨ **New capability layer**: page-level routing (`keep`/`review`/`reparse`), cross-page table merging, duplicate-table dedup, and a **9-section quality report**.
  - ⚠️ **Cloud upload consent gate** — `MINERU_API_KEY` **and** `PDF_EXTRACT_UPLOAD_ACK=true` are both required before any byte leaves the machine.
  - 📚 25 skill/docs files updated; 2 new design docs added (one already-implemented, one "待审核" cache plan).

------

## 2. Visual Overview (Code & Logic Map)

### 2.1 New Architecture — `pdf_extract_core` package

```
graph TD
    CLI["tools/common/pdf_extract.py<br/>CLI shell: 7 subcommands, JSON stdout, exit 0/1/2"]

    subgraph CORE["tools/common/pdf_extract_core/"]
        CFG["config.py<br/>Settings / load_settings()<br/>CLI > env > .env > default"]
        MODELS["models.py<br/>Block / PageInfo / Document<br/>TableMetrics / PageQuality"]
        ROUTER["router.py<br/>decide() / route_page()<br/>drop_boilerplate()"]
        PIPE["pipeline.py<br/>run() / subset_document()"]
        PRE["preflight.py<br/>profile_pdf() / plan_chunks()<br/>engine_status() / usage_info()"]
        FACTORY["engines/__init__.py<br/>create_engine(name)"]
        LOCAL["engines/local.py<br/>LocalEngine.extract()<br/>classify() / extract_text_layer()"]
        MAPI["engines/mineru_api.py<br/>MineruEngine.extract()<br/>_create_task/_upload/_poll_task"]
        MSUP["engines/mineru_support.py<br/>plan_ranges_by_sections()<br/>raise_for_status() / raise_for_code()"]
        NORM["normalizer.py<br/>normalize(payload, page_offset)"]
        MPAY["mineru_payload.py<br/>find_table_html() / v2_text()"]
        TBL["table_html.py<br/>table_html_to_rows()"]
        QUAL["quality.py<br/>detect_garbled() / table_metrics()<br/>page_metrics() / build_quality_report()"]
        MERGE["merger.py<br/>cleanup_blocks() / deduplicate_tables()<br/>sort_blocks() / merge_cross_page_tables()"]
        EXP["exporters.py<br/>render_markdown() / write_outputs()<br/>OutputPaths"]
    end

    CLI --> CFG
    CLI --> PIPE
    CLI --> ROUTER
    CLI --> PRE
    CLI --> EXP
    PIPE --> ROUTER
    PIPE --> FACTORY
    PIPE --> MERGE
    FACTORY --> LOCAL
    FACTORY --> MAPI
    MAPI --> MSUP
    MAPI --> NORM
    NORM --> MPAY
    NORM --> TBL
    LOCAL --> QUAL
    QUAL --> ROUTER
    EXP --> QUAL
    MODELS -.shared data contract.-> PIPE

    style CLI fill:#bbdefb,color:#0d47a1
    style PIPE fill:#c8e6c9,color:#1a5e20
    style MAPI fill:#fff3e0,color:#e65100
    style LOCAL fill:#f3e5f5,color:#7b1fa2
    style QUAL fill:#e8f5e9,color:#1b5e20
```

### 2.2 Engine Routing & Degradation Flow

```
flowchart TD
    START["run(pdf_path, settings, pages)"] --> DECIDE{"decide(settings)"}
    DECIDE -->|"engine == local"| LE["LocalEngine.extract()<br/>PyMuPDF text layer + find_tables()"]
    DECIDE -->|"engine == mineru"| MR{"_require_ready()"}
    DECIDE -->|"auto"| AUTO{"api_key AND upload_ack?"}

    AUTO -->|"both true"| MR
    AUTO -->|"missing key"| LE
    AUTO -->|"upload_ack false"| LE

    MR -->|"OK"| PRE1["_stage_one_profile()<br/>profile_pdf(): TOC + headings"]
    MR -->|"EngineUnavailable"| RAISE["raise EngineUnavailable<br/>fallback_cmd = --engine local"]

    PRE1 --> CHUNK{"pages > max_pages_per_chunk?"}
    CHUNK -->|"no"| PARSE["_parse_chunk()"]
    CHUNK -->|"yes + allow_chunking"| SECT["plan_ranges_by_sections()<br/>split on section boundaries"]
    CHUNK -->|"yes + no chunking"| QUOTA["raise EngineQuotaError"]
    SECT --> PARSE

    PARSE["_parse_chunk()<br/>create task -> PUT upload -> poll -> download ZIP"]
    PARSE --> NORM["normalize(payload, page_offset)"]
    NORM --> REPARSE{"allow_reparse AND<br/>route == reparse?"}
    REPARSE -->|"yes"| RP["_reparse_invalid_pages()<br/>re-submit bad pages"]
    REPARSE -->|"no"| CLEAN
    RP --> CLEAN["drop_boilerplate()<br/>deduplicate_tables()"]
    CLEAN --> ISLOCAL{"result.engine == local?"}
    ISLOCAL -->|"yes"| DEGRADED["doc.merges = []<br/>warn: no cross-page merge"]
    ISLOCAL -->|"no"| SORT["sort_blocks()<br/>merge_cross_page_tables()"]
    SORT --> DONE["ExtractionResult"]
    DEGRADED --> DONE

    LE --> CLEAN

    ERR["EngineError raised by cloud"] -->|"settings.engine == auto"| FALLBACK["fallback_reason set<br/>retry with LocalEngine"]
    FALLBACK --> LE

    style START fill:#eceff1,color:#263238
    style DECIDE fill:#fff3e0,color:#e65100
    style LE fill:#f3e5f5,color:#7b1fa2
    style PARSE fill:#bbdefb,color:#0d47a1
    style DEGRADED fill:#ffebee,color:#b71c1c
    style FALLBACK fill:#ffebee,color:#b71c1c
    style RAISE fill:#ffebee,color:#b71c1c
```

### 2.3 MinerU Cloud Sequence

```
sequenceDiagram
    participant U as CLI / pipeline.run()
    participant E as MineruEngine
    participant S as mineru_support
    participant API as MinerU v4 API
    participant N as normalizer

    U->>E: extract(pdf_path, settings, pages, profile)
    E->>E: _require_ready(settings) — key + upload_ack
    E->>S: page_count(path) via PyMuPDF
    E->>API: GET /usage (probe limits)
    API-->>E: max_pages_per_file / max_file_size_bytes
    E->>E: size check -> EngineQuotaError if too big
    E->>E: _plan_ranges() -> [(start,end), ...]
    loop per chunk
        E->>API: POST /file-urls/batch (files, model_version, language, page_ranges)
        API-->>E: batch_id + presigned file_urls
        E->>API: PUT presigned URL (no Authorization header)
        loop poll until terminal state
            E->>API: GET /extract-results/batch/{batch_id}
            API-->>E: state / full_zip_url
        end
        E->>API: GET full_zip_url (no Authorization header)
        API-->>E: ZIP bytes
        E->>E: _download_payload() picks layout/middle_json/content_list(_v2)
        E->>N: normalize(payload, page_offset=start)
        N-->>E: (blocks, page_infos)
    end
    E->>E: _reparse_invalid_pages() for route == reparse
    E-->>U: ExtractionResult(doc, engine="mineru", task_id, degraded=False)
```

### 2.4 Unified Data Model

```
classDiagram
    class Block {
        +str type  "text/title/table/equation"
        +int page  "0-indexed"
        +str text
        +int level
        +list rows
        +str table_html
        +BBox bbox
        +bool rotated
        +is_table()
    }
    class PageInfo {
        +int page
        +int char_count
        +bool text_layer
        +int image_count
        +int table_count
        +bool multi_column
        +bool garbled
        +list garble_flags
        +bool needs_manual_review
    }
    class Document {
        +Path source
        +int page_count
        +list pages
        +list blocks
        +str title
        +str pdf_type
        +list warnings
        +list merges
        +text_content()
        +pages_with_tables()
        +pages_with_columns()
        +garble_pages()
    }
    class TableMetrics {
        +int rows
        +int cols
        +float col_consistency
        +float empty_ratio
        +float numeric_ratio
        +int merged_cells
        +bool valid
    }
    class PageQuality {
        +int page
        +int chars
        +int images
        +int tables
        +float empty_ratio
        +float col_consistency
        +str route  "keep/review/reparse"
        +str note
    }
    class ExtractionResult {
        +Document doc
        +str engine
        +bool degraded
        +str degraded_reason
        +int elapsed_ms
        +dict settings_snapshot
        +str task_id
        +list reparse_pages
    }
    class Classification {
        +str pdf_type
        +int page_count
        +list pages_needing_ocr
        +float confidence
        +bool encrypted
        +list garbled_pages
        +list text_pages
    }

    Document "1" *-- "many" Block
    Document "1" *-- "many" PageInfo
    ExtractionResult "1" *-- "1" Document
    Classification ..> PageInfo : mirrors
    PageQuality ..> TableMetrics : aggregates per page
```

------

## 3. Detailed Change Analysis

### 3.1 🆕 Component: `pdf_extract_core` — the new extraction core

**What Changed:** A brand-new internal package (16 modules, ~3,500 lines) that owns *all* extraction logic. `pdf_extract.py` is now a thin CLI shell that only parses args, calls `run()`, and prints JSON.

| Module                      | Key Public API                                               | Responsibility                                               |
| :-------------------------- | :----------------------------------------------------------- | :----------------------------------------------------------- |
| `config.py`                 | `Settings`, `load_settings()`                                | Typed config; precedence **CLI > env > `.env` > default** via `python-dotenv` + `dataclass.replace` |
| `models.py`                 | `Block`, `PageInfo`, `Document`, `TableMetrics`, `PageQuality`, `Classification`, `ExtractionResult`, `MarkdownResult` | Pure data contract (`@dataclass(slots=True)`) — replaces naked dicts |
| `router.py`                 | `decide()`, `route_page()`, `reparse_page()`, `drop_boilerplate()` | Engine choice + **page-level routing** (`keep`/`review`/`reparse`) |
| `pipeline.py`               | `run()`, `subset_document()`                                 | 3-stage orchestration: route → preflight → engine → cleanup → result |
| `preflight.py`              | `profile_pdf()`, `plan_chunks()`, `engine_status()`, `usage_info()` | **Zero-cost, zero-upload** local scan: pages, size, scanned pages, header/footer candidates, TOC/section boundaries |
| `engines/base.py`           | `EngineProtocol`, `EngineError` family                       | Engine protocol + 6 typed exceptions (`Unavailable`/`Auth`/`Quota`/`Network`/`Timeout`/`Schema`) |
| `engines/mineru_api.py`     | `MineruEngine.extract()`                                     | Cloud VLM: quota probe → create task → presigned upload → poll → ZIP download → normalize |
| `engines/mineru_support.py` | 20+ pure helpers                                             | Limits parsing, chunk planning, HTTP/business-code → exception mapping |
| `engines/local.py`          | `LocalEngine.extract()`, `classify()`, `extract_text_layer()` | PyMuPDF fallback: text layer + `find_tables()`; **no OCR, no rendering** |
| `engines/table_detect.py`   | `collect_tables()`                                           | Lines-strategy + residual text-strategy table detection, bbox-IoU dedup |
| `normalizer.py`             | `normalize()`                                                | `layout.json` / `middle_json` / `content_list(_v2)` → unified `Block` model |
| `mineru_payload.py`         | `search_nested()`, `find_table_html()`, `v2_text()`          | "Find the field" helpers for MinerU's shifting payload shapes |
| `table_html.py`             | `table_html_to_rows()`                                       | HTML → rectangular cell array; expands `rowspan`/`colspan`   |
| `quality.py`                | `detect_garbled()`, `table_metrics()`, `page_metrics()`, `build_quality_report()` | Metrics **and the 9-section Markdown quality report**        |
| `merger.py`                 | `cleanup_blocks()`, `deduplicate_tables()`, `sort_blocks()`, `merge_cross_page_tables()`, `apply_page_reparse()` | Boilerplate stripping, cross-page table stitching            |
| `exporters.py`              | `render_markdown()`, `write_outputs()`, `OutputPaths`        | Artifact writing; path rules centralized here                |

------

### 3.2 🔀 Component: CLI rewrite — `tools/common/pdf_extract.py`

**What Changed:** All `pdf_inspector` calls and every Tesseract/OCR code path are deleted. The file now delegates to `pdf_extract_core`.

**Removed (breaking):**

| Removed                                                      | Reason                           |
| :----------------------------------------------------------- | :------------------------------- |
| `import pdf_inspector` + `pdf_inspector.{classify_pdf,extract_text,process_pdf}` | Replaced by PyMuPDF / MinerU     |
| `_ocr_extract_text()`, `_tesseract_available()`, `_get_tesseract_langs()`, `_is_garbled_text()`, `_RE_CJK` | OCR capability deleted entirely  |
| `--force-ocr`, `--ocr-langs` CLI flags                       | Same                             |
| `ocr_fallback`, `ocr_reason` JSON fields                     | Same                             |
| `TESSERACT_PATH` env var, `logging` module usage             | Unnecessary after simplification |

**Added CLI surface:**

| Flag / Subcommand                        | Type       | Semantics                                                    | Notes                                   |
| :--------------------------------------- | :--------- | :----------------------------------------------------------- | :-------------------------------------- |
| `extract`                                | subcommand | Writes a **bundle directory** (MD + quality report + optional JSON) | New primary entry point                 |
| `diagnose`                               | subcommand | Engine routing + local preflight + chunk preview             | **Never uploads**, never consumes quota |
| `usage`                                  | subcommand | MinerU quota & per-file limits                               | Graceful `available=false` when no key  |
| `--engine {auto,mineru,local}`           | flag       | Engine selection                                             | `auto` = cloud if key+ack, else local   |
| `--ack-upload`                           | flag       | One-shot upload consent (not persisted to `.env`)            |                                         |
| `--pages`                                | flag       | **0-based** page expression (`0-5,10`)                       |                                         |
| `--page-range`                           | flag       | **1-based** range (`1-3,5`), mutually exclusive with `--pages` | Rejects `0` with a clear message        |
| `--bundle`                               | flag       | Directory package output                                     | `extract` enables by default            |
| `--emit-json`                            | flag       | Adds `content_list.json` + `document.json`                   | Implies `--bundle`                      |
| `--quality-report`                       | flag       | Standalone quality report                                    |                                         |
| `--quiet` / `--no-print`                 | flag       | Omit body text from stdout JSON                              |                                         |
| `--language {ch,en,ch_tra}`              | flag       | Cloud only                                                   |                                         |
| `--model-version {auto,pipeline,vlm}`    | flag       | Cloud only                                                   |                                         |
| `--tier {flash,basic,standard,advanced}` | flag       | `flash/basic→pipeline`, `standard/advanced→vlm`              |                                         |
| `--allow-chunking` / `--no-chunking`     | flag       | Mutually exclusive                                           | Cloud only                              |
| `--no-reparse`                           | flag       | Disable page-level reparse                                   | Cloud only                              |

**Public Python API changes (⚠️ breaking for external callers):**

| Symbol                 | Before                                                 | After                                                        |
| :--------------------- | :----------------------------------------------------- | :----------------------------------------------------------- |
| `classify_pdf_doc()`   | → `pdf_inspector.PdfClassification`                    | → `Classification` (own dataclass)                           |
| `extract_plain_text()` | → `str` (from pdf-inspector)                           | → `str` (from `extract_text_layer`)                          |
| `extract_markdown()`   | → `pdf_inspector.PdfResult`                            | → `MarkdownResult`                                           |
| `run_all()`            | `(pdf, pages, save_md, out_dir, force_ocr, ocr_langs)` | `(pdf, pages, save_md, out_dir, *, bundle, emit_json, quality_report, settings)` — `force_ocr`/`ocr_langs` removed |

**Behavioral change worth noting:** `run_all()` no longer short-circuits scanned PDFs to an empty payload — it now actually extracts (locally, degraded) and reports `scanned: true` alongside real content.

------

### 3.3 🧭 Component: Routing, Degradation & the Upload-Consent Gate

**What Changed:** A hard safety gate now sits **before any network call**, plus runtime auto-fallback.

```
# router.py — decide()
if engine == "local":   return Decision("local",  "显式指定本地引擎", degraded=False)
if engine == "mineru":  _require_cloud_ready(settings)          # raises EngineUnavailable
# auto:
if not settings.api_key_configured: return Decision("local", "MINERU_API_KEY 未配置…", degraded=True)
if not settings.upload_ack:          return Decision("local", "未确认数据外发…", degraded=True)
```

| Scenario                                | Engine used     | `degraded` | Exit code                                |
| :-------------------------------------- | :-------------- | :--------- | :--------------------------------------- |
| `--engine auto`, key + ack present      | `mineru`        | `false`    | 0                                        |
| `--engine auto`, no key                 | `local`         | `true`     | 0                                        |
| `--engine auto`, ack not granted        | `local`         | `true`     | 0                                        |
| `--engine auto`, cloud fails at runtime | `local` (retry) | `true`     | 0                                        |
| `--engine mineru`, no key / no ack      | —               | —          | **1** + `fallback_cmd: "--engine local"` |
| `--engine mineru`, runtime failure      | —               | —          | **1** (no fallback)                      |

------

### 3.4 📊 Component: Quality Metrics, Routing & the 9-Section Report

**Garbled detection** (`quality.py::detect_garbled`) — now **per page**, warn-only, never triggers OCR:

| #    | Criterion                                                | Threshold                           | Rationale                                            |
| :--- | :------------------------------------------------------- | :---------------------------------- | :--------------------------------------------------- |
| 1    | Unicode replacement chars `U+FFFD`                       | ≥ 3 **and** ratio > 0.5 %           | Broken decode                                        |
| 2    | Unicode Private Use Area `U+E000–F8FF`                   | ratio ≥ 5 %                         | Font-private mapping (icon glyphs excluded by ratio) |
| 3    | Foreign scripts (Tibetan / Ethiopic / Arabic / Cyrillic) | ratio ≥ 5 %, **only for `ch`/`en`** | Classic Adobe-CNS1 mis-mapping symptom               |
| 4    | Mojibake fragments (`Ã…`, `â€`, `ã€`)                    | ≥ 3 hits                            | UTF-8 read as Latin-1                                |

**Table metrics** (`quality.py::table_metrics`): `rows`, `cols` (mode), `col_consistency`, `empty_ratio`, `numeric_ratio` (handles `1,234.5`, `¥`, `%`, `(123)`), `merged_cells` (rowspan/colspan ≥ 2), `valid`.

**Page routing** (`router.py::route_page`):

| Condition                                                    | Route     | Action                                                       |
| :----------------------------------------------------------- | :-------- | :----------------------------------------------------------- |
| Garbled **or** image-only page (no text layer)               | `review`  | Human review required                                        |
| Has tables **and** avg `col_consistency` < threshold **or** avg `empty_ratio` > threshold | `reparse` | **Cloud only** — re-submit those pages (capped by `max_reparse_pages`, default 5) |
| Otherwise                                                    | `keep`    | —                                                            |

**Quality report** (`build_quality_report`) — fixed 9 sections: Task Overview · Summary · Page Quality · Table Detail · Reparse Records · Cross-page Merges · Review Suggestions · Warnings · Thresholds & Caveats. It explicitly documents that the local engine measures the *native* text layer while cloud measures *VLM-recognized* text — a meaningful semantic difference.

------

### 3.5 🧹 Component: Post-processing (`merger.py`)

**What Changed:** New deterministic post-processing pipeline, applied in strict order:

`cleanup_blocks()` → `deduplicate_tables()` → `sort_blocks()` → `merge_cross_page_tables()`

| Function                    | Logic                                                        | Guard                                                        |
| :-------------------------- | :----------------------------------------------------------- | :----------------------------------------------------------- |
| `cleanup_blocks()`          | Strips repeated header/footer lines + pure page-number lines | Only **text** blocks — table blocks untouched, so continuation headers survive |
| `deduplicate_tables()`      | Removes byte-identical duplicate tables **within the same page** | HTML compared with whitespace stripped; else `rows` serialization |
| `sort_blocks()`             | Stable sort by `(page, bbox.y, bbox.x)`                      | —                                                            |
| `merge_cross_page_tables()` | Stitches a table that ends page *p* with one starting page *p+1* | Requires: previous block is page-*p*'s last, next is page-*p+1*'s first, **same mode column count ≥ 2**, **header similarity ≥ 0.8** (NFKC-normalized, punctuation/whitespace stripped), and ≥ 2 rows |

⚠️ **Local engine deliberately skips** `sort_blocks()` and `merge_cross_page_tables()` — the degraded path targets "readable & searchable", not layout refinement. This is documented in the quality report and asserted in tests.

------

### 3.6 ☁️ Component: MinerU Cloud Engine (`engines/mineru_api.py`)

**What Changed:** Full MinerU v4 REST integration with a typed exception family.

| Step        | Endpoint                                | Key detail                                                   |
| :---------- | :-------------------------------------- | :----------------------------------------------------------- |
| Quota probe | `GET /usage`                            | Extracts `max_pages_per_file`, `max_file_size_bytes`; **failure only warns** (limits become `None`) |
| Size check  | —                                       | Raises `EngineQuotaError` if bytes > server limit            |
| Create task | `POST /file-urls/batch`                 | Body: `files[{name, data_id=sha256[:32], page_ranges?}]`, `model_version`, `language` |
| Upload      | `PUT <presigned URL>`                   | **Authorization header stripped** (`auth=False`) so the signature isn't broken; `413` → `EngineQuotaError` |
| Poll        | `GET /extract-results/batch/{batch_id}` | Terminal states `{completed, done, success, finished}`; failure `{failed, error, canceled, cancelled}`; 5xx treated as transient; **5 consecutive** transport failures → `EngineNetworkError` |
| Download    | `GET <full_zip_url>`                    | ZIP parsed in memory; file preference order `layout.json → middle_json.json → content_list_v2.json → content_list.json` |

**HTTP/business-code → exception mapping** (`mineru_support.py`):

| Condition                                                    | Exception            |
| :----------------------------------------------------------- | :------------------- |
| HTTP 401 / 403                                               | `EngineAuthError`    |
| HTTP 429 / 413, or message containing `quota`/`limit`/`配额`/`上限` | `EngineQuotaError`   |
| HTTP 408                                                     | `EngineTimeoutError` |
| HTTP ≥ 500                                                   | `EngineNetworkError` |
| Biz code ∈ `{-60005,-60006,-60009,-60018,-60019}`            | `EngineQuotaError`   |
| Biz code ∈ `{-60013}`                                        | `EngineAuthError`    |
| Biz code ∈ `{-60001,-60007,-60008,-60022}`                   | `EngineNetworkError` |
| Bad ZIP / missing JSON                                       | `EngineSchemaError`  |

**Chunking** — effective limit = `min(max_pages_per_chunk, server max_pages_per_file)`. When over limit and `allow_chunking=true`, splitting prefers **section boundaries** (from the preflight TOC) but only cuts where the remainder is ≥ `limit/2` pages, otherwise it hard-cuts by page count to avoid 1–2 page fragments. Chunk results are re-based with `page_offset` so **final page numbers stay continuous**.

**Model-version / tier mapping** (`config.py`):

| Tier       | Resolved `model_version`                              |
| :--------- | :---------------------------------------------------- |
| `flash`    | `pipeline`                                            |
| `basic`    | `pipeline`                                            |
| `standard` | `vlm`                                                 |
| `advanced` | `vlm`                                                 |
| *(empty)*  | Falls back to `model_version` setting (default `vlm`) |

------

### 3.7 📦 Component: Output Artifacts (`exporters.py`)

**What Changed:** Path rules centralized; bundle layout introduced.

| Mode                           | Artifacts         | Paths                                                        |
| :----------------------------- | :---------------- | :----------------------------------------------------------- |
| Default single file            | Markdown          | `reports/pdf/{stem}.md`                                      |
| `--quality-report` (no bundle) | MD + report       | `reports/pdf/{stem}.md`, `reports/pdf/{stem}.quality_report.md` |
| `--bundle` / `extract`         | Bundle dir        | `reports/pdf/{stem}/{stem}.md`, `reports/pdf/{stem}/quality_report.md` |
| `--emit-json`                  | + structured JSON | `reports/pdf/{stem}/content_list.json`, `reports/pdf/{stem}/document.json` |

- Output root is **always** repo-root `reports/pdf`, independent of the PDF's location.
- **No `assets/` directory**; no `![]()` image references in Markdown.
- ⚠️ **No caching** — re-running **overwrites** same-named outputs (documented explicitly; a caching design doc is included but marked *待审核 / not implemented*).

------

### 3.8 ⚙️ Component: Dependencies & Environment

**`requirements.txt`:**

| Package          | Before                    | After                  | Purpose                                                      |
| :--------------- | :------------------------ | :--------------------- | :----------------------------------------------------------- |
| `pdf-inspector`  | ✅ present                 | ❌ **removed**          | Replaced by the new core                                     |
| `pytesseract`    | ✅ present                 | ❌ **removed**          | OCR deleted                                                  |
| `pillow`         | ✅ present                 | ❌ **removed**          | OCR deleted                                                  |
| `pymupdf`        | ✅ present (OCR rendering) | ✅ **kept, repurposed** | Now the **local fallback engine** (text layer + `find_tables`) |
| `httpx`          | —                         | ➕ **added**            | MinerU cloud client; supports `MockTransport` injection      |
| `beautifulsoup4` | —                         | ➕ **added**            | `table_html_to_rows()` — HTML → cell matrix                  |

**`.env.example` — 18 new keys:**

| Key                                     | Default                     | Purpose                                |
| :-------------------------------------- | :-------------------------- | :------------------------------------- |
| `MINERU_API_KEY`                        | *(empty)*                   | Cloud VLM auth                         |
| `MINERU_API_URL`                        | `https://mineru.net/api/v4` | API base                               |
| `PDF_EXTRACT_ENGINE`                    | `auto`                      | `auto` / `mineru` / `local`            |
| `PDF_EXTRACT_MODEL_VERSION`             | `vlm`                       | `auto` / `pipeline` / `vlm`            |
| `PDF_EXTRACT_LANGUAGE`                  | `ch`                        | `ch` / `en` / `ch_tra`                 |
| `PDF_EXTRACT_ENABLE_TABLE`              | `true`                      | Table detection toggle                 |
| `PDF_EXTRACT_ENABLE_FORMULA`            | `true`                      | Formula detection toggle               |
| `PDF_EXTRACT_UPLOAD_ACK`                | `false`                     | **Data-egress consent**                |
| `PDF_EXTRACT_POLL_INTERVAL_S`           | `1.0`                       | Poll interval                          |
| `PDF_EXTRACT_TASK_TIMEOUT_S`            | `3600`                      | Poll timeout                           |
| `PDF_EXTRACT_MAX_PAGES_PER_CHUNK`       | `200`                       | Chunk size cap                         |
| `PDF_EXTRACT_OUTPUT_DIR`                | `reports/pdf`               | Output root                            |
| `PDF_EXTRACT_LOG_LEVEL`                 | `INFO`                      | Log level                              |
| `PDF_EXTRACT_TIER`                      | *(empty)*                   | `flash`/`basic`/`standard`/`advanced`  |
| `PDF_EXTRACT_ALLOW_REPARSE`             | `true`                      | Page-level reparse (cloud only)        |
| `PDF_EXTRACT_MAX_REPARSE_PAGES`         | `5`                         | Reparse cap (cloud only)               |
| `PDF_EXTRACT_ALLOW_CHUNKING`            | `true`                      | Section-boundary chunking (cloud only) |
| `PDF_EXTRACT_EMPTY_RATIO_THRESHOLD`     | `0.30`                      | Table validity threshold               |
| `PDF_EXTRACT_COL_CONSISTENCY_THRESHOLD` | `0.80`                      | Table validity threshold               |

------

### 3.9 🧪 Component: Tests

| File                                           | Change                                                       |
| :--------------------------------------------- | :----------------------------------------------------------- |
| `tests/common/test_pdf_extract.py`             | Rewritten — mocks now target module-level names (`tool.classify`, `tool.run`, `tool.extract_text_layer`) instead of `tool.pdf_inspector.*`. Added `_dummy_pdf`/`_classification`/`_extraction` helpers, parametrized invalid page specs, and new `--page-range` 1-based tests |
| `tests/common/test_pdf_extract_mineru_mock.py` | **New (732 lines)** — a `FakeMineruServer` via `httpx.MockTransport` covering routing, upload-ack blocking, full flow, timeout, 401, 352-page chunking, and normalizer behaviour. Asserts **presigned URLs carry no `Authorization` header** |
| `tests/common/test_pdf_extract_integration.py` | Updated — autouse fixture forces the **local engine** (so a developer `.env` with a real key can't make tests hit the cloud); added `_ANNUAL_OCR_PAGES` (17 pages: 107, 112–127) and a test asserting the degraded path skips cross-page merge |

------

### 3.10 📚 Component: Skills, Docs & Auxiliary Files

| Area                                                     | Change                                                       |
| :------------------------------------------------------- | :----------------------------------------------------------- |
| `.trae/skills/tools-scripts/pdf-extraction.md`           | **Rewritten (659 → 234 lines)** — new dual-engine table, 7 subcommands, parameter table, output layout, quality-report field guide, caching semantics |
| 25 other `.trae/skills/**` files                         | Consistent swap of `--force-ocr --ocr-langs chi_tra+eng` → `--pages 0-10` / `--engine mineru`; updated "扫描版 PDF 无法提取" fallback guidance |
| `CLAUDE.md`                                              | Dependency list, tool table, and new env-var documentation   |
| `tools/common/annual_report_parser.py`                   | Docstring path updated: `cninfo_reports/extracted/x.md` → `reports/pdf/x.md` |
| `docs/dev_docs/PDF提取模块重构方案-云端VLM与本地降级.md` | **New (751 lines)** — the implemented v8 design: root-cause analysis (R1–R4), acceptance criteria A1–A6, architecture, chunking/reparse semantics, verification results |
| `docs/dev_docs/PDF下载与提取统一缓存管理方案.md`         | **New (442 lines)** — *待审核 (not implemented)* plan for unified download+extraction caching: per-artifact `extract_meta.json`, global `data/pdf/extract_index.json`, `--force` override, parameter-aware directory naming |

------

## 4. Impact & Risk Assessment

### 🔴 Breaking Changes

| Area             | Breaking Detail                                              | Mitigation                                                   |
| :--------------- | :----------------------------------------------------------- | :----------------------------------------------------------- |
| **Dependencies** | `pdf-inspector`, `pytesseract`, `pillow` removed. Any environment still expecting `pdf_inspector` will fail | Update `pip install -r requirements.txt`; add `httpx`, `beautifulsoup4` |
| **Python API**   | `classify_pdf_doc()` / `extract_markdown()` return types changed (`PdfClassification`/`PdfResult` → `Classification`/`MarkdownResult`) | Update any importing code                                    |
| **CLI flags**    | `--force-ocr` and `--ocr-langs` **removed**; `--pages` semantics now 0-based **and** competes with new 1-based `--page-range` | Skills already updated in this diff; external callers must migrate |
| **JSON fields**  | `ocr_fallback`, `ocr_reason` removed. New fields added: `engine`, `degraded`, `degraded_reason`, `garbled_pages`, `review_pages`, `invalid_tables`, `reparse_pages`, `task_id`, `model_version` | JSON is additive except the two removed OCR fields           |
| **Output paths** | Bundle output moved to `reports/pdf/{stem}/{stem}.md`        | `annual_report_parser` docstring updated; downstream skill paths updated |
| **Data egress**  | Cloud path **uploads the PDF to a third party**              | Gated by `MINERU_API_KEY` **+** `PDF_EXTRACT_UPLOAD_ACK`; `--ack-upload` is one-shot |
| **Exit codes**   | Preserved (0 / 1 / 2) ✅ — but `--engine mineru` without credentials now exits **1** where the old code may have succeeded locally | Documented in `fallback_cmd`                                 |

### ⚠️ Risk Assessment

| Risk                                               | Severity  | Detail                                                       |
| :------------------------------------------------- | :-------- | :----------------------------------------------------------- |
| **Cost / quota amplification**                     | 🔴 High    | The `text` subcommand previously ran a *local* extraction. It now goes through the **full cloud pipeline** (`enable_table=False` only disables table parsing — the PDF is still uploaded and VLM-parsed). A 352-page doc ≈ 470 s + quota. Also, `auto` mode retries locally after a cloud failure, doing the work twice |
| **Local output is materially lower fidelity**      | 🟠 Medium  | No cross-page merge, no block sorting, no reparse, no formula detection. Table structure "may be incomplete". Any skill silently consuming degraded output could read degraded data as authoritative — the quality report mitigates this but only if consumed |
| **Parallel agents → duplicate uploads**            | 🟠 Medium  | No idempotency/caching/locking. Concurrent subagents on the same PDF each submit a cloud task. Explicitly flagged in the (unimplemented) caching doc |
| **Sample-vs-full overwrite**                       | 🟠 Medium  | Artifact paths are keyed only on `{stem}` — a page-range subset overwrites the full extraction. Documented, but not yet fixed |
| **Garbled-text detection is advisory only**        | 🟡 Low-Med | On the local path, garbled pages are only *warned* about; the content is still emitted. Consumers must check `garbled_pages` |
| **Contract drift risk from MinerU payload shapes** | 🟡 Low     | Handled by `mineru_payload.search_nested()` + multi-format fallback, but a new MinerU response shape could silently degrade to text-only |
| **CLI `text` on a 352-page file**                  | 🟡 Low     | Now performs a full engine run instead of a cheap local read — slower and more expensive than before |
| **`_scan_flag` note text changed**                 | 🟢 Low     | Now says *"建议改用 `--engine mineru` 云端解析"* instead of referring to an OCR flow |

### 🧪 Testing Suggestions for the Reviewer

**Cloud path (requires `MINERU_API_KEY` + ack):**

1. `diagnose` on the 352-page annual report → confirm `section_source == "toc"`, `section_count`, `planned_chunks` splits at ≤ 200 pages.
2. `usage` → confirm `available=true` and correct `max_pages_per_file`.
3. `extract` full annual report → verify `quality_report.md` shows **table count ≥ 18** and **col_consistency ≥ 0.80** (acceptance criterion A3).
4. Spot-check pages 10–22 and 178–212 for garbled glyphs / column drift (A1).
5. Verify the 17 text-layer-less pages (107, 112–127) are recovered by the cloud path but **flagged** on the local path.

**Local / degraded path:** 6. Clear `MINERU_API_KEY` → confirm `engine == "local"`, `degraded == true`, and a non-empty `degraded_reason`. 7. Confirm `doc.merges == []` and the warning *"本地引擎未执行块排序与跨页表格合并"* is present. 8. Verify the local path **never** uploads (assert zero HTTP calls in the mock server).

**Chunking & reparse:** 9. Force `PDF_EXTRACT_MAX_PAGES_PER_CHUNK=50` on a 352-page doc → verify page numbers stay **continuous** across chunks (the `page_offset` re-basing). 10. Set `PDF_EXTRACT_ALLOW_CHUNKING=false` → confirm `EngineQuotaError` + exit code 1 + actionable `fallback_cmd`. 11. Set `PDF_EXTRACT_ALLOW_REPARSE=false` → confirm the report says "命中 N 个待重解析页，但未启用页级重解析".

**CLI contract:** 12. `--pages 0-5,10` (0-based) and `--page-range 1-3,5` (1-based) → confirm `--page-range 0-2` is **rejected** with a "1 基" message. 13. Passing both `--pages` and `--page-range` → argparse `SystemExit`. 14. `markdown`/`all` with `--bundle --emit-json` → confirm all 4 artifacts land in `reports/pdf/{stem}/` and **no `assets/`** is created.

**Regression:** 15. Confirm `detect`/`text`/`markdown`/`all` still emit `{"success", "data", "meta"}` and exit `0/1/2` as before. 16. Run `annual_report_parser.py` against a **bundle** path (`reports/pdf/{stem}/{stem}.md`) — its docstring was updated to match.

------

### ✅ Review Verdict

This is a **well-structured, high-quality architectural refactor**. The separation into `pdf_extract_core` (with a single stable CLI entry point), the typed exception family, the deliberate "local path ≠ cloud path" semantics, and the `httpx.MockTransport`-based test harness are all strong choices. The upload-consent gate and the honest degradation reporting (`degraded=true` + explicit reason + a report section that spells out *what the local engine does not do*) are especially well handled.

**The two items to watch before merging:** the **cost/quota amplification** of the `text` subcommand now running through the cloud pipeline, and the **absence of any caching or locking** — the latter already has a design doc in the diff but is marked *待审核 / not implemented*.