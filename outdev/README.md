# outdev: the Outstagram dev MCP

`https://t.aryan.cfd/outdev/mcp` → nginx → `127.0.0.1:8895` → container `outdev-mcp` (this folder). An external AI
gets a jailed dev box over `~/cyto/outstagram-workspace` (outstagram-server, outstagram-mobile, outstagram-web,
pariksha): files, git, Python/JS, Postgres (prod + staging), Cloud Run deploys, logs. 50 tools; call `guide` first.

## Connect
MCP URL `https://outdev.aryan.cfd/outdev/mcp` (own host for Gemini, nginx site `outdev.aryan.cfd`; `t.aryan.cfd/outdev/mcp` still works), OAuth client id/secret from the workspace `env/env.outdevmcp.txt`
(`OUTSTAGRAM_DEV_OAUTH_CLIENT_ID` / `OUTSGRAM_DEV_OAUTH_CLIENT_SECRET`). Grants: authorization_code + PKCE S256
(redirect hosts: claude.ai, claude.com, anthropic.com, gemini/google, oauth-redirect.googleusercontent.com, chatgpt/openai, localhost), refresh_token,
client_credentials. The client id contains `:`; Basic auth accepts it raw or form-encoded.

## Credentials: all scoped to `~/cyto/outstagram-workspace/.devmcp/` (mode 711; subdirs 700)
| Path | What |
|---|---|
| `secrets/outdev.env` | OAuth client, JWT signing key, `POSTGRES_URL(_STAGING)` (Supabase **session pooler**, IPv4; the direct hosts are IPv6-only and Docker has no IPv6). Values single-quoted: compose `env_file` interpolates `$`. |
| `secrets/root.crt` | Supabase CA (public) |
| `gcloud/gcp-sa.json` | service account `outdev-mcp@top-athlete-472606-v4` (run.developer, cloudbuild.builds.editor, logging.viewer, storage.admin, artifactregistry.writer, serviceusage consumer, actAs the compute SA) |
| `ssh/<repo>` | one read-write GitHub **deploy key** per repo (`outstagram`, `outstagram-mobile`, `outstagram-web`, `pariksha`), titled "outdev-mcp (agentcyto box, 2026-12-17)" |
| `gitconfig` | commit identity (the owner's), included by each repo's local config |
| `devenv.sh` | `source` it in a shell for the same scoped access (DB URLs, gcloud SA) |

Nothing is written to `~/.gitconfig`, `~/.ssh` or `~/.config/gcloud`. Each repo has repo-local `core.sshCommand`,
`include.path`, `core.sharedRepository=group` and an ssh `origin`.

## Working directory, paths, errors (2026-12-20, from client feedback)
- Every tool that works on files or a repo takes `cwd` (e.g. `/outstagram-server`). `cd` is kept per `Mcp-Session-Id`, and some clients
  spread one conversation over several sessions, so it looked as if `cd` was forgotten. Prefer `cwd`.
- `/` is the workspace root in tool paths **and** in program arguments (`git -C /outstagram-mobile`); real paths work too.
- A failed call returns `error: ...` plus a JSON line: `error_code`, `cwd_used`, `venv`, `hint`.
- Calls run in worker threads, so a slow pip or git call doesn't block the others.
- Progress between conversations: the Pariksha `agent_session_*` / `agent_asset_*` tools through `pariksha(...)`.

## Tests
- `install_python_package` makes one venv per repo in `.home/venvs/<repo>`, not `<repo>/.venv`: the host's python has another
  path, so the two can't share one.
  For outstagram-server: `requirements='requirements.txt', packages=['pymupdf>=1.24']` (CI installs pymupdf separately).
- `run_tests(kind='unit' | 'integration' | 'ci')` reads the modules from `.github/workflows/test.yml`, so it follows CI.
  `unit` = steps CI names "Unit test"; the rest is `integration`; `args` filters by name.
- `outstagram.*` imports work through the link `.home/pkg/outstagram` -> `outstagram-server`.
- Each run gets a new empty database on `outdev-testdb` (Postgres 17, CI uses 16; data in RAM, internal network, no
  ports). Databases of finished runs are dropped when the next one starts.

- The server's own tools: `docker run --rm -v ~/cyto/agentcyto/outdev/test_tools.py:/t.py:ro outdev-mcp:local python /t.py` (no network, no
  real workspace). Run it on a fresh build before `up -d`.

## Deploying a change without filling the disk
A full rebuild needs about 4 GB free for a while (on 2026-12-24 one filled the shared disk). When only `server.py`, `browserd.mjs` or
`pw-hook.mjs` changed, put the new code on top of the image that is there: `docker build -q -f Dockerfile.code -t outdev-mcp:next .`, run the
test above against `outdev-mcp:next`, and only if it exits 0: `docker tag outdev-mcp:next outdev-mcp:local && docker compose up -d --no-build outdev`.
This still unpacks the old image into the build cache: about 2.1 GB until it is cleaned, so have 4 GB free here too (measured 2026-12-24).
Clean up at once: `docker rmi` the replaced image by ID, then `docker buildx prune -f --all --filter id=<id>` for each cache entry created by
this build (`docker buildx du --verbose`, "Created at"). Entries go child first, so repeat until none is left. Never prune without the ID filter.

## Papers, shell, merge, keys (2026-12-24)
- `paper(action=...)`: a past paper from PDF to the real site (`action='help'` lists the steps). It calls the Pariksha OS tools `pyq_import_*`
  and `pyq_paper_*`, so checks, picture cleaning, page views and publishing need nothing from the owner's PC.
- `bash` = a shell as the runner; `edit_files` = many exact edits, all or nothing; `gh_merge` = squash-merge, refused unless every check passed.
- `env/` holds live keys and is world-readable on the host. In the container it is covered by an empty tmpfs; the real folder is mounted
  read-only under `/root` (closed to the runner) for `env_keys` only.

## Browser (`browser`, `browser_inspect`, `browser_close`, `start_dev_server`, `run_e2e`)
- `browserd.mjs` (Playwright 1.65.1) runs as the runner, starts on first use and talks to `server.py` over a unix socket in
  `/run/outdev-browser`. At most 3 sessions, closed after 15 idle minutes; one `run_e2e` job at a time.
- The owner allowed open browsing (2026-12-20). Chromium's own sandbox can't start in this container, so the runner uid and
  the container are the boundary. `file:` URLs and the cloud metadata address are blocked **in the browser only**.
- The browser is a copy of the host's build 1255 in `.devmcp/browsers` (read-only, not writable by the runner). Playwright
  and browser versions go together. To change both: edit the version in the Dockerfile, then
  `PLAYWRIGHT_BROWSERS_PATH=~/cyto/outstagram-workspace/.devmcp/browsers npx playwright@<version> install chromium-headless-shell`,
  `chmod -R g-w,o-w` it and rebuild.
- `run_e2e` maps `import 'playwright'` to this copy (`pw-hook.mjs`), whatever version the repo pins.

## GitHub API (`ci_status`, `ci_logs`, `gh_pr` with a title)
Off until `OUTDEV_GITHUB_TOKEN` is in `secrets/outdev.env`. Use a **fine-grained** token limited to the four repos with
Actions: read, Pull requests: read and write (plus the default Metadata: read), and an expiry date. `gh_pr` only opens
drafts from a feature branch into main. Recreate the container after adding it (`docker compose up -d`).

## Isolation
- The server runs as root in the container only to hold secrets. Everything that runs chosen programs (git, python,
  pip, npm/bun, awk, sed, rg, pipes, tests) runs as **uid 1500, gid 1001** (the box's ubuntu group, umask 002, repos
  group-writable) with a scrubbed env: no DB URLs, no OAuth or GCP secrets. Verified: it cannot read
  `/proc/1/environ`, `.devmcp/secrets`, `/secrets/gcp-sa.json` or `~/.ssh`.
- Root never runs git in a repo (repo config like core.fsmonitor could execute commands); gcloud and SQL only run
  through fixed tools.
- The deploy keys are copied to `/run/outdev-ssh` for the runner, and `outdev-ssh` picks the right key per repo. Push
  access is the capability the git tool grants anyway.
- Paths: `/` = the workspace; `.devmcp` is refused; argv paths outside the workspace are refused.
- Destructive tools need `confirm=true`: delete, deploys, rollback, force-push/reset --hard/clean -f/branch -D, and
  DB writes (`write=true` too).
- Caps: `cap_drop ALL` + SETUID/SETGID/CHOWN/DAC_OVERRIDE/FOWNER/KILL, no-new-privileges, 2 GB, 512 pids.

## Deploys
- **Prod:** `redeploy_outstagram_gcp_service` runs the Cloud Build trigger on main. The same thing happens on every
  merge, so prefer merging.
- **Staging:** `redeploy_outstagram_gcp_service_staging(branch)` does `gcloud run deploy outsie-staging --source` from a
  temporary worktree (verified 2026-12-17: outsie-staging-00042).
- Follow either with `job_status`, `build_status` and `service_status`.

## Operate
`cd ~/cyto/agentcyto/outdev && docker compose up -d --build`; health `curl 127.0.0.1:8895/outdev/health`; logs
`docker logs outdev-mcp` (one JSON line per tool call, no arguments). nginx block in
`/etc/nginx/sites-enabled/t.aryan.cfd` (backup `~/nginx-t.aryan.cfd.bak-20261217-outdev`).
Revoke: delete the deploy keys on GitHub, disable the SA key, rotate the OAuth client in `outdev.env`.
