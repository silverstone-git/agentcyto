"""Web shell (/tty) gate: outsie Google sign-in, turned into an HttpOnly cookie.

Why a cookie and not a header: ttyd's terminal is a WebSocket, and the browser WebSocket API
cannot set custom request headers, so the KB admin page's `X-Admin-Token` can never be attached
to the `wss://` handshake. Cookies are sent on the handshake automatically. So the 2-hour outsie
admin token lives in `tty_session`: HttpOnly, Secure, SameSite=Strict, Path=/tty.

Flow (nginx owns the first gate, a long basic-auth password):
  GET  /tty/                basic auth -> auth_request -> verify()
  verify()                  403 when the cookie is missing/expired/not an admin, which nginx
                            maps to a 302 -> /tty-auth. It must NOT be 401: nginx would turn a
                            401 into another basic-auth prompt and the two gates would fight.
  GET  /tty-auth            login_page(): Supabase PKCE redirect to Google
  POST /api/tty/session     exchange ?code -> outsie POST /admin/session -> Set-Cookie
  POST /api/tty/logout      clears the cookie

agentcyto keeps no allow-list of its own: outsie's OUTSIE_ADMIN_EMAILS decides, and taking an
email off that list locks the shell out within admin_gate.CACHE_SECONDS. Fails closed - if
outsie is unreachable every request is denied.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from fastapi import HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse

import admin_gate

COOKIE_NAME = "tty_session"
COOKIE_PATH = "/tty"          # never sent to /p, /agentcyto, /indiamacro, /api/v1
DEFAULT_TTL = 7200            # outsie admin tokens are 2 hours


def _max_age(expires_at: object) -> int:
    """Cookie lifetime from outsie's expires_at, clamped to DEFAULT_TTL."""
    ttl = DEFAULT_TTL
    if isinstance(expires_at, str) and expires_at:
        try:
            when = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            ttl = int((when - datetime.now(timezone.utc)).total_seconds())
        except ValueError:
            pass
    return max(60, min(ttl, DEFAULT_TTL))


async def verify(request: Request) -> Response:
    """nginx auth_request target: 204 + X-Tty-User when allowed, 403 otherwise."""
    token = request.cookies.get(COOKIE_NAME) or ""
    if not token or len(token) > 4096:
        return Response(status_code=403)
    try:
        # Same check the KB admin uses: rejects the CLI "secret" identity too.
        who = await admin_gate._whoami(token)  # noqa: SLF001 - deliberate reuse
    except HTTPException:
        return Response(status_code=503)  # outsie unreachable -> deny (nginx: not 2xx)
    if not who:
        return Response(status_code=403)
    return Response(status_code=204, headers={"X-Tty-User": who})


async def session(auth_code: str, code_verifier: str) -> Response:
    """Exchange the Google PKCE code and drop the token into an HttpOnly cookie."""
    data = await admin_gate.create_session(auth_code, code_verifier)
    token = str((data or {}).get("token") or "")
    if not token:
        raise HTTPException(502, "outsie did not return a session token")
    resp = JSONResponse({
        "email": (data or {}).get("email"),
        "expires_at": (data or {}).get("expires_at"),
    })
    # The token itself never reaches JavaScript.
    resp.set_cookie(
        COOKIE_NAME,
        token,
        max_age=_max_age((data or {}).get("expires_at")),
        path=COOKIE_PATH,
        httponly=True,
        secure=True,
        samesite="strict",
    )
    return resp


def logout() -> Response:
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE_NAME, path=COOKIE_PATH)
    return resp


_PAGE = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>Sign in &middot; terminal</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body {
    margin: 0; min-height: 100vh; display: grid; place-items: center;
    background: #000; color: #f5f5f7;
    font: 15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  main { width: min(420px, calc(100vw - 3rem)); text-align: center; }
  h1 { font-size: 1.5rem; font-weight: 600; letter-spacing: -.02em; margin: 0 0 .5rem; }
  p  { color: #a1a1a6; margin: 0 0 1.75rem; min-height: 1.5em; }
  button {
    font: inherit; font-weight: 500; color: #000; background: #fff;
    border: 0; border-radius: 980px; padding: .7rem 1.6rem; cursor: pointer;
  }
  button:hover { background: #d6d6d6; }
  button:disabled { opacity: .5; cursor: default; }
  .spin {
    width: 18px; height: 18px; margin: 0 auto; border-radius: 50%;
    border: 2px solid #2c2c2e; border-top-color: #f5f5f7; animation: r .8s linear infinite;
  }
  @keyframes r { to { transform: rotate(360deg); } }
  footer { margin-top: 2rem; font-size: 12px; color: #6e6e73; }
</style>
</head>
<body>
<main>
  <h1>Terminal</h1>
  <p id="msg">Redirecting to Google&hellip;</p>
  <div id="spin" class="spin"></div>
  <button id="btn" hidden>Continue with Google</button>
  <footer>Access is limited to allow-listed Google accounts.</footer>
</main>
<script>
"use strict";
const SUPABASE = __SUPABASE__;
const PKCE_KEY = "tty_pkce";
const msgEl = document.getElementById("msg");
const btnEl = document.getElementById("btn");
const spinEl = document.getElementById("spin");

const say = (t, spinner) => {
  msgEl.textContent = t;
  spinEl.style.display = spinner ? "block" : "none";
  btnEl.hidden = !!spinner;
};
const b64url = (b) =>
  btoa(String.fromCharCode(...b)).replace(/\\+/g, "-").replace(/\\//g, "_").replace(/=+$/, "");

async function begin() {
  if (!SUPABASE) { say("Google sign-in is not configured on outsie.", false); return; }
  const verifier = b64url(crypto.getRandomValues(new Uint8Array(32)));
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  sessionStorage.setItem(PKCE_KEY, verifier);
  const p = new URLSearchParams({
    provider: "google",
    redirect_to: location.origin + "/tty-auth",
    code_challenge: b64url(new Uint8Array(digest)),
    code_challenge_method: "s256",
  });
  location.assign(SUPABASE + "/auth/v1/authorize?" + p);
}

async function finish(code) {
  const verifier = sessionStorage.getItem(PKCE_KEY);
  sessionStorage.removeItem(PKCE_KEY);
  if (!verifier) { say("Sign-in session expired. Please try again.", false); return; }
  say("Verifying with outsie\\u2026", true);
  let r;
  try {
    r = await fetch("/api/tty/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ auth_code: code, code_verifier: verifier }),
    });
  } catch (e) {
    say("Could not reach the server. Please try again.", false);
    return;
  }
  if (!r.ok) {
    let detail = r.status === 403 ? "This Google account is not allowed." : "Sign-in failed.";
    try { const j = await r.json(); if (typeof j.detail === "string") detail = j.detail; } catch (e) {}
    say(detail, false);
    return;
  }
  say("Signed in. Opening terminal\\u2026", true);
  location.replace("/tty/");
}

(function main() {
  btnEl.addEventListener("click", begin);
  const url = new URL(location.href);
  const code = url.searchParams.get("code");
  const providerError = url.searchParams.get("error_description") || url.searchParams.get("error");
  for (const k of ["code", "error", "error_code", "error_description", "state"]) url.searchParams.delete(k);
  if (code || providerError) window.history.replaceState(null, "", url.pathname + url.search);
  if (providerError) { say(providerError, false); return; }
  if (code) { finish(code); return; }
  begin();
})();
</script>
</body></html>
"""


async def login_page() -> HTMLResponse:
    cfg = await admin_gate.auth_config()  # raises 503 if outsie is unreachable
    supabase = (cfg or {}).get("supabase_url") or None
    # json.dumps gives a correctly escaped JS string literal (and a bare null when absent).
    return HTMLResponse(
        _PAGE.replace("__SUPABASE__", json.dumps(supabase)),
        headers={"Cache-Control": "no-store"},
    )
