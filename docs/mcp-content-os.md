# MCP Content OS

**Status:** plan (written 2026-12-16). Phase 1 partly built: `pyq_mcp.py`, `exam_mcp.py`, `pdf_mcp.py` in the BFF.
**Related:** `docs/tools.md` (compute tools + the BFF MCP suites), `docs/knowledge-base.md` (KB), `TODO.md`.

## 1. Goal

Make `/api/tools/mcp` the single operating surface for producing Outstagram/Pariksha content: a model
(Gemini, Claude, ...) drives two closed loops through plain tool calls, with no chat state on the server.

1. **PYQ explanation loop** — claim a batch of unexplained past-paper questions, write explanations as
   JSONL, validate, fix, submit.
2. **Exam & book PDF parsing loop** — scout an exam PDF, parse it with deterministic primitives (text layer,
   bounding boxes, figure crops), assemble a Pariksha exam set or a Markdown book, validate, save.

The model does perception and reasoning; the tools do compute, storage and validation. The MCP connection
carries nothing: every call is independent, and all state lives in SQLite (queues, leases) or R2 (files), so
sessions can run in parallel, retry, or resume without coordination.

## 2. Principles

- **Stateless transport, stateful services.** No MCP session state; leases and status columns replace it.
- **Deterministic before generative.** Text layers, bounding boxes, crops and LaTeX checks are exact tools;
  the model is only asked for the part that needs judgement.
- **Validate before submit.** Every write tool re-runs the validator; a batch is merged atomically or not at all.
- **No box disk for bulk data.** PDFs are parsed in memory and crops go straight to R2 (the Oracle box keeps
  ~1.6 GB free).
- **JSON in, JSON out.** Every tool returns a JSON object; failures return `{"error": "..."}` with `isError`.
- **Same contracts everywhere.** Exam-set JSON matches Pariksha's `ExamConfig`; question JSON matches
  `outstagram.lib.schemas`; explanation JSONL matches the pyq queue.

## 3. Architecture

```
model ──MCP /api/tools/mcp──┬── compute tools (SymPy, KaTeX, RDKit, python_exec, ...)   [tools container]
                            ├── kb_*     knowledge base search/read                    [BFF + SQLite]
                            ├── pyq_*    explanation queue                            [BFF + SQLite]
                            ├── exam_*   Pariksha exam-set validation and drafts      [BFF + /state]
                            └── pdf_*    PDF scouting/parsing and figure crops        [BFF + R2]
```

- `agentcyto/bff/app.py` routes `tools/call` and merges each module's `TOOL_DEFS` into `tools/list`.
- Modules follow one shape: `TOOL_DEFS`, `TOOL_NAMES`, `call_tool(name, arguments) -> (text, is_error)`.
- The same endpoint is reachable on the box (`127.0.0.1:8890`) and publicly through nginx with the master key.

## 4. Loop A: PYQ explanations (`pyq_*`)

Already built (`agentcyto/bff/pyq_mcp.py`, queue table `pyq_queue`).

```
pyq_claim_batch(count=10, exam?)  -> questions JSON (with figure refs), 30-minute lease
        │
        ▼  model writes one JSON object per line:
           {"id", "verdict": "agree|disagree|unsure", "hints", "explanation", "key_equations", "key_note"}
pyq_validate_batch(jsonl)        -> schema, KaTeX, option-label leaks, word count, per-line errors
        │  (fix and validate again until clean)
        ▼
pyq_submit_batch(jsonl)          -> agree → results, disagree/unsure → flagged, queue advances atomically
```

Design notes:
- Validation and submission share one validator, so submit can never accept what validate rejected.
- Leases expire, so a dropped session's items return to `pending` instead of being lost.
- `pyq_status` exposes queue counts for the model to decide whether to claim more.
- Figures are referenced today; attaching them as MCP image content is a Phase 3 item.

## 5. Loop B: exam & book PDF parsing (`pdf_*` + `exam_*`)

### 5.1 Scout

```
pdf_inspect(url | r2_key)
  → {pages, kind: text|scan|mixed, text_pages, chars_per_page, toc, page_size_pt, metadata}
```

The decision the model makes from it:
- **text** → `pdf_extract_text(pages="1-5")` and work on the text layer.
- **scan** → `pdf_crop_figure(page, full-page bbox, dpi=200)` for page images, then read them visually.
- **mixed** → both, chapter by chapter.

### 5.2 Parse

Per page or region the model:
1. reads the text blocks (with bounding boxes) or the page crop,
2. splits questions and options,
3. wraps maths in `$...$` and checks each equation with `latex_check`,
4. crops each figure with `pdf_crop_figure(page, bbox)` → R2 key + presigned URL,
5. emits one question record per line (JSONL).

`pdf_extract_text` returns `blocks: [{bbox, text}]` in PDF points, so a figure's bbox can be taken from the
text around it instead of guessed.

### 5.3 Assemble

```
exam_validate(exam_json)            -> schema, options/answers, key_equations, hints, explanation_source
        │ (fix)
        ▼
exam_save_draft(slug, exam_json)     -> /state/exams/<slug>.json for admin review / publish
```

Books use the same primitives: extract every chapter page range from the TOC, write Markdown, and (Phase 2)
save it into the KB source tree `repo/<skill>/` so it can be ingested like any other KB document.

### 5.4 The closed loop

The same claim → produce → validate → submit cycle as Loop A, with the PDF acting as the "queue": the model
walks pages in order, keeps a small JSONL of records, validates at the end, and submits once.

## 6. Data contracts

| Object | Shape |
|---|---|
| PDF source | `url` (public http(s)) or `r2_key` (private bucket, prefix optional) |
| `pdf_inspect` | `{pages, kind, text_pages, chars_total, chars_per_page, encrypted, page_size_pt, toc[], metadata}` |
| `pdf_extract_text` | `{pages: [{page, text, blocks: [{bbox: [x0,y0,x1,y1], text}]}], truncated}` |
| `pdf_crop_figure` | `{r2_key, url (1 h), bytes, width, height, dpi, clip}` |
| Explanation JSONL | `{id, verdict, hints[], explanation, key_equations[{latex,name,when}], key_note}` |
| Exam set | Pariksha `ExamConfig` `{name, sections[{name, questions[]}]}` or `Question[]` |
| Question | `{question, options[{label, value}], answer_label / answer_labels / answer_value / answer_range, marks, negative, section, key_equations, hints, explanation_source, figures}` |
| Book Markdown | front matter (`skill`, `title`, `source`, `pages`), chapters as headings, `$...$`/`$$...$$` maths |

## 7. Storage

| Where | What | Lifetime |
|---|---|---|
| R2 `outstagram` (private) | `pyq-src/<exam>/<year>/…` original papers | permanent |
| R2 `outstagram` | `agentcyto-pdf/<file>` uploaded working PDFs | permanent (manual cleanup) |
| R2 `outstagram` | `agentcyto-pdf/figures/<sha16>.png` crops, content-addressed | permanent |
| BFF `/state/exams` | `exam_*` drafts (`<slug>.json`) | until published |
| BFF SQLite `agentcyto.db` | `pyq_queue`, leases, jobs, sessions | operational |
| KB `repo/<skill>/` | Markdown books after submission | permanent |

## 8. Security and limits

- URL fetching goes through the same public-host check as web search (`websearch._public_host`), re-checked
  after redirects; only `http(s)`.
- 60 MB per PDF, 60 pages / 200k characters per extraction call, 300 dpi cap on crops.
- No PDF or crop is written to the box disk; everything is memory → R2.
- R2 credentials stay in the environment; keys are never logged, presigned URLs expire after an hour.
- KB writes keep the outsie Google admin gate; MCP calls sit behind the existing BFF auth boundary.
- Tool errors are returned as text (`isError: true`), never raised into the MCP transport.

## 9. End-to-end workflows

### 9.1 School exam paper → Pariksha exam set

```
pdf_inspect(r2_key)                       # 70 pages, text
pdf_extract_text(pages="1-10")             # blocks + bboxes
  … per page: model splits questions, latex_check each equation, pdf_crop_figure for each diagram
exam_validate(records as Question[])       # schema + KaTeX
exam_save_draft("jeem_2025_23jan_s2", …)   # admin reviews and publishes
```

### 9.2 PDF → Markdown book

```
pdf_inspect → toc
for each chapter: pdf_extract_text(pages) → Markdown with $…$ maths, figures via pdf_crop_figure
exam/book submit (Phase 2) → repo/<skill>/<book>.md → KB ingest
```

### 9.3 Explanation batch

```
pyq_claim_batch(10, exam="JEE_MAIN") → write → pyq_validate_batch → pyq_submit_batch
```

## 10. Phases

- **Phase 1 (done / this change):** `pyq_*` queue tools, `exam_*` validate/draft tools, `pdf_inspect`,
  `pdf_extract_text`, `pdf_crop_figure → R2`, wired into `/api/tools/mcp`.
- **Phase 2:** `book_save` (Markdown into `repo/<skill>/`), `exam_submit` (straight to Pariksha), page-image
  cache in R2 so a re-run does not re-render, a `pdf_status` job view, figure bboxes verified against the text
  layer.
- **Phase 3:** one `task_*` tool that exposes the current task from the queue (claim → output JSONL →
  validate → submit automatically), per-item lease renewal, MCP image content for figures, cost accounting per
  tool call.
- **Phase 4:** dashboards, regression tests (parser fixtures per exam), model routing (strong model for
  scanned pages, thrifty for text), Hinglish translation queue.

## 11. Open decisions

1. Do exam drafts live on the box (`/state/exams`) or go straight to Pariksha's admin API?
2. Figure URLs: presigned (private) or a public bucket domain like the PYQ pipeline's `outsiebucket`?
3. Should the parsing loop live in MCP only, or share code with the `pyq-extract` Cloud Run worker?
4. Model budget: which gateway model for scanned pages (measured: `opencode-gemini-4-argon` ≈ 50 s/page,
   `agy-gemini-4-hydrogen-high` ≈ 66 s/page, `heavy` cannot see images)?

## 12. Acceptance tests

- `pdf_inspect` on a text paper reports `kind=text`; on a scan, `kind=scan`.
- `pdf_extract_text` block bboxes match the visible text (spot-check 5 blocks per paper).
- `pdf_crop_figure` uploads a PNG whose pixel size = clip × dpi/72, and the presigned URL returns it.
- `exam_validate` rejects a missing `answer_label` on an MCQ and an unbalanced `$`.
- `pyq_validate_batch` rejects an option-label leak and a bad KaTeX equation; `pyq_submit_batch` merges only
  after the same checks pass.
- A full paper round-trip: PDF → records → exam draft → published paper visible in the Pariksha admin.
