# BFF and React frontend

The BFF (`agentcyto/bff/`) owns sessions, durable jobs, SSE replay, budget and KB retrieval, and
serves the built UI. The UI source is `agentcyto/frontend/` (React 19 + Vite + TypeScript +
Tailwind CSS v4); the build output goes to `agentcyto/ui/` (committed) and is baked into the BFF image.

## BFF

| File | Role |
|---|---|
| `bff/app.py` | FastAPI routes, job worker (`run_job`), SSE, KB API, SPA fallback |
| `bff/retrieval.py` | per-turn retrieval: outline-aware LLM planning, FTS search, passage expansion, rerank (see `knowledge-base.md` §9.8) |
| `bff/websearch.py` | Brave Search + SSRF-safe page fetch, Wikipedia/HTML text extraction, passage picking |
| `bff/db.py` | SQLite schema + helpers (sessions, messages, jobs, job_events, usage, `kb_*`) |
| `bff/kb.py` | KB ingestion (see `knowledge-base.md`) |
| `bff/admin_gate.py` | KB admin gate: proxies outsie's Google sign-in, `require_kb_admin` dependency checks `X-Admin-Token` with outsie `GET /admin/whoami` |
| `bff/byok.py` | Bring-your-own-key upstreams (OpenAI-compatible, Anthropic, Gemini): streaming, model listing, SSRF guard |
| `bff/modes.yaml` | mode → alias map, budget, price estimates |

### Chat API
`POST /api/chat` body: `message`, `mode`, `role` (`chat`|`agent`), optional `session_id`, `name`,
`model`, `idempotency_key`, `kb_docs: [doc ids]`, `reply_to: {role, content}`,
`llm_search` (bool, default true) and `web_search` (bool, default false). `GET /api/modes` adds
`web_search_available` (true when `BRAVE_API_KEY` is set) and the `retrieval` config.

- A session is created on the first message (named from it, 48 chars). The UI no longer creates
  empty sessions; "New chat" only resets local state.
- `reply_to` is folded into the stored user message as
  `[In reply to my|the assistant's earlier message: "<quote ≤600 chars>"]\n\n<text>`. The UI parses
  that wrapper to show a quote chip, so history reloads look identical.
- `jobs.kb_docs` (JSON text column) is added by a lightweight `ALTER TABLE` migration in `DB.__init__`.

`/api/chat` also accepts `system_prompt` (appended to the base prompt), `temperature`, `max_tokens`
and `byok: {api_type: openai|anthropic|gemini, base_url, api_key, model, label}`. With `byok` the BFF calls
the user's provider directly (chat only, no agent role, zero budget cost). The API key is kept **in memory
only** (`_byok_keys[job_id]`), never written to SQLite/events/logs; a restart mid-job fails it with a
"resend" message. `base_url` must resolve to public addresses (loopback/private/link-local blocked).
Non-secret options are stored in `jobs.options` (JSON).

### Search, context and BYOK API
- `GET /api/search?q=` — case-insensitive substring search over chat titles and message text.
- `POST /api/sessions/{id}/compress` `{action: summarize|clear, model?, byok?}` — marks live messages
  `archived=1` (still shown, dimmed, but excluded from `get_history`) and appends a `system` message holding
  the summary (empty for `clear`); also resets native CLI sessions. 409 while a job is running.
- `POST /api/byok/models` `{byok}` — lists the provider's models (doubles as a key test).
- `GET /api/kb/skills` — KB skills (top-level folders of `repo/`) with document counts; accepts the
  service bearer too (see knowledge-base.md §9.0).
- `POST /api/retrieve` `{query, docs?, skills?, llm?=true, web?=false, history?}` — stateless run of the chat
  retrieval pipeline (`retrieval.py`) without a session; returns `{context, passages, method, queries, docs, trace}`.
  `docs` defaults to every KB document. Server-to-server callers (outstagram) authenticate with
  `Authorization: Bearer <RETRIEVE_API_KEY>` (defaults to `LITELLM_MASTER_KEY`); that bearer is accepted on
  this path and `/api/kb/skills` only. nginx must let it through without basic auth, placed before `location /agentcyto/`:
  ```nginx
  location = /agentcyto/api/retrieve {
      auth_basic off;
      proxy_pass http://127.0.0.1:8890/api/retrieve;
      # No basic auth here, so never forward a client-supplied X-Auth-User: the BFF treats that
      # header as "logged in", which would bypass the bearer check.
      proxy_set_header X-Auth-User "";
      proxy_read_timeout 180s;
      add_header Cache-Control "no-store" always;
  }
  ```

### Admin sign-in API
- `GET /api/admin/auth-config` → `{supabase_url}` (from outsie `/auth/providers`).
- `POST /api/admin/session` `{auth_code, code_verifier}` → outsie `POST /admin/session` → `{token, email, expires_at}`
  (2 h; 403 for a Google account not on outsie's admin list).
- `GET /api/admin/whoami` → `{admin}` for a valid `X-Admin-Token`.
- Every KB write and `POST /api/admin/reload` depend on `require_kb_admin` (401 `Admin sign-in required`, 503 if
  outsie is unreachable). List in `knowledge-base.md` §9.0.

### Exam handouts API (`bff/handouts.py`, admin only)
Admin page → **Exam handouts**: pick an exam (e.g. "GATE Physics"), a subject, an optional syllabus subtopic,
the KB skills to cite and the entry count. A background task then:
1. **Research** (if Brave is configured and "Research most-asked topics on the web" is on): 3 Brave queries
   (most-asked topics / weightage / syllabus), top 8 pages fetched, best paragraphs kept (stored in `research`).
2. **Plan** (`heavy`): most-asked topic list + N+10 candidate entries (general forms, ranked, search keywords).
3. **Retrieve**: KB retrieval per candidate with the `topic` profile, lexical + enrichment (no LLM).
4. **Select** (`heavy`): final N, non-redundant, ranked, with passage citations.
5. **Write** (`heavy`, 10 entries per call): LaTeX formula, explanation, special cases. The prompt requires all
   maths in text fields inside `$...$` (2026-12-09: models left bare `\beta`, `x^{2}` there, which printed raw).
6. **LaTeX check** (`latex_problems`, `fix_latex`): every field is linted (bare LaTeX outside `$...$`, odd `$`,
   unbalanced braces, `\left/\right`, `\begin/\end`). Only failing fields go back to `heavy` (8 per call, ≤2
   rounds), and each reply is re-linted on its own. Fields that still fail keep their text and are listed in the
   entry's `latex_issues`; the step is never fatal. The UI does the full KaTeX check: bad spots get a red outline
   and a "N maths problems" box on screen (both hidden in print).
Heavy calls: N/10 + 2 (5 for 30 entries), plus `handout:fix-latex` calls only when something fails;
usage rows `handout:plan|select|write|fix-latex`, session `admin:handouts`.
The writer model is `HANDOUT_MODEL` (default `heavy`). At most 2 run at once; a restart marks running ones failed
("Interrupted… press Resume").

Progress log + resume (2026-12-04): every step appends a line to `handouts.log` (JSON list `{t, msg, level}`: web
queries/pages, plan size, per-candidate KB hits and books, each heavy call's model/tokens/seconds/retries, failures),
shown live under **Log** in the panel and kept after reloads/restarts. After each stage the job saves `handouts.ckpt`
(`research`, `cands`, `passages`, `fin`, `written` entry numbers); **Resume** reruns only the unfinished steps and
write batches. The checkpoint is cleared when the handout is done; the API only reports `resumable`.

- `POST /api/handouts` `{exam, subject, focus?, skills?, count=30 (5-50), web=true}` → handout row (status `queued`)
- `GET /api/handouts` → `{handouts: [...], web_search}`; `GET /api/handouts/{id}` → row with `entries`, `research`
- `GET /api/handouts/{id}/markdown` → the Markdown file (attachment); `DELETE /api/handouts/{id}`
- `POST /api/handouts/{id}/resume` → continue a failed/interrupted handout from its checkpoint (409 if running/done)
- PDF: the UI navigates **in the same tab** to `/agentcyto/admin/handouts/{id}/print?auto=1` (bare page, no app
  chrome, A4 print CSS, KaTeX, ← Back button) and calls the browser's print dialog → "Save as PDF". It must not open
  a new tab: the admin token is in per-tab `sessionStorage`, so a `target=_blank rel=noreferrer` tab got
  "Admin sign-in required" (bug fixed 2026-12-04). No server-side PDF dependency.

### Books from PDF API (`bff/pdf_admin.py` + `app.py`, admin only)
Admin page → **Books from PDF**. OCR runs in the `pdfworker` container (Chandra on RunPod; plan in the workspace
`AGENTCYTO_PDF_INGESTION_PLAN.md`). Routes under `/api/pdf`: `account`, `key` (PUT/DELETE), `kill`, `pause`,
`resume`, `events` (SSE), `uploads` (POST + PUT 512 KB pieces), `jobs` (list/create), `jobs/{id}` (GET/DELETE),
`jobs/{id}/cancel|retry|confirm`, `jobs/{id}/zip` (15-min presigned R2 link).

Phase 3, adding a finished book (status `ready`) to the KB:
- `GET /api/pdf/jobs/{id}/preview?cleaner=generic|textbook` → `{stats, outline, sample, cleaners, cleaner,
  suggested_title, suggested_file, skill, document_id}`. Cleaners live in `pdfworker/ocr.py` (`CLEANERS`) and
  run on the worker's `result/<stem>.raw.md` (kept after R2 archiving, which only drops `out/`, `repair/`, the
  zip and the PDF; jobs older than G3 fall back to `result/<stem>.md`; 410 if neither exists).
- `POST /api/pdf/jobs/{id}/ingest` `{skill, file_name, title, cleaner, replace=false}` writes
  `<KB_SOURCE_DIR>/<skill>/<file_name>.md` with `<!-- kb-title: … -->` on line 1 (pins the document title) and
  ingests that one file. If the file already exists → 409 `{exists: true}` and the UI asks "Replace?"; with
  `replace=true` the file is overwritten and the document keeps its id (ids come from the path). The job is then
  marked `ingested` with `document_id`. Returns `{status, document_id, skill, file_name, title, nodes, replaced}`.

### Web shell API (`/tty`)
`bff/tty_gate.py` reuses the admin sign-in but delivers the result as a **cookie**, because the terminal is a
WebSocket and the browser WebSocket API cannot set custom headers.
- `GET /api/tty/verify` — nginx `auth_request` target: `204` + `X-Tty-User: <email>` when the `tty_session` cookie
  is valid, `403` otherwise (deliberately **403, not 401**, so nginx does not re-prompt the password).
- `POST /api/tty/session` `{auth_code, code_verifier}` → outsie `/admin/session` → sets `tty_session`
  (HttpOnly, Secure, SameSite=Strict, Path=/tty, ≤2 h). The token is never returned to JavaScript.
- `POST /api/tty/logout` — clears the cookie.
- `GET /api/tty/login` — the PKCE sign-in page, served publicly as `/tty-auth`.
These need `X-Auth-User` like every other `/api/` route. Gate order, `ttyd -O` being a no-op, and the
`X-Forwarded-User` fallback are in `operations.md` §10.11.

### Session API
`GET/POST /api/sessions`, `GET/PATCH/DELETE /api/sessions/{id}`, and
`POST /api/sessions/{id}/autoname` — sends the first ≤4 messages to the `light` alias
(non-streaming) and stores a 2–6 word title (HTTP 502 if the gateway fails).
`GET /api/sessions` includes a `messages` count; the UI hides sessions with 0 messages.

### SSE events (`GET /api/stream?job_id=&after=`)
`status`, `trace` (KB steps), `retrieval` (hits), `thinking` (model reasoning_content, when the
upstream exposes it — NIM models do, CLI models do not), `delta` (answer text, carries `attempt`),
`done` (final text, model, usage), `job_error`, `stream_error`. Events are journaled in
`job_events`, so a reconnect with `after=<last id>` replays them.

### Image attachments (2026-12-14)

- Composer: the image button, paste or drop adds up to 4 images (`frontend/src/lib/images.ts`). Each is fitted
  into ~220 KB as a data URL (JPEG ≤ 1568 px unless already small), because nginx keeps its default 1 MB body
  limit. Raise `client_max_body_size` for `/agentcyto/` first if you want full-size images.
- `POST /api/chat` takes `images: [data URLs]`. `bff/attachments.py` checks type by magic bytes and size (≤ 5 MB),
  stores them in `/state/uploads/<session>/<sha>.<ext>` and records `{"images": [{name, type}]}` in the user
  message's `meta`. `GET /api/sessions/{id}/images/{name}` serves them; deleting a session deletes them.
- Upstream: the newest 2 user turns with images are sent as OpenAI `image_url` parts (older ones become a
  "[n images attached earlier]" note). LiteLLM models take them as is; the gateway's Claude CLI provider sends the
  newest message's images through `claude -p --input-format stream-json` (agy/muse still see "[image omitted]").
  BYOK converts them for Anthropic (base64 blocks) and Gemini (`inline_data`).
- Tests: `python agentcyto/bff/tests/test_attachments.py`.

## Frontend

```
agentcyto/frontend
├── index.html, vite.config.ts   # base: '/agentcyto/', @tailwindcss/vite plugin, dev proxy /api → :8890
├── public/                      # favicon.svg, icons.svg (copied to ui/)
└── src
    ├── App.tsx                  # BrowserRouter; basename = PREFIX ('/agentcyto' on the public host, '' in dev)
    ├── lib/prefix.ts            # PREFIX detection (used by every fetch/SSE URL)
    ├── lib/api.ts               # typed API client (adds X-Admin-Token when signed in, incl. chunked uploads)
    ├── lib/adminAuth.ts         # admin Google PKCE sign-in via outsie; token in sessionStorage
    ├── components/layout/       # Shell.tsx (nav drawer), nav.tsx (NavContext + MenuButton)
    ├── components/chat/         # MessageBubble, Markdown (+KaTeX), Trace, CitationModal
    ├── components/admin/        # HandoutsPanel (admin), HandoutDocument + handout.css (shared screen/print rendering)
    ├── pages/                   # ChatPage, StatusPage, AdminPage, HandoutPrintPage (/admin/handouts/:id/print)
    └── index.css                # Tailwind v4 @theme tokens (--color-*), markdown + citation-chip styles
```

### Behaviour worth knowing
- **Prefix:** nginx strips `/agentcyto/`; Vite `base` is `/agentcyto/` so asset URLs resolve; at runtime
  `PREFIX` is derived from `location.pathname` so the same build also works at `/` locally.
- **Tailwind v4:** theme variables must be `--color-*` for utilities like `bg-surface-base`;
  `tailwind.config.js` is legacy and ignored by v4.
- **Streaming:** a single live "turn" (`text`, `thinking`, `trace`, `retrieval`) is kept in a ref +
  state; on `done` it is committed to `messages` with `meta` so panels persist while the page is open.
  Retrieval/trace/thinking are also saved in `messages.meta`, so panels and chips survive reloads.
- **Retrieval UI:** `llmSearch` / `webSearch` live in `ChatSettings` (localStorage). The globe
  button next to `+` toggles web search; while on, a pulsing green "Web search on" chip sits in the
  composer chip row. Web citations are green chips; `CitationModal` shows the excerpt plus an
  "Open source page" link; `MessageBubble` lists cited web pages as clickable links.
  `linkCitations` also accepts `[3, eq. (13.1.4)]` and never touches `$…$` / `$$…$$` spans.
- **Markdown/LaTeX** (`Markdown.tsx`): react-markdown + remark-gfm + remark-math + rehype-katex.
  Normalisation: `\(..\)`/`\[..\]` → `$`/`$$`; dangling odd `$$` dropped; every `$$…$$` becomes its
  own display block; bare `\begin{…}…\end{…}` blocks are wrapped. `[n]` → clickable `.cite-chip`.
- **Composer:** `+` opens the KB checklist; KB chips (one row + "+N more"); reply bar; Enter sends.
- **Reply:** swipe a bubble right (touch) or use the hover button (desktop).
- **Session menu:** per-chat `…` → Rename (inline), Auto-name with AI, Delete (confirm). Rendered in a
  portal on `<body>` (position fixed, flips upward near the bottom) so the scrolling list never clips it.
- **History panel** (left of chat): Search chats (modal, `/api/search`), chat list, "Bring your own key"
  (`ProvidersModal`). There is no KB panel here; KB attach lives in the composer `+` menu. It slides
  (transform transition) on mobile; the top-bar button is a chat-bubble icon.
- **Composer:** next to Send, a context button (compress/clear) and a model/settings button (`ModelMenu`:
  provider, mode, role, model, system instructions, temperature, max tokens). Settings persist in
  localStorage `agentcyto.settings`; BYOK providers (including keys) in `agentcyto.providers`
  (`lib/providers.ts` holds the presets: OpenAI, Anthropic, Gemini, OpenRouter, Groq, Together, Mistral,
  DeepSeek, xAI, Fireworks, Perplexity, Cerebras, NVIDIA NIM, Moonshot, Cohere, custom).
- **Admin sign-in:** `AdminPage` shows "Continue with Google" until `lib/adminAuth.ts` holds a session; Google
  redirects back to `/agentcyto/admin?code=…`, which is exchanged at `/api/admin/session`. A 401 whose detail
  mentions admin sign-in clears the session (event `agentcyto-admin-signed-out`) and returns to the sign-in card.
  The Supabase project must list `https://t.aryan.cfd/agentcyto/**` as an Auth redirect URL.
- **Layout:** the document never scrolls (`html/body/#root` are `height:100%; overflow:hidden`);
  only message list and panels scroll. Mobile: nav is an off-canvas drawer opened by the menu button
  in the top bar; sessions/KB panel is a drawer that closes when a chat is picked.

## Build and deploy

```sh
cd agentcyto/frontend && npm ci && npm run build          # writes ../ui (emptyOutDir)
cd ../.. && docker compose --project-directory cli-gateway build bff
docker compose --project-directory cli-gateway up -d bff
```

The BFF image copies `ui/` at build time, so **a frontend change is not live until the `bff` image is
rebuilt**. The Dockerfile also copies BFF modules by name: a new `.py` file must be added to its `COPY`
line (missing `admin_gate.py` crash-looped the container on 2026-11-23). Debug visually with Playwright (`node_modules/playwright` in `agentcyto/frontend`),
logging in to the public URL with basic auth (`agentcyto` / `AUTHKEY`; never print the key).
