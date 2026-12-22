# Compute tools (`agentcyto/tools`)

Deterministic science/maths tools for models and services: SymPy, SciPy, Pint, ngspice, RDKit, Biopython,
Matplotlib, schemdraw, KaTeX (the real parser, via V8) and Typst, plus a sandboxed Python. Added 2026-12-15
(design: `AGENTCYTO_HTGR_HANDOUT.md` §5 in the workspace).

## Endpoints

| Who | URL | Auth |
|---|---|---|
| Box (BFF) | `http://127.0.0.1:8890/api/tools[...]` | `X-Auth-User: <any>` |
| Public (nginx, if enabled) | `https://t.aryan.cfd/agentcyto/api/tools[...]` | `Authorization: Bearer <LITELLM_MASTER_KEY>` |

- `GET /api/tools`: manifest: name, description, `input_schema`, tier, timeout, example, `measured` cost.
- `POST /api/tools/<name>` with the arguments as the JSON body →
  `{ok, tool, result | error, artifacts: [{name, mime, text | base64}], telemetry: {wall_ms, cpu_ms, peak_rss_mb, exit_code, timed_out}}`.
- `POST /api/tools/mcp`: MCP over streamable HTTP (JSON responses, stateless): `initialize`, `tools/list`,
  `tools/call`, `ping`. Tool descriptions end with their cost, e.g. `[cost T1: ~350 ms, ~85 MB (measured); timeout 10 s]`.
- `GET /api/tools/health`.

## Tools

| Tool | What | Tier |
|---|---|---|
| `math_sympy` | simplify, expand, factor, diff, integrate, limit, series, solve, dsolve (+ checkodesol), equiv (symbolic + random points), evalf, latex; SymPy or LaTeX input | T1 |
| `verify_integral` | antiderivative check (d/dx F = f) and definite value: SymPy exact vs mpmath quadrature vs a claimed value | T1 |
| `ode_ivp` | SciPy `solve_ivp` (RK45/DOP853/Radau/BDF/LSODA), values at times, optional SVG plot | T1 |
| `numerics` | quad, root, nsolve, minimize, linsolve, eig, det, inv | T1 |
| `units` | Pint: convert, dims, dimensional check of a formula against an expected unit | T1 |
| `spice` | ngspice batch: `.op/.dc/.tran/.ac`, vectors, optional plot. `.control`, `.include`, `shell` refused | T1 |
| `chem_molecule` | RDKit: formula, masses, InChI, CIP R/S, E/Z, descriptors, stereoisomers, 2D SVG | T1 |
| `chem_balance` | exact balancing incl. ionic/redox (charges `Fe^3+`, `MnO4-`, `e-`), hydrates | T1 |
| `bio_seq` | Biopython: translate, transcribe, reverse complement, GC, MW, ORFs, pairwise align, restriction digest | T1 |
| `plot` | functions + data series → SVG, Outstagram light/dark palette, poles broken | T1 |
| `circuit_svg` | schemdraw schematic / logic diagram from an element list → SVG | T1 |
| `latex_check` | KaTeX 0.16.22 (same as outstagram-web) parse of `$…$`/`$$…$$`/`\(…\)`/`\[…\]`, unclosed delimiters, strict warnings | T1 |
| `typst_render` | Typst 0.13 → SVG pages or PDF (offline: no packages) | T1 |
| `python_exec` | Python 3.12 with the whole stack, stdout + files as artifacts, ≤ 58 s | T2 |

Measured costs: `agentcyto/tools/bench.json` (from `scripts/tools_bench.py` on the box); the manifest shows them.

## Content tools (BFF MCP, `/api/tools/mcp`)

Alongside the compute tools, the BFF serves its own tool suites in the same stateless MCP endpoint
(design: `docs/mcp-content-os.md`):

| Suite | Tools | What |
|---|---|---|
| Knowledge Bank | `kb_*` (`kb_mcp.py`) | search/read the KB from the MCP client |
| TikZ figures | `tikz_render` (T2): TikZ, circuitikz, tikz-feynman (lualatex automatic layout), pgfplots 2D/3D → SVG/PNG/PDF; TeX Live in the tools image, LuaTeX font cache copied per call (2026-12-17) | ~1-3 s |
| PYQ explanations | moved 2026-12-17 to the **Pariksha OS MCP** on outsie (`/mcp/pariksha`: `pyq_queue_status`, `pyq_claim_batch`, `pyq_validate_batch`, `pyq_submit_batch`); the queue stays here (`pyq_mcp.py`), reached over `/api/tools/pyq/{status,claim,validate,submit,seed,export,ack,void}` | claim → write JSONL → validate → submit loop |
| Exam sets | moved 2026-12-17 to the Pariksha OS MCP on outsie (`exam_validate`, `exam_save_draft`, `exam_list_drafts`, `exam_get_draft`, `exam_delete_draft`; drafts in the private bucket) | Pariksha ExamConfig validation and drafts |
| PDF parsing | `pdf_inspect`, `pdf_extract_text`, `pdf_crop_figure` (`pdf_mcp.py`) | scout, read the text layer with bboxes, crop figures to R2 |
| Economics | `economics(action, args)` (`econ_mcp.py`, 2026-12-18): one gateway tool over the IndiaMacro API (`~/cyto/indiamacro`, `indiamacro-web` on host :8765, reached via nginx `/indiamacro/api` with `INDIAMACRO_API_URL`/`INDIAMACRO_USERNAME`/`INDIAMACRO_KEY` in `secrets/bff.env`). Actions: `help`, `catalog`, `story`, `series_list`, `get_series`, `correlate`, `compare_countries`, `window`, `live_snapshot`, `live`, `events`. Read-only (no `ask`, no event writes, no refresh); chart traces trimmed to the last 24 points (`points`) | IndiaMacro computes, the calling AI reasons; 0.2-60 s |

The `pdf_*` tools take a public `url` or an `r2_key` in the private PDF bucket (`R2_S3_ENDPOINT`,
`R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `PDF_R2_BUCKET` default `outstagram`, `PDF_R2_PREFIX` default
`agentcyto-pdf/`). PDFs are parsed in memory (PyMuPDF, no disk writes); `pdf_crop_figure` renders the region,
uploads the PNG to R2 and returns its key plus a one-hour presigned URL.

## Sandbox

- Container `cli-gateway-tools-1` (`agentcyto-tools:local`): network `toolsnet` is `internal` (**no internet**);
  only the BFF is on it. Read-only root, `/tmp` tmpfs 512 MB, `mem_limit` 1.5 GB, `pids_limit` 128, `cpus` 0.9,
  `cap_drop: ALL`, `no-new-privileges`.
- Each call: new process (`worker.py`) in its own temp dir, new session (killed as a group), rlimits: address
  space 1.2 GB (T1) / 1.6 GB (T2) except `latex_check` (V8 reserves a big virtual cage; container cap applies),
  CPU seconds = timeout + 2, file size 64 MB, 256 open files, no core dumps. At most `TOOLS_MAX_PARALLEL` (2)
  calls run at once; the rest queue.
- One `TOOL {...}` log line per call (`docker logs cli-gateway-tools-1`).

## Deploy

```bash
cd ~/cyto/agentcyto && git pull --ff-only
docker compose --project-directory cli-gateway build tools     # ~700 MB image; check df -h / first
docker compose --project-directory cli-gateway up -d tools bff
python3 scripts/tools_bench.py --limits > /tmp/bench.json      # report on stderr; copy JSON to agentcyto/tools/bench.json
```

## Using it

- **OpenCode** (Sylvia, phone, box) as a remote MCP server, in `opencode.json`:
  ```json
  "mcp": { "agentcyto-tools": { "type": "remote", "url": "https://t.aryan.cfd/agentcyto/api/tools/mcp",
           "headers": { "Authorization": "Bearer {file:~/opencode.key}" } } }
  ```
  Verified 2026-12-15: `opencode mcp list` shows it connected; OpenCode v2 reaches MCP tools through its
  `execute` tool (they show as `agentcyto-tools.<name>`), so a model may not list them by name but can call them.
- **Outstagram** (`outstagram-server/lib/compute_tools.py`): `POST https://t.aryan.cfd/agentcyto/api/tools/<name>`
  with the gateway key. Used by `scripts/pyq_explain.py` (Claude CLI via `--mcp-config`; gateway models via a text
  tool-call loop: the model replies `{"tool": ..., "arguments": {...}}`) and by the in-app tutor
  (`exam_ai.stream_reply`: T1 tools only, <= 3 calls per reply, `AI_TUTOR_TOOLS=0` turns it off).
- **Delegating a hard subtask** from OpenCode: pick `gateway/claude-cli-sonnet` or `gateway/codex-gpt-6-luna`
  (`docs/gateway.md` §7.3).

## Not yet (T3)

Manim renders and Playwright need ~1.5-3 GB images and a job queue; the box has ~3 GB free. A
`manimcommunity/manim:v0.19.0` image is already on the box (Project Chickenwing's): a T3 queue could reuse it
instead of building our own.
