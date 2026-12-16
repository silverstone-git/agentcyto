"""Lightweight OAuth 2.0 endpoints for MCP clients (e.g. Gemini) that require OAuth.

Configured via env vars:
  MCP_OAUTH_CLIENT_ID     (default: "agentcyto-mcp")
  MCP_OAUTH_CLIENT_SECRET (default: LITELLM_MASTER_KEY)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

router = APIRouter()

_CODES: dict[str, dict] = {}
_CODE_TTL = 300


def _client_creds() -> tuple[str, str]:
    cid = os.environ.get("MCP_OAUTH_CLIENT_ID", "agentcyto-mcp").strip()
    csec = (os.environ.get("MCP_OAUTH_CLIENT_SECRET") or os.environ.get("LITELLM_MASTER_KEY") or "").strip()
    return cid, csec


def _access_token() -> str:
    return (os.environ.get("LITELLM_MASTER_KEY") or "").strip()


def _base_url(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    prefix = request.headers.get("x-forwarded-prefix", "").rstrip("/")
    return f"{proto}://{host}{prefix}"


@router.get("/.well-known/oauth-authorization-server")
async def oauth_metadata(request: Request):
    base = _base_url(request)
    return JSONResponse({
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "client_credentials"],
        "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
        "code_challenge_methods_supported": ["S256", "plain"],
    })


@router.get("/oauth/authorize")
async def oauth_authorize(
    client_id: str,
    redirect_uri: str,
    response_type: str = "code",
    state: str = "",
    code_challenge: str = "",
    code_challenge_method: str = "",
):
    expected_id, _ = _client_creds()
    if not hmac.compare_digest(client_id, expected_id):
        return JSONResponse({"error": "invalid_client"}, status_code=400)
    if response_type != "code":
        return JSONResponse({"error": "unsupported_response_type"}, status_code=400)

    now = time.time()
    for k in [k for k, v in _CODES.items() if v["exp"] < now]:
        _CODES.pop(k, None)

    code = secrets.token_urlsafe(24)
    _CODES[code] = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "exp": now + _CODE_TTL,
    }
    params = {"code": code}
    if state:
        params["state"] = state
    sep = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(f"{redirect_uri}{sep}{urlencode(params)}", status_code=302)


@router.post("/oauth/token")
async def oauth_token(request: Request):
    ct = request.headers.get("content-type", "")
    raw = await request.body()
    if "application/json" in ct:
        data = json.loads(raw) if raw else {}
    else:
        parsed = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
        data = {k: v[0] if v else "" for k, v in parsed.items()}

    client_id = str(data.get("client_id") or "")
    client_secret = str(data.get("client_secret") or "")

    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(auth[6:].strip()).decode("utf-8")
            if ":" in decoded:
                client_id, client_secret = decoded.split(":", 1)
        except Exception:
            pass

    expected_id, expected_secret = _client_creds()
    if not expected_secret or not (
        hmac.compare_digest(client_id, expected_id) and hmac.compare_digest(client_secret, expected_secret)
    ):
        return JSONResponse({"error": "invalid_client"}, status_code=401)

    grant_type = str(data.get("grant_type") or "client_credentials")
    if grant_type == "authorization_code":
        code = str(data.get("code") or "")
        entry = _CODES.pop(code, None)
        if not entry or entry["exp"] < time.time():
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        if entry["code_challenge"]:
            verifier = str(data.get("code_verifier") or "")
            if entry["code_challenge_method"] == "S256":
                digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            else:
                digest = verifier
            if not hmac.compare_digest(digest, entry["code_challenge"]):
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
    elif grant_type != "client_credentials":
        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)

    token = _access_token()
    if not token:
        return JSONResponse({"error": "server_error", "error_description": "LITELLM_MASTER_KEY not configured"}, status_code=500)

    return JSONResponse({
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": 3600,
    })
