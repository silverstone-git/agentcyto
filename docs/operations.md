# Operations: runbooks, verification, change procedures, troubleshooting

Everything needed to build, run, verify and safely change the stack.

> Section numbers (§N) are preserved from the former monolithic `AGENTS.md` so older references still resolve.

## 10. Operations runbook

All commands run from `/home/ubuntu/cyto/agentcyto` unless noted.

### 10.1 Build / start / restart

```sh
docker compose --project-directory cli-gateway build gateway
docker compose --project-directory cli-gateway up -d gateway
docker compose --project-directory cli-gateway restart gateway
docker compose --project-directory cli-gateway up -d --force-recreate gateway   # after volume/mount changes
```

### 10.2 Health and logs

```sh
curl -sS http://127.0.0.1:4000/health/liveliness
docker compose --project-directory cli-gateway ps
docker compose --project-directory cli-gateway logs --tail 100 gateway
```

Expected: `health=200`, container status `healthy`, startup log lists all model aliases.

### 10.3 Checks and smoke tests

```sh
bash cli-gateway/scripts/check.sh
bash cli-gateway/scripts/smoke.sh                 # all non-agent models
bash cli-gateway/scripts/smoke.sh heavy light muse-cli muse-agent claude-agent agy-agent
```

`check.sh` prints key **lengths only**, provider HTTP status, and whether expected model IDs exist.

`smoke.py` prints:
```
<alias>  OK  <seconds>s  via <resolved-model>  'pong'
```
The `via` field is the actual responder after fallbacks. A healthy `heavy` smoke shows `via heavy`, meaning the primary answered.

### 10.4 Session map

```sh
bash cli-gateway/scripts/sessions.sh list
bash cli-gateway/scripts/sessions.sh clear
```

### 10.5 OpenCode config

```sh
bash cli-gateway/scripts/opencode.sh
```
Writes `cli-gateway/secrets/opencode.key` (master key) and `cli-gateway/opencode/opencode.json` from the native V2 template (`providers` / `package` / `settings` / `capabilities`, with `agents.title.model` replacing V1 `small_model`). Copy the JSON into a project or merge its `providers` block into `~/.config/opencode/opencode.json`.

The generated config exposes two provider groups:
- `gateway/<alias>` — all 22 aliases from `config.yaml`; requires this host, the running gateway, and the absolute `{file:...}` key path baked in by the script. On another machine both the key file and `127.0.0.1:4000` must be provided again.
- `opencode/big-pickle` — the current OpenCode free-tier model, inherited from the built-in provider via `canonical: "opencode"`. It is a **separate, OpenCode-native** model, not part of `light` or any gateway fallback chain. OpenCode's Inference API rejects free-tier models from non-OpenCode clients (HTTP 403), so LiteLLM cannot proxy it. It needs an OpenCode Console sign-in (`/connect`) or `OPENCODE_API_KEY` in that project; credentials do not carry over between projects.

Verified on OpenCode v2.3.2 with a copied config: `opencode models` listed all 22 `gateway/*` entries plus `opencode/big-pickle`, and both `opencode run --model gateway/light "Reply with exactly: pong"` and `opencode run --model opencode/big-pickle "Reply with exactly: pong"` answered `pong`.

### 10.6 Direct API call (without printing the key)

```sh
KEY=$(grep -E '^LITELLM_MASTER_KEY=' cli-gateway/secrets/gateway.env | tail -n1 | cut -d= -f2-)
curl -sS http://127.0.0.1:4000/v1/chat/completions \
  -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"heavy","messages":[{"role":"user","content":"Reply with exactly one word: pong"}]}'
```

Never echo `$KEY`.

### 10.7 Muse binary repair

If Muse reports `installed binary is missing`:

```sh
docker compose --project-directory cli-gateway exec -T gateway \
  bash -c 'export TMPDIR=/tmp; cd /scratch; MUSE_LAUNCHER_INSTALL=1 muse'
```

This writes `muse-bin-<version>` into the host bind mount. Verify ownership stays `app:app` (uid 1001).

### 10.8 BFF build / start / API

Frontend sources live in `agentcyto/frontend`; run `npm run build` there first (see `bff-and-frontend.md`), because the image bakes in `agentcyto/ui/`.

```sh
docker compose --project-directory cli-gateway build bff
docker compose --project-directory cli-gateway up -d bff
docker compose --project-directory cli-gateway logs --tail 100 bff
```

All `/api/*` calls require the `X-Auth-User` header nginx injects (set `REQUIRE_AUTH_HEADER=0` only for local debugging). `/api/health` is exempt for the container healthcheck.

```sh
# no secrets in any of these responses
curl -sS -H 'X-Auth-User: local' http://127.0.0.1:8890/api/health
curl -sS -H 'X-Auth-User: local' http://127.0.0.1:8890/api/modes
curl -sS -H 'X-Auth-User: local' -H 'Content-Type: application/json' \
  -d '{"name":"probe"}' http://127.0.0.1:8890/api/sessions
curl -sS -H 'X-Auth-User: local' -H 'Content-Type: application/json' \
  -d '{"mode":"light","role":"chat","message":"Reply with exactly: pong"}' \
  http://127.0.0.1:8890/api/chat
# then: GET /api/jobs/<job_id> and GET /api/stream?job_id=<job_id>&after=0
```

### 10.9 Public route

```sh
bash agentcyto/scripts/deploy.sh            # refresh htpasswd, nginx -t, reload
KEY=$(grep -E '^AUTHKEY=' .env | tail -n1 | cut -d= -f2-)
curl -sS -o /dev/null -w '%{http_code}\n' -u "agentcyto:$KEY" \
  https://t.aryan.cfd/agentcyto/api/health   # 200
curl -sS -o /dev/null -w '%{http_code}\n' \
  https://t.aryan.cfd/agentcyto/             # 401
```

Never echo `$KEY`.

### 10.10 Claude credentials (shared host login)

`claude-cli`, `claude-cli-sonnet` and `claude-agent` use the **host's own** `~/.claude` folder, bind-mounted at
`/home/app/.claude` (`CLAUDE_HOST_DIR` overrides the path; the container's `APP_UID` must be the host user's uid).
It is shared, not copied: a refresh by the host, the gateway or anything else on that login writes the one
`.credentials.json` everyone reads. `CLAUDE_CONFIG_DIR` is that folder, so the gateway's `.claude.json` is
`~/.claude/.claude.json`, separate from the host's `~/.claude.json`. Because the host's `settings.json` applies,
`ANTHROPIC_MODEL=sonnet` (compose env, `CLAUDE_DEFAULT_MODEL` overrides) keeps the plain `claude-cli` on sonnet.

Until 2026-11-29 the gateway used a staged copy (`secrets/cli-state/claude/`), refreshed from the host by
`sync-claude-creds.sh` on a 5-day systemd timer. That can't work: a copy holds the same rotating refresh
token, and whichever side refreshes first revokes the other's (claude answered 401 *"OAuth token revoked"*
/ *"OAuth session expired and could not be refreshed"*). The timer was removed; don't reinstall it, as a
copy can also revoke the host's login.

**Never start the gateway with `sudo docker compose …`:** with `HOME=/root` the default mount is `/root/.claude`,
which Docker creates empty, and every Claude model answers 401 *"Not logged in"* (happened 2026-12-01).
`cli-gateway/.env` now pins `CLAUDE_HOST_DIR=/home/ubuntu/.claude` (and `CLAUDE_ALT_HOST_DIR`). Check with
`docker inspect cli-gateway-gateway-1 --format '{{range .Mounts}}{{.Source}}{{"\n"}}{{end}}' | grep claude`.

If the host login itself expires, log in again on the host (`claude`, then `/login`). For a credential that
nothing else can revoke, put a long-lived token from `scripts/login.sh claude` in `CLAUDE_CODE_OAUTH_TOKEN`.

**Second Claude login (`~/.claude-alt`, added 2026-12-17).** `claude-cli-alt` and `claude-cli-sonnet-alt` are the
same Claude CLI with `CLAUDE_CONFIG_DIR=/home/app/.claude-alt` (`cli_provider.py`, `CLAUDE_ALT_CONFIG_DIR`). The
host's `~/.claude-alt` is bind-mounted there; `cli-gateway/.env` pins `CLAUDE_ALT_HOST_DIR=/home/ubuntu/.claude-alt`
for the same `sudo`/`HOME=/root` reason as `CLAUDE_HOST_DIR`. It is a separate account login, not a copy: log in on
the host with `CLAUDE_CONFIG_DIR=~/.claude-alt claude` then `/login` (or `bash cli-gateway/scripts/login.sh
claude-alt` inside the container). Check with `CLAUDE_CONFIG_DIR=~/.claude-alt claude auth status --text`. It is
the first fallback of `claude-cli-sonnet`; `heavy` runs the alt login first and falls back to the primary login
(`claude-cli-sonnet`), so when the alt account's quota is exhausted the same Sonnet 5.6 request retries on the primary
account before leaving Claude. Verify both mounts with
`docker inspect cli-gateway-gateway-1 --format '{{range .Mounts}}{{.Source}}{{"\n"}}{{end}}' | grep claude` and
smoke with `bash cli-gateway/scripts/smoke.sh --no-fallback claude-cli-sonnet claude-cli-sonnet-alt`.

### 10.11 Web shell (ttyd at `/tty`)

A browser terminal at `https://t.aryan.cfd/tty`, `bash -l` as `ubuntu`, behind **two** gates: a long bcrypt
password in `/etc/nginx/.htpasswd-tty` (nginx basic auth, user `tty`) and an outsie Google session held in an
HttpOnly cookie (`tty_session`, `Path=/tty`, `SameSite=Strict`, 2 h) validated by `bff/tty_gate.py`. nginx maps a
**403** (no Google session) to `302 /tty-auth` but leaves **401** as the password prompt, so the two gates cannot
shadow each other. ttyd itself is bound to `127.0.0.1:7681` with `-b /tty -W -m 1 -H X-Forwarded-User`; `-H` makes
it fail closed, so a request that did not come through nginx is refused (407).

Facts worth keeping:

- **`ttyd -O` / `--check-origin` is a no-op on this build** (Ubuntu ttyd 1.7.4): a foreign `Origin` still gets
  `101` and a live socket, and nothing is logged. nginx enforces Origin instead (`map $http_origin $tty_origin_ok`
  → `return 444`). Never treat `-O` as the control.
- `ttyd -H` requires a **non-empty** header (`check_auth` → `lws_hdr_custom_copy(...) > 0`), hence the
  `$tty_fwd_user` map falling back to `$remote_user`; an empty value would 407 only *after* a successful login.
- The BFF rejects any `/api/` request without `X-Auth-User` (`REQUIRE_AUTH_HEADER=1`), so the new locations send
  it. That value is not an identity — identity comes from the cookie via outsie `/admin/whoami`.
- Revoking a person = remove the email from `OUTSIE_ADMIN_EMAILS`; effective within `admin_gate.CACHE_SECONDS`
  (60 s), no deploy. Rotating the password = `htpasswd -B /etc/nginx/.htpasswd-tty tty` + reload.
- Stop the shell with `sudo systemctl stop ttyd`. BFF edits need `docker compose build bff && up -d bff`; no
  frontend build, the sign-in page is HTML served by the BFF.
- The shell is effectively root: `ubuntu` is in `sudo` and `docker`.
- The child is `/usr/local/bin/ttyd-shell`, not `bash` directly: it runs `bash -l`, then prints a
  "session ended / you may close this tab now" screen and `exec sleep`s. ttyd keeps the WebSocket open while the
  child lives, which is why the notice stays on screen instead of the terminal freezing silently; on disconnect
  ttyd sends `SIGHUP` to the child (`LWS_CALLBACK_CLOSED`), so the sleep dies with the tab and nothing leaks.

Background and the full design rationale: `~/web-ssh-hitthegroundrunning.txt` on the host.

---

---

## 11. Verification after changes

Run all applicable:

```sh
python3 -m py_compile cli-gateway/gateway/cli_provider.py \
  cli-gateway/gateway/tools/*.py agentcyto/bff/*.py
python3 -c 'import yaml; yaml.safe_load(open("cli-gateway/gateway/config.yaml")); yaml.safe_load(open("agentcyto/bff/modes.yaml"))'
python3 -c 'import json; json.load(open("cli-gateway/opencode/opencode.template.json"))'
docker compose --project-directory cli-gateway config --quiet
bash cli-gateway/scripts/check.sh
bash cli-gateway/scripts/smoke.sh heavy light muse-cli muse-agent claude-agent agy-agent
curl -fsS -H 'X-Auth-User: local' http://127.0.0.1:8890/api/health >/dev/null
curl -fsS -H 'X-Auth-User: local' http://127.0.0.1:8890/api/kb/status >/dev/null
```

Expected smoke results from the current build:
```
muse-cli      OK  ~9s   via muse-cli
muse-agent    OK  ~8s   via muse-agent
claude-agent  OK  ~2s   via claude-agent
agy-agent     OK  ~13s  via agy-agent
heavy         OK  ~3s   via heavy
light         OK  ~2s   via light
```

Expected KB status after a full ingestion:
```
{"source_dir":"/kb-source","source_dir_exists":true,"source_files":13,
 "documents":13,"total_nodes":103039,"total_equations":27375,"total_symbols":1452,...}
```

Also confirm workspace isolation after agent tests:
```sh
find workspaces -mindepth 1 -maxdepth 1 -printf '%f\n' | sort
```
Three different agent smoke tests should produce three different IDs.

KB-specific verification:
```sh
# KB read endpoints require X-Auth-User and return 200 after ingestion
curl -sS -H 'X-Auth-User: local' http://127.0.0.1:8890/api/kb/status
curl -sS -H 'X-Auth-User: local' http://127.0.0.1:8890/api/kb/documents
curl -sS -H 'X-Auth-User: local' "http://127.0.0.1:8890/api/kb/search?q=equation&limit=5"
curl -sS -H 'X-Auth-User: local' http://127.0.0.1:8890/api/kb/equations?limit=3
curl -sS -H 'X-Auth-User: local' http://127.0.0.1:8890/api/kb/symbols?limit=5
curl -sS -H 'X-Auth-User: local' http://127.0.0.1:8890/api/kb/stats

# Admin gate: writes without a token → 401 "Admin sign-in required"; a bogus token → 401 "…or expired"
# (that second message also proves outsie is reachable; a 503 means it is not)
curl -sS -X POST -H 'X-Auth-User: local' http://127.0.0.1:8890/api/kb/ingest
curl -sS -X POST -H 'X-Auth-User: local' -H 'X-Admin-Token: bogus' http://127.0.0.1:8890/api/kb/ingest
docker exec cli-gateway-bff-1 sh -c 'touch /kb-source/.w && rm /kb-source/.w && echo writable'
```

---

---

## 13. Change procedures

### 13.1 Add or change a provider key
1. Add the key to root `./.env` (name only in docs/chat).
2. Regenerate `cli-gateway/secrets/gateway.env` with the correct mapping, `chmod 600`.
3. Update `gateway/tools/check_keys.py` `WANT`/secret list if needed.
4. `docker compose restart gateway`, then `check.sh`.

### 13.2 Add a new model alias
1. Add a `model_list` entry in `gateway/config.yaml`.
2. Add fallback entries in `router_settings.fallbacks` if it participates in a chain.
3. Add expected ID to `check_keys.py` if it is a discoverable provider model.
4. Add entry to `opencode/opencode.template.json`.
5. Update `README.md`, `MASTER_PLAN.md`, and this file.
6. Validate YAML/JSON, restart gateway, run `smoke.sh <new-alias>`.

### 13.3 Change heavy/light ordering
1. Edit only `router_settings.fallbacks` in `gateway/config.yaml` (mode aliases stay the primary).
2. Keep agent variants out of the chains.
3. Restart gateway; run `smoke.sh heavy light` and confirm the `via` field for the primary; optionally break a key to verify fallback.

### 13.4 Add another CLI
1. Install the binary in the Dockerfile or stage it in `vendor/`.
2. Ensure its credential dir is staged under `secrets/cli-state/` and mounted with uid 1001 ownership.
3. Extend `_MODEL_RE`, `Spec`, `build_command()`, and output parsing in `cli_provider.py`.
4. Map its error strings in `_status_for()` so fallback works.
5. Add aliases to `config.yaml`, template, docs; test with `smoke.sh`.

### 13.5 Rotate keys
1. Generate new key at provider.
2. Update root `./.env` and regenerate `secrets/gateway.env`.
3. Recreate containers: `docker compose up -d --force-recreate gateway`.
4. Run `check.sh` and `smoke.sh`.
5. For `AUTHKEY`, regenerate htpasswd with `bash agentcyto/scripts/deploy.sh`.

**`LITELLM_MASTER_KEY` (the gateway key) has consumers outside this box** (last rotated 2026-12-15). Change all
of them in one go, never printing the value (pipe it from the user's local `env.litellm.txt`, line
`LITELLM_API_KEY=`, over ssh / stdin):
- box: root `./.env` and `cli-gateway/secrets/gateway.env` → `docker compose --project-directory cli-gateway up -d
  --force-recreate gateway bff` (both read gateway.env; a plain `restart` keeps the old env; the bff uses it as the
  `/api/retrieve` bearer). Check §6 for running jobs first.
- GCP project `top-athlete-472606-v4`: Secret Manager `litellm-master-key` (new version) → read by Cloud Run
  services `outsie`, `outsie-staging` (deploy a new revision so they pick it up) and jobs `forge-gen*`,
  `pyq-extract*`, `translate*` (read it on each execution).
- GitHub `silverstone-git/outstagram` (outstagram-server) Actions secret `LITELLM_MASTER_KEY` (forge workflows).
- user's PC: `outstagram-workspace/env.litellm.txt` (KEY=VALUE: `LITELLM_API_KEY`, `OPENROUTER_API_KEY`),
  `outstagram-workspace/gateway.env`, `outstagram-workspace/agentcyto/.env`.

### 13.6 Change a mode mapping or budget without a rebuild

1. Edit `agentcyto/bff/modes.yaml` (mode → chat/agent alias, `allow_paid`, `daily_budget_usd`, price estimates).
2. `POST /api/admin/reload` with `X-Auth-User` **and** `X-Admin-Token` (see §13.7), or restart the `bff` container.
3. Verify `GET /api/modes` and run one chat per changed mode.
4. BFF code/static UI changes require `docker compose --project-directory cli-gateway build bff && up -d bff`; DB schema changes require a migration (the current `CREATE TABLE IF NOT EXISTS` does not alter existing tables).

### 13.7 Re-ingest or rebuild the KB

Every write below needs `X-Admin-Token` (since 2026-11-23). The easy path is the admin page. From the shell,
sign in on the admin page, copy `token` from the tab's sessionStorage key `agentcyto_admin_session` (valid 2 h;
never paste it into chat or logs), then e.g.
`curl -X POST -H 'X-Auth-User: local' -H "X-Admin-Token: $TOKEN" http://127.0.0.1:8890/api/kb/ingest`.
Restarting the `bff` container needs no token and does not re-ingest.

1. `POST /api/kb/ingest` with `X-Auth-User` — ingests all `.md` files in `KB_SOURCE_DIR`; skips files whose SHA-256 is unchanged (idempotent).
2. `POST /api/kb/reindex` — wipes all KB data and re-ingests from scratch (use after parser/schema changes).
3. `DELETE /api/kb/clear` — removes all KB data.
4. `GET /api/kb/status` — confirm `files_ingested`/`files_skipped` and stable node counts.
5. After any `db.py` KB schema change, existing tables are not altered (`CREATE TABLE IF NOT EXISTS`); drop `kb_*` tables manually or run reindex if needed.
6. Rebuild BFF image if `kb.py` or parser regexes change: `docker compose --project-directory cli-gateway build bff && up -d --force-recreate bff`.

---

---

## 15. Known issues, gotchas, troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `muse: command not found` inside `docker exec … bash -lc` | login shell resets `PATH` | use `bash -c`; PATH is `/opt/muse/bin:/home/app/.local/bin:…` |
| `installed binary is missing; rerun the installer` | Muse binary volume empty/root-owned | run `MUSE_LAUNCHER_INSTALL=1 muse`; keep host bind mount owned by uid 1001 |
| `TMPDIR '/tmp' produced … inside workspace` | cwd == TMPDIR | `cd /scratch` and `export TMPDIR=/tmp` |
| NIM `MISSING: nemotron-3-super-120b-a12b` | provider catalog drift | already fixed to `nemotron-3.5-super-vl-120b-a12b`; keep `check_keys.py` current |
| agent writes into another session's files | shared workspace | keep the hex session id as `workspace_id`; BFF creates the dir and rejects non-hex ids |
| mid-stream provider death | tokens already sent | not recoverable by LiteLLM; future BFF marks `partial` and retries from checkpoint |
| CLI model fails and falls back unexpectedly | bad/expired login | check `sessions.sh`, staged credentials, or run `scripts/login.sh` |
| `claude-agent` 401 "OAuth session expired and could not be refreshed"; `heavy` answers `via muse-spark` | the host's `~/.claude` login expired (the gateway shares it) | log in again on the host, or set `CLAUDE_CODE_OAUTH_TOKEN` — see §10.10 |
| `check.sh` says key EMPTY | wrong key name in `gateway.env` | consult §5.2 mapping |
| scripts say `Permission denied` | scripts are mode 0644 | invoke with `bash …` or `chmod +x` deliberately |
| `muse usage` says `no_allowance` | Muse CLI is not subscription-backed | rely on `META_API_KEY`/contributor credit; measure before promoting in chains |
| `brev` expected as a model | it is GPU infrastructure, not an LLM | see `MASTER_PLAN.md` §7; out of scope for v1 |
| `opencode/big-pickle` expected in `light` | OpenCode free-tier models are OpenCode-only; other clients get HTTP 403 | keep it as a separate native `opencode/*` model; only gateway aliases belong in fallback chains |

### Frontend / KB additions (2026-11-22)

| Symptom | Cause | Fix |
|---|---|---|
| blank/black page at `/agentcyto/` | Vite built absolute `/assets/…` URLs, or Tailwind v4 plugin missing | keep `base: '/agentcyto/'` and `@tailwindcss/vite`; rebuild frontend **and** the `bff` image |
| UI classes have no effect (`Cannot apply unknown utility class`) | Tailwind v4 needs `--color-*` theme variables | see `src/index.css` `@theme` |
| attached KB had no effect on answers | BFF ignored `kb_docs` (fixed 2026-11-22) | retrieval now in `run_job`; check for `trace`/`retrieval` SSE events |
| KB context missing for `heavy`/CLI models | CLI provider drops system messages | passages are prepended to the last *user* message — keep it that way |
| Equation counts far below `grep -c '$$'` | parser dropped one-line `$$…$$` (fixed) | reindex after parser fixes (`knowledge-base.md` §9.7) |
| streaming shows one bubble per chunk | stale closure in `handleEvent` (fixed) | live turn stored in refs; do not read `attempt` state inside the SSE handler |
| `bff` restarting, log `ModuleNotFoundError: No module named 'admin_gate'` (or any new module) | Dockerfile copies BFF files by name | add the file to the `COPY` line in `agentcyto/bff/Dockerfile`, rebuild |
| admin page: "This Google account is not an admin" | email not in outsie's `OUTSIE_ADMIN_EMAILS` | add it on outsie (agentcyto keeps no list) |
| admin page bounces back to the sign-in card | admin token expired (2 h) or revoked | sign in again |
| Google sign-in returns to the wrong place or errors before `/admin` | Supabase redirect allow-list | add `https://t.aryan.cfd/agentcyto/**` to the Supabase project's Auth redirect URLs |
| KB writes return 503 "Cannot reach outsie" | outsie down or `OUTSIE_URL` wrong | fails closed by design; fix outsie / `OUTSIE_URL`, then `up -d bff` |
| upload/create skill returns 503 "mounted read-only" or 500 on write | `repo/` not writable by uid 1001 | `sudo chown -R 1001:1001 repo` (or `chmod -R u+w`); check the compose mount has no `:ro` |
| page scrolls below the footer on phones | `min-height:100vh` > visible viewport | root is `height:100%; overflow:hidden`, shell uses `100dvh` |

Additional caveats:
- Muse binary is ~417 MB in `secrets/cli-state/muse-bin/`; account for this in backups.
- `GEMINI_API_KEY_alt` is assumed to be a separate quota bucket; not yet proven.
- Claude OAuth token env var is intentionally empty; credentials are mounted.
- OpenCode template default is still `gateway/nemotron-super`, not `heavy`/`light`.
- Git repo is initialised; no secret files are tracked.

---
