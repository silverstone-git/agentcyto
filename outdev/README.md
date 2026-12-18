# outdev: the Outstagram dev MCP

`https://t.aryan.cfd/outdev/mcp` → nginx → `127.0.0.1:8895` → container `outdev-mcp` (this folder). An external AI
gets a jailed dev box over `~/cyto/outstagram-workspace` (outstagram-server, outstagram-mobile, outstagram-web,
pariksha): files, git, Python/JS, Postgres (prod + staging), Cloud Run deploys, logs. 40 tools; call `guide` first.

## Connect
MCP URL `https://outdev.aryan.cfd/outdev/mcp` (own host for Gemini, nginx site `outdev.aryan.cfd`; `t.aryan.cfd/outdev/mcp` still works), OAuth client id/secret from the laptop's `env/env.outdevmcp.txt`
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
