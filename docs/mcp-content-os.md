# MCP Content OS

**Status:** living plan (written 2026-12-16, updated 2026-12-16 evening with the first pilot results).
**Related:** `docs/tools.md` (compute tools + the BFF MCP suites), `docs/knowledge-base.md` (KB), `TODO.md`,
`../SCHOOL_PYQ_PLAN.md` in the workspace (school past papers), `ORACLE_INTERACTION_GUIDE.md` (the box).

> **Split on 2026-12-17.** The admin/content side now lives in the **Pariksha OS MCP** on outsie
> (`https://outsie.aryan.cfd/mcp/pariksha`, OAuth; `outstagram-server/src/repository/pariksha_mcp.py`): every pariksha
> admin action as a tool, plus `pyq_queue_status` / `pyq_claim_batch` / `pyq_validate_batch` / `pyq_submit_batch`
> (proxied to this box's `/api/tools/pyq/{status,claim,validate,submit}`; the queue itself stays in `pyq_mcp.py`) and
> `exam_validate` / `exam_save_draft` / `exam_list_drafts` / `exam_get_draft` / `exam_delete_draft` (drafts in the
> private bucket; `exam_mcp.py` was removed). `/api/tools/mcp` here keeps scientific computing + knowledge: compute
> tools (incl. `tikz_render`), `kb_*` and `pdf_*`. A content loop now uses both servers: Pariksha OS for the queue
> and drafts, agentcyto for KB lookups, computation and figures. The tool names below are unchanged except
> `pyq_status` → `pyq_queue_status`.

## 1. Goal

Make `/api/tools/mcp` the single operating surface for producing Outstagram/Pariksha content: a model
(Gemini, Claude, ...) drives closed loops through plain tool calls, with no chat state on the server.

1. **PYQ explanation loop** - claim a batch of past-paper questions, write the missing pieces as JSONL
   (key, explanation, hints, key equations), validate, fix, submit.
2. **Exam & book PDF parsing loop** - scout an exam PDF, parse it with deterministic primitives (text layer,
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
                            ├── pyq_*    explanation/key queue                        [BFF + SQLite]
                            ├── exam_*   Pariksha exam-set validation and drafts      [BFF + /state]
                            └── pdf_*    PDF scouting/parsing and figure crops        [BFF + R2]
```

- `agentcyto/bff/app.py` routes `tools/call` and merges each module's `TOOL_DEFS` into `tools/list`.
- Modules follow one shape: `TOOL_DEFS`, `TOOL_NAMES`, `call_tool(name, arguments) -> (text, is_error)`.
- The tool list on the box (2026-12-16) is 29 tools: 14 compute, 5 `kb_*`, 4 `pyq_*`, 3 `exam_*`, 3 `pdf_*`.
- The same endpoint is reachable on the box (`127.0.0.1:8890`) and publicly through nginx with the master key.

## 4. Progress (2026-12-16)

Built and deployed during the first real content run:

- [x] `pyq_mcp.py`: `pyq_status`, `pyq_claim_batch`, `pyq_validate_batch`, `pyq_submit_batch` (30-minute leases).
- [x] `exam_mcp.py`: `exam_validate`, `exam_save_draft`, `exam_list_drafts`.
- [x] `pdf_mcp.py`: `pdf_inspect`, `pdf_extract_text`, `pdf_crop_figure` (R2 upload + presigned URL, no disk).
- [x] HTTP helpers for the server bridge in `app.py`: `POST /api/tools/pyq/seed`, `GET /api/tools/pyq/status`,
      `GET /api/tools/pyq/export`, `POST /api/tools/pyq/ack`, `POST /api/tools/pyq/void`.
- [x] `outstagram-server` bridge (`src/repository/pyq_explain_queue.py`) + admin endpoints
      `GET /api/pyq-explain/status`, `POST /api/pyq-explain/queue`, `POST /api/pyq-explain/merge`.
- [x] Pariksha admin tab "PYQ explanations" (`pariksha/src/admin/PyqExplainPanel.tsx`): counts, exam filter,
      limit, include-explained, Queue, Merge into content.
- [x] First real merges: 59 agreed explanations written into prod `pyqquestion` rows
      (`explanation`, `hints`, `key_equations`, `explanation_source='ai'`) and acked in the queue
      (`agree 0 → merged 59`), through the prod admin endpoint.
- [x] Content backfill: 12 missing official GATE papers (2007-2014, 2016, 2018, 2019, 2021) imported into prod
      from the local corpus; TIFR GS Physics 2027 (PhD) imported as `tifr_2027_phd`; the 5 `tifr_*_sol` coaching
      compilations deliberately skipped (they duplicate official TIFR papers).
- [x] Queue hygiene: 696 rows for papers not in prod were voided (payload kept), then 650 came back to pending
      once their papers were imported. Queue: `pending 1741, merged 59, flagged 1, void 46`.

Not deployed yet: `POST /api/tools/pyq/void` (committed to `main`, the box BFF still runs the previous image).

## 5. Findings

### 5.1 Models (measured 2026-12-16 through the gateway)

| Alias | Actually served | Vision? | Speed on a CUET page |
|---|---|---|---|
| `heavy` | `cli/codex@gpt-6-luna` | **no** ("I can't see the page image") | - |
| `light` | `nemotron-3.5-super-vl-120b` | yes | stalled >20 min on a dense page |
| `gemini-flash` | `gemini-flash-lite-latest` (Gemini 3.5 Flash Lite) | yes | ~15 s |
| `opencode-gemini-4-argon` | Gemini 4 (OpenCode) | yes | ~50 s |
| `agy-gemini-4-hydrogen-high` | Gemini 4 (AGY) | yes | ~66 s |

User decision (2026-12-16): **image-only PDFs get a strong vision model; text-layer PDFs are thrifted.**
Implemented in `forge/pyq/jobworker.py` (`PYQ_MODEL_STRONG`, default `opencode-gemini-4-argon`, switched
automatically when `render` reports `scan`); tagging always uses the thrifty model.

### 5.2 NTA PDFs and keys

- NTA's official "question paper" PDFs (TCS preview) carry a text layer with `Question Number`,
  `Question Id`, `Options :` + Option IDs and `Correct Marks / Wrong Marks` - readable deterministically.
  Several objects are corrupt (MuPDF syntax errors, a few pages with no text) but every page still renders.
- A final-key PDF covers **every shift of a session**, and an option ID of one shift can equal a question ID
  of another. Parsing must be anchored per subject block with alternating pairs, then matched against the
  paper's own question IDs; naive "next token after a QID" pairing produced wrong keys.
- JEE Main key blocks are `( Mathematics )`, `( Physics )`, `( Chemistry )`; each block is 25 pairs where
  numerical-answer questions have only a short value (parity breaks if short tokens are filtered).
- NEET papers print no Question IDs: its key is `Q.No -> option number`, joined by question number and
  booklet code (`Test Booklet Code : 45`). Multiple correct answers print as `1,2` (`A,B`).
- CUET papers are image-only scans, but they print Question IDs and Option IDs (verified with one vision
  call); the CUET key is by Question ID with option numbers (`1`-`4`) as answers.

### 5.2 School content gaps (prod)

- GATE 2007-2014 have **no keys at all**; 2016/2018/2019/2021 have partial keys (39/24/36/23 of 55).
  Keyless questions are skipped by `paper_exam`, so students never see them - explanations alone do not help.
- 1,044 prod PYQ questions had no explanation before the queue was seeded (TIFR 2010-2020 the largest hole).
- CBSE board papers are mostly subjective: `publish.to_question` skips `SUBJECTIVE`, so a CBSE Science
  paper yields only its MCQ section (17 of 39 for CBSE 10 2025) and those MCQs have no key without a
  marking-scheme parser (open decision, see `SCHOOL_PYQ_PLAN.md`).
- The explanation queue can only accept questions that already have a key (`answer_source != "none"`),
  which is why keyless papers cannot be enriched yet.

### 5.3 Pipeline bugs found by the pilots (all fixed)

- Windows local runs crashed on `read_text/write_text` without `encoding="utf-8"` (cp1252) in segment,
  validate, render, keys and compare.
- TCS previews repeat each question block: repeats were kept as `qNx2` variants; school papers are
  continuous so a repeat is now deduped (JEE Advanced is deduped per subject block).
- NAT answers like `3` were mistaken for option numbers; CUET option-number keys are now mapped only when
  the exam asks for it (`option_numbers=True`).
- Option labels printed as `1`-`4` were rejected by the schema; labels are normalised to A-H.
- JEE Advanced restarts numbering per subject; numbers are now `M1/P1/C1` (subject assigned by page block).
- JEE Main subject sections can be carried over wrongly from the previous page; the key's subject blocks
  now override them (`keys/<doc>.sections.json`, keeping the "Section A/B" suffix).
- Integer NAT answers were rejected by the schema; they are stringified.

## 6. Loop A: PYQ explanation and key generation (`pyq_*`)

Built for explanations (`agentcyto/bff/pyq_mcp.py`, table `pyq_queue`):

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

### 6.1 Flagged review (2026-12-18)

Questions held back as `flagged` (an earlier attempt was unsure/disagree or failed validation) can be reviewed
again by the external AI through the Pariksha OS MCP without mixing them into the normal `pending` claim:

```
pyq_claim_flagged(count=5, exam?)  -> flagged rows become 'recheck' (30-min lease); each question carries
                                      previous_attempt {verdict, key_note, problem, hints, explanation, ...}
        → model re-solves; if it confirms the key, submits the same explanation JSONL with verdict 'agree'
          (validate → submit) → row becomes agree → pyq_explain_merge writes it into the content DB
        → if still unsure/disagree it submits flagged again, keeping the new attempt on the row
```

- A stale `recheck` lease goes back to flagged review (never into the pending claim).
- The local explain runner's `flagged.jsonl` entries for questions still without an explanation in prod are
  pushed into the queue as flagged with their last attempt via `POST /api/tools/pyq/seed-flagged` (NDJSON
  `{id, exam, payload, attempt}`); already answered ids are skipped by the seeding script
  (`scripts/pyq/queue/seed_flagged.py` in the workspace).

Planned extension - **key tasks in the same loop** (user idea, 2026-12-16: "whatever's missing: key, explanation..."):

1. Queue items get a kind (`key` or `explain`), inferred from the payload (no answer → key task).
   The seeder splits on `answer_source == "none"` instead of skipping those rows.
2. `pyq_validate_batch` branches by kind: key items validate `{id, key: "C" | "A,B" | "42" | "1.2:1.4",
   why, confidence}` against the question's real option labels; explain items keep the current schema.
3. `pyq_submit_batch` stores both the same way (agree/flagged).
4. The server merge handles both: a key result writes `answer_label`/`answer_labels`/`answer_value`
   with `answer_source="ai_key"`, and immediately queues the explanation task for that question.
5. The Pariksha admin tab gains a "key" count; the Merge button handles both result types.

Status: built 2026-12-18 (agentcyto `pyq_mcp.py` + outstagram-server `pyq_explain_queue.py`). As built: key
tasks are queue rows `key:<question id>` (the explain row keeps the bare id, so both can exist); kind comes from
the id prefix; `pyq_claim_batch` / `pyq_claim_flagged` take `kind=key|explain` and tag each question with
`task`; a key result is `agree` when `confidence >= 0.8`, else flagged; `pyq_status` adds `key_tasks` counts.
Seed with `pyq_explain_queue_add kind=key` (questions with `answer_source = none`).

### 6.2 Flag review findings and fixes (2026-12-18)

The user ran batches through the Pariksha MCP and asked why so much was flagged. A look at the 60 most recent
flagged rows (108 flagged in all) showed:

| Pattern | Share of the 60 | Cause | Fix |
|---|---|---|---|
| "No answer key present" on an explain task | 14 | 562 pending explain rows were seeded before keys existed (`answer` empty); they were served as plain explain tasks | claims are rebuilt from the content DB; keyless rows become `key_explain` (below) |
| "alt text is incomplete, needs visual check" | ~15 | queue payloads are snapshots: 904 of 1089 figures carried only a local path (`figures/x.png`), no URL; prod has URLs for every figure | every figure gets a 10-minute presigned `view_url`; `pyq_figure_view` returns the image inline |
| official key wrong (arithmetic slip, factor 2/3, swapped curves) | ~20 | real key errors in the published paper, or our transcription | dispute case (below) |
| garbled transcription (lost `\sqrt`, overdots, `1/0`, duplicated options, wrong signs) | ~10 | text-layer extraction of maths | dispute ruling `question_defective` + `fix`; fix the text, then `pyq_requeue` |
| wrong figure attached (belongs to another question) | 3 | segmentation | recrop from the source PDF on outdev, `pyq_figure_replace`, `pyq_requeue` |
| ambiguous wording / no option matches / unit typo | ~8 | the paper itself | `question_defective` or `unresolvable`: a human decides |

The last three can't be solved by rereading the PDF or recropping alone. Note also that TIFR iPhD and PhD papers
share questions (`tifr_2016_iphd_qA5` and `tifr_2016_phd_qA5`), so one fix usually applies to both ids.

What changed:
- **Fresh claims** (outsie `pyq_explain_queue.refresh_claim`, run by the Pariksha MCP proxy on
  `pyq_claim_batch` / `pyq_claim_flagged`): each question is rebuilt from the content DB (stem, options, key,
  figures, `answer_source`, `paper`). The queue keeps `task`, `headstart`, `previous_attempt` and `requeue_note`.
- **Figures**: `view_url` = 10-minute presigned GET on the public `pariksha` bucket (outsie env `R2_*`).
  `pyq_figure_view {qid, index}` returns an MCP image block. `pyq_figure_replace {qid, index, content_base64,
  alt_text}` uploads a recrop as `pyq/<paper>/<qid>_f<n>_r<ts>.png` (the old object stays; old URL in `admin_audit`).
- **`key_explain`** (explain task for a question with `answer_source = none`): find the official key first (outdev
  workspace `data/pyqs/<exam>/`, `data/pyq_keys_pdf/`; TIFR prints the right option greyed/ticked), then official
  sites, and only then work it out. The explain line adds `key`, `key_source` (`official_pdf | official_web | ai`)
  and `key_evidence` (required for official). The merge writes the key (`official_key` or `ai_key`) and the
  explanation together.
- **Dispute cases** (`dispute:<question id>`): a flagged explain submission opens one, seeded with the flag reason
  as `headstart` (verdict, key_note, problem) and placed near the front (priority 50). The solver checks that
  claim instead of re-solving blind: `{id, ruling, why (20+ words), confidence, key?, fix?, explanation?, hints?,
  key_equations?}`. `key_correct` (conf >= 0.8) and `key_wrong` (conf >= 0.9, needs `key`) become agree and merge;
  `key_wrong` replaces the key as `ai_key` and audit-logs the old one. `question_defective` (needs `fix`) and
  `unresolvable` stay flagged for a human. An explain row that later agrees voids its open dispute. The 108 rows
  that were already flagged were backfilled (`POST /api/tools/pyq/open-disputes`). Counts: `dispute_cases`.
- **Requeue to the front**: `pyq_queue.priority` (claims order by `priority DESC`, then exam tier, then id);
  `pyq_requeue {ids, front=true, note}` puts any row back to pending above everything else, keeping its result
  as `previous_attempt`.
- **Auto-merge**: `pyq_submit_batch` through the Pariksha MCP merges agreed results into the content DB right
  away (explanation + hints + key_equations + keys). `pyq_explain_merge` still works by hand.

## 7. Loop B: exam & book PDF parsing (`pdf_*` + `exam_*`)

### 7.1 Scout

```
pdf_inspect(url | r2_key)
  → {pages, kind: text|scan|mixed, text_pages, chars_per_page, toc, page_size_pt, metadata}
```

- **text** → `pdf_extract_text(pages="1-5")` and work on the text layer.
- **scan** → `pdf_crop_figure(page, full-page bbox, dpi=200)` for page images, then read them visually.
- **mixed** → both, chapter by chapter.

### 7.2 Parse

Per page or region the model:
1. reads the text blocks (with bounding boxes) or the page crop,
2. splits questions and options,
3. wraps maths in `$...$` and checks each equation with `latex_check`,
4. crops each figure with `pdf_crop_figure(page, bbox)` → R2 key + presigned URL,
5. emits one question record per line (JSONL).

`pdf_extract_text` returns `blocks: [{bbox, text}]` in PDF points, so a figure's bbox can be taken from the
text around it instead of guessed.

### 7.3 Assemble

```
exam_validate(exam_json)            -> schema, options/answers, key_equations, hints, explanation_source
        │ (fix)
        ▼
exam_save_draft(slug, exam_json)     -> /state/exams/<slug>.json for admin review / publish
```

Books use the same primitives: extract every chapter page range from the TOC, write Markdown, and (Phase 2)
save it into the KB source tree `repo/<skill>/` so it can be ingested like any other KB document.

## 8. Data contracts

| Object | Shape |
|---|---|
| PDF source | `url` (public http(s)) or `r2_key` (private bucket, prefix optional) |
| `pdf_inspect` | `{pages, kind, text_pages, chars_total, chars_per_page, encrypted, page_size_pt, toc[], metadata}` |
| `pdf_extract_text` | `{pages: [{page, text, blocks: [{bbox: [x0,y0,x1,y1], text}]}], truncated}` |
| `pdf_crop_figure` | `{r2_key, url (1 h), bytes, width, height, dpi, clip}` |
| Explanation JSONL | `{id, verdict, hints[], explanation, key_equations[{latex,name,when}], key_note}` |
| Key JSONL | `{id: "key:<qid>", key: "C" / "A,C" / "42" / "1.2:1.4", why (20+ words), confidence 0..1}` |
| key_explain JSONL | explanation JSONL + `key`, `key_source` (`official_pdf \| official_web \| ai`), `key_evidence` |
| Dispute JSONL | `{id: "dispute:<qid>", ruling: key_correct \| key_wrong \| question_defective \| unresolvable, why, confidence, key?, fix?, explanation?, hints?, key_equations?}` |
| Exam set | Pariksha `ExamConfig` `{name, sections[{name, questions[]}]}` or `Question[]` |
| Question | `{question, options[{label, value}], answer_label / answer_labels / answer_value / answer_range, marks, negative, section, key_equations, hints, explanation_source, figures}` |
| Book Markdown | front matter (`skill`, `title`, `source`, `pages`), chapters as headings, `$...$`/`$$...$$` maths |

## 9. Storage

| Where | What | Lifetime |
|---|---|---|
| R2 `outstagram` (private) | `pyq-src/<exam>/<year>/…` original papers | permanent |
| R2 `outstagram` | `agentcyto-pdf/<file>` uploaded working PDFs | permanent (manual cleanup) |
| R2 `outstagram` | `agentcyto-pdf/figures/<sha16>.png` crops, content-addressed | permanent |
| BFF `/state/exams` | `exam_*` drafts (`<slug>.json`) | until published |
| BFF SQLite `agentcyto.db` | `pyq_queue` (payload, status, claimed_at, result, priority), leases, jobs | operational |
| R2 `pariksha` (public) | `pyq/<paper>/<qid>_f<n>.png` figures; recrops `..._f<n>_r<ts>.png` | permanent |
| KB `repo/<skill>/` | Markdown books after submission | permanent |

Queue statuses: `pending → claimed → agree | flagged → merged`, plus `void` (dropped from the work queue,
payload kept so it can be returned to pending).

## 10. Security and limits

- URL fetching goes through the same public-host check as web search (`websearch._public_host`), re-checked
  after redirects; only `http(s)`.
- 60 MB per PDF, 60 pages / 200k characters per extraction call, 300 dpi cap on crops.
- No PDF or crop is written to the box disk; everything is memory → R2.
- R2 credentials stay in the environment; keys are never logged, presigned URLs expire after an hour.
- KB writes keep the outsie Google admin gate; MCP calls sit behind the existing BFF auth boundary.
- Tool errors are returned as text (`isError: true`), never raised into the MCP transport.

## 11. Workflows

### 11.1 School exam paper → Pariksha exam set

```
pdf_inspect(r2_key)                       # 70 pages, text
pdf_extract_text(pages="1-10")             # blocks + bboxes
  … per page: model splits questions, latex_check each equation, pdf_crop_figure for each diagram
exam_validate(records as Question[])       # schema + KaTeX
exam_save_draft("jeem_2025_23jan_s2", …)   # admin reviews and publishes
```

### 11.2 PDF → Markdown book

```
pdf_inspect → toc
for each chapter: pdf_extract_text(pages) → Markdown with $…$ maths, figures via pdf_crop_figure
book_save (Phase 2) → repo/<skill>/<book>.md → KB ingest
```

### 11.3 Enrichment / key batch

```
pyq_claim_batch(10, exam="GATE_PH") → write → pyq_validate_batch → pyq_submit_batch
# then, on the server: POST /api/pyq-explain/merge (or the Pariksha admin Merge button)
```

## 12. Phases

- **Phase 1 (done):** `pyq_*` queue tools, `exam_*` validate/draft tools, `pdf_inspect`, `pdf_extract_text`,
  `pdf_crop_figure → R2`, wired into `/api/tools/mcp`; the server bridge and the Pariksha admin tab.
- **Phase 2 (next):** key tasks in the queue (section 6), `book_save` (Markdown into `repo/<skill>/`),
  `exam_submit` (straight to Pariksha), page-image cache in R2 so a re-run does not re-render.
- **Phase 3:** one `task_*` tool that exposes the current task from the queue (claim → output JSONL →
  validate → submit automatically), per-item lease renewal, MCP image content for figures, cost accounting
  per tool call.
- **Phase 4:** dashboards, regression tests (parser fixtures per exam), model routing (strong model for
  scanned pages, thrifty for text), Hinglish translation queue.

## 13. Open decisions

1. Do exam drafts live on the box (`/state/exams`) or go straight to Pariksha's admin API?
2. Figure URLs: presigned (private) or a public bucket domain like the PYQ pipeline's `outsiebucket`?
3. Should the parsing loop live in MCP only, or share code with the `pyq-extract` Cloud Run worker?
4. Keys for GATE 2007-2014: run the AI solver, find official key PDFs, or leave the papers unkeyed?
5. CBSE subjective questions: model answer as self-check, or objective sections only
   (`SCHOOL_PYQ_PLAN.md` decision 2)?

## 14. Acceptance tests

Passing today (2026-12-16):
- `pdf_inspect` on a text paper reports `kind=text`; on a scan, `kind=scan`.
- `pdf_extract_text` returns blocks with bboxes (spot-checked against the page).
- `pdf_crop_figure` uploaded a 105 KB PNG (1490×820 at 200 dpi) and the presigned URL resolves.
- `POST /api/tools/pyq/seed` from the server bridge added questions; `status` and `export` round-trip.
- `POST /api/pyq-explain/merge` on prod applied 59 results and acked them.
- `exam_validate` rejects a missing MCQ `answer_label` and unbalanced `$`.

Still to test:
- `pyq_validate_batch` rejects an option-label leak and a bad KaTeX equation end-to-end.
- A full paper round-trip: PDF → records → exam draft → published paper visible in the Pariksha admin.
- Key tasks once built (section 6).
