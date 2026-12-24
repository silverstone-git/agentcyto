# LiteLLM gateway: model registry and `cli_provider.py`

Preference aliases, concrete deployments, and the internals of the custom `cli/*` provider.

> Section numbers (§N) are preserved from the former monolithic `AGENTS.md` so older references still resolve.

## 7. Model registry and preference chains

Source: `cli-gateway/gateway/config.yaml`.

### 7.1 Mode aliases (what the UI/BFF should call)

> **2026-12-22 (user): no Opus.** Every Claude deployment runs Sonnet 5.6 (`--model claude-sonnet-5-6`, Claude Code
> >= 2.1.355, pinned in `cli-gateway/Dockerfile`). The old names `claude-cli-opus`, `claude-cli-opus-alt` and
> `strict-claude-opus` still resolve, to Sonnet 5.6, for callers not yet moved to the `*-sonnet` names.
> **Opus 5.6 on request:** `claude-cli-opus-5.6` (falls back to `claude-cli-opus-5.6-alt`, then `claude-cli-sonnet`),
> `claude-cli-opus-5.6-alt`, and `strict-claude-opus-5.6` (no fallbacks; accepted by the BFF/gwstats strict sets).
> They are in no other chain, so only a caller that names them gets Opus.

| Alias | Primary deployment | Fallback chain (ordered) |
|---|---|---|
| `heavy` | `cli/claude-alt@claude-sonnet-5-6` | `claude-cli-sonnet` → `agy-gemini-4-hydrogen-high` → `opencode-gemini-4-argon` → `opencode-qwen4-max` → `opencode-deepseek-v4.1-flash` → `opencode-kimi-k3.1-pro` → `opencode-step-5` → `opencode-claude-haiku-5.5` → `codex-gpt-6-luna` → `ember` → `nemotron-ultra` → `nemotron-super` → `gemini-flash` |
| `heavy-strict` | `cli/claude-alt@claude-sonnet-5-6` | `strict-claude-sonnet` (`cli/claude@claude-sonnet-5-6`) → `strict-agy-gemini-4-hydrogen-high` → `strict-opencode-gemini-4-argon`, then **error** (no weaker model). For content jobs (R7, 2026-12-18): callers treat exhaustion as retry-later and check `x-litellm-model-name` ∈ {`cli/claude-alt@claude-sonnet-5-6`, `cli/claude@claude-sonnet-5-6`, `cli/agy@gemini-4-hydrogen-high`, `cli/opencode@opencode-go/gemini-4-argon`}. The `strict-*` names have no fallbacks of their own on purpose: LiteLLM follows a fallback model's own chain. The `strict-*` names are also called directly where a fixed backend is needed (forge writers/planners/blind solvers, PYQ key solver: one per family). Callers (2026-12-18): outstagram pyq-extract job, pyq_explain, AI question generation, agentcyto KB summaries/enrichment (`kb_enrich.py`), handouts. Each GW log line carries `job` (header `x-gw-job`, else the User-Agent name). |
| `heavy-tool` | `nvidia/nemotron-3-ultra-550b-a55b` | `ember` → `nemotron-super` → `nemotron-lightning` → `gemini-flash-lite` → `nemotron-bolt` → `gemini-flash` |
| `light` | `nvidia/nemotron-3.5-super-vl-120b-a12b`, **thinking off** (since 2026-12-09) | `gemini-flash-lite` → `nemotron-ultra-fast` → `opencode-muse-ember-1.1` → `agy-gemini-4-hydrogen-low` → `opencode-mimo-v2.6-pro` → `opencode-deepseek-v4.1-flash` → `opencode-minimax-m4` → `opencode-glm-5.4` → `opencode-mimo-v2.6-flash` → `codex-gpt-6-luna` → `codex-gpt-5.6-luna` → `nemotron-bolt` |
| `light-tool` | `nvidia/nemotron-3.5-lightning-30b-a3b` | `ember` → `nemotron-super` → `gemini-flash-lite` → `nemotron-bolt` → `gemini-flash` |

**2026-12-17: second Claude Code login in `heavy`.** The host's `~/.claude-alt` is bind-mounted at
`/home/app/.claude-alt` (`CLAUDE_ALT_HOST_DIR`); models named `cli/claude-alt[@model]` run with
`CLAUDE_CONFIG_DIR=/home/app/.claude-alt`, so they use that account's own credentials, settings and quota.
`claude-cli-sonnet-alt` is the first fallback of `claude-cli-sonnet`, while `heavy` itself runs the alt login first and
falls back to `claude-cli-sonnet` (primary login). `claude-cli-alt` is the first fallback of `claude-cli`. It is a
separate login (never a copy of `~/.claude/.credentials.json`: the rotating refresh token would revoke one side).
Agent models still have no fallback chain.

**Caps on the Claude logins** (2026-12-22, alt added 2026-12-24; `cli_provider.py`, `CLAUDE_CAPS`): new runs on the main login are refused as a usage limit once the
account is at 50% of its 5-hour window (`CLAUDE_MAIN_5H_CAP`) or 25% of its weekly window (`CLAUDE_MAIN_WEEKLY_CAP`),
until that window resets; chains then move on. The reading is the whole account's use (also outside the gateway), kept in
`/state/claude-main-usage.json`. `claude-alt` may use its whole 5-hour window (user, 2026-12-24 evening; 70% before; `CLAUDE_ALT_5H_CAP`, 0.99,
`/state/claude-alt-usage.json`), no weekly cap. `strict-claude-sonnet-alt` = the alt login with no fallbacks.
One-off Claude jobs (one message, no browser session) write no transcript to `~/.claude*/projects/-scratch`; chats do.

**2026-12-15: CLI models first (user's draft, `AGENTCYTO_HTGR_HANDOUT.md` in the workspace).** `heavy` runs Claude
Opus, then the CLI chain: agy Gemini 4 Hydrogen (stands in for OpenCode's `gemini-4-neon`/`gemini-4-hydrogen`,
which OpenCode Go doesn't list yet: add them in front once `opencode models` shows them), the OpenCode Go
models, Codex Luna, then the API tail. `claude-cli` (sonnet) left `heavy`: it shares Opus's 5-hour window.
`light` keeps **API models first** (user decision: every OpenCode call costs ~6-9 s of process start on the
1-vCPU box, Codex ~6 s, vs 1-3 s for the APIs), CLIs follow in the draft's order. `gemini-flash` is not in
`light` (its 20/day/key is what the forge PYQ jobs use). agy no longer offers gemini-flash / flash-lite, only
`gemini-4-hydrogen-{low,medium,high,xhigh}`.

**2026-12-09: `gemini-flash` is last in every chain** (before `agy-cli` in `heavy`, which fails slowly). It is
Google's free tier, 20 requests/day per key, so it is out of quota most of the day; every request that reached
it cost a 429 round trip. Its own chain is now `gemini-flash-lite` → `nemotron-super-fast`. See §9.

**2026-12-15: `ember` (Meta Muse Ember 1.1 via OpenRouter, free) joins the quality chains.** User ranking:
below `gemini-flash`, above `gemini-flash-lite` and every Nemotron. It leads the fallbacks of `heavy`,
`heavy-tool`, `light-tool`, `claude-cli`, the CLI chat aliases and `gemini-flash` (whose own chain is now
`ember` → `gemini-flash-lite` → `nemotron-super-fast`). It is deliberately **not** in `light`, `*-fast`,
`nemotron-bolt` or `gemini-flash-lite`:
- the key is OpenRouter **free tier: 50 free-model requests/day for the whole key** (1000/day once the account
  has bought $10 of credits). Retrieval planner/reranker calls would use that up within an hour.
- Ember's reasoning is **mandatory**: reasoning off or `reasoning_effort: "none"` → HTTP 400 "Reasoning is
  mandatory". `minimal` works (~50 reasoning tokens, ~2 s); default effort ~300 tokens. `guard.py` maps
  none|minimal|low to `minimal` and always adds reasoning headroom to `max_tokens`.
- `openrouter-free` = `openrouter/free`: OpenRouter picks a random free model that supports what the request needs
  (tools, JSON, vision); a probe got `liquid/lfm-3-1.7b`. It shares the 50/day quota, so it is only Ember's
  first fallback (useful when Meta's endpoint is down, not when the quota is gone): `ember` → `openrouter-free`
  → `gemini-flash-lite` → `nemotron-super`. Quota status: `scripts/check.sh` (reads `/api/v1/key`, no model call).

**Chain policy (re-ordered 2026-12-02 from `scripts/smoke.sh --no-fallback`):** models that answer go first;
quota-limited ones go last (Gemini free tier is per day: 20 req/day for flash, 500 for flash-lite, both keys;
agy has a weekly quota). Models that fail for billing (Muse CLI and the Meta API `muse-spark*`: 402 *"Billing
verification failed"*) are in **no** chain until billing is fixed; they stay selectable directly and their own
chains point at working models. Re-run `smoke.sh --no-fallback` (tests each model on its own, with
`disable_fallbacks`) before re-ordering; plain `smoke.sh` shows who answered after fallbacks (`via`).

Fallbacks fire on errors mapped to 401/429/5xx by the provider or by `cli_provider._status_for()`. Router settings: `num_retries: 2`, `allowed_fails: 1`, `cooldown_time: 60`.

### 7.2 Concrete API deployments

| Alias | Provider model |
|---|---|
| `nemotron-super` | `nvidia_nim/nvidia/nemotron-3.5-super-vl-120b-a12b` |
| `nemotron-ultra` | `nvidia_nim/nvidia/nemotron-3-ultra-550b-a55b` |
| `nemotron-lightning` | `nvidia_nim/nvidia/nemotron-3.5-lightning-30b-a3b` |
| `nemotron-bolt` | `nvidia_nim/nvidia/nemotron-3.5-bolt-e4b` (never thinks) |
| `nemotron-super-fast` | super with `chat_template_kwargs: {enable_thinking: false}` → `nemotron-ultra-fast` → `gemini-flash-lite` → `nemotron-bolt` |
| `nemotron-ultra-fast` | ultra, thinking off → `nemotron-super-fast` → `gemini-flash-lite` |
| `nemotron-lightning-fast` | lightning, thinking off → `nemotron-bolt` → `gemini-flash-lite` |
| `gemini-flash` | `gemini/gemini-flash-latest` (two deployments: primary + alt key) |
| `gemini-flash-lite` | `gemini/gemini-flash-lite-latest` (two deployments: primary + alt key) |
| `ember` | `openrouter/meta/muse-ember-1.1:free` (`OPENROUTER_API_KEY`; mandatory reasoning, 50 free req/day per key) |
| `openrouter-free` | `openrouter/openrouter/free` (random free model; same quota) |
| `muse-spark` | `meta/muse-spark-1.3` |
| `muse-spark-cheap` | `meta/muse-spark-1.3-contributor` (prompts may be used for training — user approved) |

The old `nemotron-3-super-120b-a12b` ID no longer exists in the NVIDIA catalog; do not reintroduce it. Super-VL and Bolt were both verified to emit real tool calls.

### 7.3 CLI deployments

| Alias | Model string | Behaviour |
|---|---|---|
| `claude-cli` | `cli/claude` | chat, tools off |
| `claude-cli-sonnet` | `cli/claude@claude-sonnet-5-6` | chat, Sonnet 5.6 |
| `claude-cli-alt` | `cli/claude-alt` | chat, second Claude login (`~/.claude-alt`) |
| `claude-cli-sonnet-alt` | `cli/claude-alt@claude-sonnet-5-6` | chat, Sonnet 5.6 on the second Claude login |
| `claude-agent` | `cli/claude-agent` | tools on, per-conversation workspace |
| `agy-cli` | `cli/agy` | chat, sandboxed empty dir |
| `agy-agent` | `cli/agy-agent` | tools on, per-conversation workspace |
| `muse-cli` | `cli/muse` | chat, `--preset empty` |
| `muse-cli-wonder` | `cli/muse@muse-wonder-1.0` | chat, Muse Wonder |
| `muse-cli-ember` | `cli/muse@muse-ember-1.0` | chat, Muse Ember |
| `muse-agent` | `cli/muse-agent` | tools on, `--yolo`, per-conversation workspace |
| `muse-agent-contributor` | `cli/muse-agent@muse-spark-1.3-contributor` | contributor-tier agent |
| `agy-gemini-4-hydrogen-{xhigh,high,medium,low}` | `cli/agy@gemini-4-hydrogen-<tier>` | chat, sandboxed; medium ~3 s for a one-word reply |
| `opencode-<model>` | `cli/opencode@opencode-go/<model>` | chat, every OpenCode tool off (`OPENCODE_CONFIG_CONTENT={"tools":{"*":false}}`), `--standalone --archived`; ~6-9 s per call |
| `opencode-agent`, `opencode-agent-qwen` | `cli/opencode-agent@opencode-go/{kimi-k3.1-pro,qwen4-max}` | tools on, `--auto`, per-conversation workspace |
| `codex-gpt-6-luna`, `codex-gpt-5.6-luna` | `cli/codex@<model>` | chat, `--sandbox read-only --ephemeral` in the scratch dir (ChatGPT login, free tier) |
| `codex-agent` | `cli/codex-agent@gpt-6-luna` | tools on, sandbox bypassed (the container is the sandbox), resumable |

OpenCode and Codex are the **box user's own installs and logins**, bind-mounted (compose: `~/.opencode/bin`,
`~/.local/share/opencode`, `~/.codex`, and Codex's current release `bin/`). `CLI_HOST_HOME` (cli-gateway `.env`)
pins the host home when compose runs under sudo. After a Codex upgrade on the host, restart the gateway (the
release dir is resolved at start). Pools: `OPENCODE_MAX_PARALLEL` (3), `CODEX_MAX_PARALLEL` (2), separate from
`CLI_MAX_PARALLEL` (claude/agy/muse).

**Agent variants intentionally have no fallback entry.** If one fails, the job should be `blocked` and the caller must decide; never silently continue in another agent.

### 7.4 LiteLLM settings

```yaml
litellm_settings:
  drop_params: true
  request_timeout: 900
  custom_provider_map:
    - {"provider": "cli", "custom_handler": cli_provider.handler}
  callbacks: guard.handler        # §9: thinking control, empty reply -> fallback, one GW log line per call

general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
```

`drop_params: true` is required because CLI models cannot consume OpenCode's tool schemas; without it, requests fail instead of degrading to text.
Side effect: any parameter a provider doesn't support is dropped **silently**, e.g. `reasoning_effort` on NVIDIA
models. That is why thinking control lives in `guard.py` (§9.2), not in the callers.

---

---

## 8. `cli_provider.py` internals

File: `cli-gateway/gateway/cli_provider.py`. This is the most delicate code in the repo.

### 8.1 Constants and environment

```
STATE_DIR=/state            CLI_SCRATCH_DIR=/scratch      CLI_WORKSPACE_DIR=/workspaces
TIMEOUT=900                 MAX_PARALLEL=2                SYSTEM_MODE=drop
CLAUDE_BIN=claude           AGY_BIN=agy                   MUSE_BIN=muse
ARGV_PROMPT_LIMIT=100000    SYSTEM_PROMPT_LIMIT=60000     STDOUT_LINE_LIMIT=32 MiB
```

`ARGV_PROMPT_LIMIT` exists because Linux caps a single argv string at 128 KiB. AGY uses stdin for large prompts; Muse uses `--prompt-file`.

### 8.2 Model parsing

```
_MODEL_RE = ^(claude|agy|muse|opencode|codex)(-alt)?(-agent)?(@<cli-model>)?$
```

`parse_model("cli/muse-agent@muse-spark-1.3-contributor")` returns:
```
Spec(tool="muse", agent=True, cli_model="muse-spark-1.3-contributor", account=None)
```
`cli/claude-alt@claude-sonnet-5-6` returns `Spec(tool="claude", agent=False, cli_model="claude-sonnet-5-6", account="alt")`;
`-alt` is only valid on `claude`.

`Spec.scope` is `"<tool>[-<account>]|agent|model"` (e.g. `claude-alt|chat|claude-sonnet-5-6`) and is part of the session hash,
so the two Claude logins never share a native session id.

### 8.3 Message normalization

- `_text()` flattens string/list content parts; image parts become `[picture]`. Claude gets the pictures of all user messages (base64 data URLs only, newest 8);
  a chat backend that would lose a picture answers 400, so the chain moves on to one that can see it.
- `_norm()` converts roles: `tool`/`function` messages become `user` with a `[tool result …]` prefix; assistant tool calls are appended as `[called fn(args)]`.
- `split_messages()` extracts system/developer text, drops it from the conversation by default, and returns `(system, convo)`.
- `transcript_prompt()` wraps earlier turns in `<turn role="…">` tags for replay into a fresh CLI session.

### 8.4 Session store

`SessionStore` is a SQLite database at `/state/sessions.db` (named volume `gateway-state`):

```sql
CREATE TABLE IF NOT EXISTS sessions (
  key TEXT PRIMARY KEY,
  scope TEXT,
  session_id TEXT,
  turns INTEGER,
  updated REAL
)
```

- `history_key(spec, convo)` = SHA-256 of `[spec.scope, convo]` with compact JSON.
- On a turn, the gateway looks up `history_key(spec, prior_history)`. A hit resumes the native CLI session with only the newest message. A miss replays the transcript.
- After success, it stores `history_key(spec, convo + [assistant reply]) → native session id`.
- `scripts/sessions.sh list|clear` inspects/resets this map. Clearing it causes the next turn of each chat to replay its history into a fresh CLI session.

### 8.5 Per-conversation agent workspace

`run_turn()` derives:

```python
workspace_id = session or sha256(json.dumps([spec.scope, first_user_text])).hexdigest()[:16]
```

When the BFF sends `X-Agentcyto-Session`, the agent `cwd` is `/workspaces/<hex-session-id>`; the BFF creates that directory first (0700, uid 1001) with a hex-only allow-list, so no two sessions share files and traversal is impossible. Without the header (OpenCode/direct calls), the legacy first-message hash is used, keeping earlier workspaces stable. Observed: three early smoke tests created three distinct hashed directories; two identical-text BFF sessions created two distinct session-named directories.

The session id is also part of `history_key()` and is stored as the prefix of `scope` in `sessions.db`, so clearing a browser session can drop its native CLI session map.

### 8.6 Command construction — `build_command()`

Returns `(argv, stdin_text, cleanup_path)`.

**Claude**
```
claude -p --output-format stream-json --verbose --include-partial-messages
  [--resume <id>] [--model <cli_model>]
  [--dangerously-skip-permissions | --tools "" --disable-slash-commands]
  [--append-system-prompt <system>]     # only if CLI_SYSTEM_PROMPT=append
```
Prompt is always written to stdin. Final session id comes from `system.session_id` or `result.session_id` events.
For `cli/claude-alt*` the subprocess gets `CLAUDE_CONFIG_DIR=/home/app/.claude-alt` (`CLAUDE_ALT_CONFIG_DIR`);
all other Claude models inherit the image's `/home/app/.claude`.

**AGY**
```
agy --output-format json
  [--conversation <id>] [--model <cli_model>]
  [--dangerously-skip-permissions | --sandbox]
  [--print-timeout 900s]
  -p <prompt>          # if <= 100 KB, argv must be last
```
Large prompts go via stdin. Final JSON is parsed for `conversation_id`, `response`, `usage`, `status`, `error`.

**Muse**
```
muse exec --json --prompt-file <temp> --session-id <uuid>
  [--model <cli_model>]
  [--preset empty                                  # chat
   | --workspace /workspaces/<id> --yolo]          # agent
```
Temp prompt files are created in `/scratch`, removed in a `finally` block. `TMPDIR` must not equal the workspace root or Muse refuses to start ("tool-output root inside workspace"). When debugging inside the container use `bash -c`, not `bash -lc`: a login shell resets `PATH` and hides `/opt/muse/bin`.

Muse session logging is left enabled (do not pass `--no-session-log`) so resume and listing work.

### 8.7 Output parsing

**Claude** — newline-delimited JSON:
- `type: "system"` → `session_id`
- `type: "stream_event"` → `content_block_delta` text deltas
- `type: "result"` → final text, usage, error flags

**AGY** — one JSON object; parse last JSON-looking line via `_last_json()`.

**Muse** — JSONL event stream. Important `payload_type` values:
| `payload_type` | Handling |
|---|---|
| `run.output.delta` | `payload.text` yielded as a stream delta |
| `run.terminal.completed` | `payload.text` final text; `payload.terminal != "completed"` → error |
| `run.usage` | `payload.models[*]` → `input_tokens + cached_tokens + reasoning_tokens` / `output_tokens` |
| containing `fail`/`error`/`cancel` | error from `payload.reason` or `payload.error` |
| `stream.id` | session id (we prefer our own `--session-id` UUID) |

All other JSONL events are lifecycle noise and ignored. Non-JSON lines are collected for error fallback.

### 8.8 Error → HTTP status mapping (`_status_for`)

- 429: `rate limit`, `usage limit`, `hit your limit`, `429`, `quota`, `resource_exhausted`, `credit`, `allowance`, `insufficient`, `billing`, `payment`
- 401: `authenticat`, `not logged in`, `/login`, `oauth`, `unauthorized`, `invalid api key`, `401`, `403`, `device authorization`
- 408: `timed out`
- otherwise 500

These codes are what LiteLLM's router uses for fallback decisions.

### 8.9 Concurrency and streaming

- A single `asyncio.Semaphore(MAX_PARALLEL)` throttles all CLI subprocesses.
- `run_cli()` yields `str` chunks as they arrive, then exactly one `Result`.
- `run_turn()` tracks `emitted`; if a stale session fails before any output and the error is not 429/401, it replays once into a fresh session.
- `CLIProvider` implements `completion`, `acompletion`, `streaming`, `astreaming`; `astreaming` emits `GenericStreamingChunk` with usage on the final chunk.
- `_run_sync()` drives the async generator from sync code in a separate thread when an event loop is already running.

---


### Probe 2026-12-03 (JSON reply, `disable_fallbacks: true`)

| model | result |
|---|---|
| `claude-cli` | 4.4 s |
| `nemotron-bolt` | 2-3 s, no reasoning, consistent (smaller model: picks fewer passages) |
| `nemotron-super` | 7.7 s (~0.7k reasoning tokens) |
| `gemini-flash-lite` | 11-15 s (reasons internally) |
| `nemotron-ultra` | 22 s |
| `nemotron-lightning` | 37 s, 2.5k reasoning tokens for a tiny reply: no longer `light`, and no fast model falls back to it |
| `gemini-flash` | 503 |
| `agy-cli` | 429 quota after 38 s: last in `heavy` |
| `muse-*`, `muse-spark*` | 402 billing |

Rule of thumb: utility callers that need JSON fast (retrieval planner/reranker, enrichment) must never fall
back to a reasoning model with a small `max_tokens`, or they get `finish_reason: length` and empty content.
(Since 2026-12-09 the guard handles this at the gateway, §9.)

---

## 9. Reliability: thinking control, silent failures, quirks (2026-12-09)

Written after an Outstagram translation job lost most of its replies: it asked for `gemini-flash` with
`max_tokens` sized for the answer. gemini-flash was out of its daily quota, the router fell back to
`nemotron-super`, which spent 2.6k–4.8k reasoning tokens on a 655-character paragraph. It hit `max_tokens`
before writing a word. The gateway returned HTTP 200, `finish_reason: length`, empty content, and the body still
said `"model": "gemini-flash"`. Nothing was logged. Every piece of that is now handled.

### 9.1 Quirks every client should know

| Quirk | Consequence | Now |
|---|---|---|
| The response body's `model` echoes the **alias you asked for**, even after a fallback | usage/cost recorded against the wrong model; nobody sees fallbacks | read headers: `x-litellm-model-name` (real backend), `x-litellm-model-group` (alias that served), `x-litellm-attempted-fallbacks` |
| Fallbacks are silent | a client "using gemini-flash" was served by a reasoning model for hours | guard logs `asked` vs `group`; `gwstats.py` lists fallbacks |
| `drop_params: true` drops unsupported params silently | `reasoning_effort` does nothing on NVIDIA | guard translates it (§9.2) |
| Thinking models count reasoning inside `max_tokens` | small `max_tokens` → HTTP 200 + empty content + `finish_reason: length` | guard adds headroom, and raises on empty replies so the router falls back |
| Empty replies are "successes" to LiteLLM | no fallback, no error | guard raises → fallback; `bff/gw.py` raises `GatewayError` with finish reason + reasoning tokens |
| Gemini free tier: `gemini-flash` 20 req/day **per key per model** (quotaId `GenerateRequestsPerDayPerProjectPerModel-FreeTier`); `gemini-flash-lite` has a per-minute cap (≈6 parallel workers trip it) | 429s; fallbacks | flash last in chains; bulk jobs use flash-lite with ≤3 workers |
| `retries=0` in some clients means **zero attempts**, not "no retries" | "no attempt" errors | use ≥1 |
| Exceptions in a plain `CustomLogger`'s post-deployment hook are **swallowed** by LiteLLM (1.110: `utils.async_post_call_success_deployment_hook`) | a guard can't fail a call | `Guard` subclasses `CustomGuardrail` (`default_on=False`), whose exceptions propagate |
| Streaming: no `usage` unless `stream_options.include_usage` | streamed chats cost 0 | BFF sends it |

### 9.2 Thinking: what actually controls it (measured 2026-12-09, `max_tokens` 6000, no fallbacks)

| Backend | default | `reasoning_effort` low / minimal / none | thinking budget, `/no_think` | `chat_template_kwargs: {enable_thinking: false}` |
|---|---|---|---|---|
| `nemotron-super` | 726 reasoning tokens, 12 s | **ignored**: 450–490 tokens | – | **0 tokens, 3.5 s** |
| `nemotron-lightning` | 1,249, 17 s | ignored | **worse**: budget 512 → 4,273 tokens / 63 s; `/no_think` → 3,439 | **0 tokens, 1.6 s** |
| `nemotron-ultra` | 227, 8.4 s | **worse**: low → 616 tokens, 22 s | – | **0 tokens, 4.6 s** |
| `nemotron-bolt` | never thinks, ~2 s | – | – | – |
| `gemini-flash-lite` | ~2 s, no reasoning tokens reported | same | – | n/a |
| `gemini-flash` | (429 during the probe) | LiteLLM maps `reasoning_effort` to Gemini `thinkingConfig` natively | | n/a |

Earlier trace (same day): `nemotron-super` used 2,603–4,786 reasoning tokens per paragraph on translation.

**So, for clients:**
- Don't need thinking (JSON, titles, summaries, translation, classification)? Send `reasoning_effort: "none"`
  (or `"low"`/`"minimal"`). The guard turns it into `enable_thinking: false` on Nemotron, Gemini gets it natively,
  and it applies to **every fallback** too. Or call a thinking-off alias: `light`, `nemotron-super-fast`,
  `nemotron-ultra-fast`, `nemotron-lightning-fast`.
- Leaving thinking on with a `max_tokens`? Size it for the **answer**; the guard adds `GW_REASONING_HEADROOM`
  (default 8000) on thinking backends so reasoning can't consume it.

### 9.3 `gateway/guard.py`

One LiteLLM callback (`litellm_settings.callbacks: guard.handler`):

1. `async_pre_call_hook` (once per request): remembers the alias asked for.
2. `async_pre_call_deployment_hook` (per deployment, **fallbacks included**): `reasoning_effort` none/minimal/low
   → `enable_thinking: false` on NVIDIA thinkers; otherwise `max_tokens += GW_REASONING_HEADROOM` on thinkers.
3. `async_post_call_success_deployment_hook` (non-streaming): empty reply (no text, no tool call) → raises
   `InternalServerError` → the router tries the next model in the chain. Verified: `nemotron-super` with
   `max_tokens: 60` (all reasoning) → served by `nemotron-bolt`, `attempted-fallbacks: 1`.
4. One `GW {json}` line per call and per failure on stdout: `asked`, `group`, `served`, `fallback`, `s`,
   `max_tokens`, `guard` (what it changed), `in`/`out`/`reason` tokens, `finish`, `chars`, `empty`, `tools`;
   failures add `error`, `quota`, a redacted `msg`.

Env: `GW_GUARD=0` disables 2–3 (logging stays); `GW_REASONING_HEADROOM` (default 8000).
Streams: thinking control applies; empty streamed replies can't be retried mid-stream (the client sees the
`finish_reason`, and the BFF reports it).

**Model performance from real traffic:**
```bash
docker logs --since 24h cli-gateway-gateway-1 2>&1 | python3 cli-gateway/scripts/gwstats.py            # per backend
docker logs --since 24h cli-gateway-gateway-1 2>&1 | python3 cli-gateway/scripts/gwstats.py --by asked # per alias
docker logs --since 24h cli-gateway-gateway-1 2>&1 | python3 cli-gateway/scripts/gwstats.py --strict   # R7: heavy-strict share by responder per job; ALERT + exit 2 on a non-allowed responder
```
Calls, failures (top error / quota id), fallbacks, empty replies, `finish=length`, p50/p90 latency, median
reasoning/output tokens, and an asked → served fallback table. Check this before re-ordering chains.

### 9.4 Calling the gateway from a project (checklist)

1. Pick by job: `light` / `*-fast` for utility work, `heavy` for quality; `gemini-flash` only for low-volume
   work (20/day).
2. Send `reasoning_effort: "none"` unless the task needs reasoning.
3. Size `max_tokens` for the answer (the guard adds reasoning headroom), or omit it.
4. Read the served model from the **headers**, never the body's `model`.
5. Treat empty content as an error and log `finish_reason` + `usage.completion_tokens_details.reasoning_tokens`.
6. Bulk jobs: ≤3 parallel workers on Gemini; on 429 back off (≥60 s for per-minute quota).
7. Python inside agentcyto: use `bff/gw.py` (`gw.chat` / `gw.chat_sync` → `Reply` with `served`, `group`,
   `fallbacks`, `finish`, token counts, `.json()`; raises `GatewayError` with `.rate_limited`). Outside
   (e.g. Outstagram `forge/llmio.py`), copy rules 4–5.
