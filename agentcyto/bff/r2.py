"""Minimal Cloudflare R2 (S3 API) client, stdlib only: SigV4 presigned URLs + signed requests.

Env: R2_S3_ENDPOINT (https://<account>.r2.cloudflarestorage.com), R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY,
PDF_R2_BUCKET (default "outstagram", private), PDF_R2_PREFIX (default "agentcyto-pdf/").
Keys and signatures never get logged; presigned URLs are short-lived and handed only to admins.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import os
import urllib.parse

REGION, SERVICE = "auto", "s3"


def _cfg() -> tuple[str, str, str]:
    return (os.environ.get("R2_S3_ENDPOINT", "").rstrip("/"), os.environ.get("R2_ACCESS_KEY_ID", ""),
            os.environ.get("R2_SECRET_ACCESS_KEY", ""))


BUCKET = os.environ.get("PDF_R2_BUCKET", "outstagram")
PREFIX = os.environ.get("PDF_R2_PREFIX", "agentcyto-pdf/")


def configured() -> bool:
    return all(_cfg())


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def _signing_key(secret: str, date: str) -> bytes:
    k = _sign(("AWS4" + secret).encode(), date)
    return _sign(_sign(_sign(k, REGION), SERVICE), "aws4_request")


def _q(s: str) -> str:
    return urllib.parse.quote(s, safe="-_.~")


def _canon_query(params: dict[str, str]) -> str:
    return "&".join(f"{_q(k)}={_q(v)}" for k, v in sorted(params.items()))


def _path(key: str | None, bucket: str) -> str:
    return f"/{bucket}" + (f"/{urllib.parse.quote(key, safe='/-_.~')}" if key is not None else "")


def presign(method: str, key: str, expires: int = 3600, bucket: str | None = None,
            headers: dict[str, str] | None = None, query: dict[str, str] | None = None) -> str:
    """Query-string SigV4 URL. `headers` (e.g. content-type) become signed: the client must send them as is."""
    endpoint, ak, sk = _cfg()
    if not (endpoint and ak and sk):
        raise RuntimeError("R2 is not configured")
    host = urllib.parse.urlparse(endpoint).netloc
    now = _dt.datetime.now(_dt.timezone.utc)
    amz, date = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    scope = f"{date}/{REGION}/{SERVICE}/aws4_request"
    hdrs = {"host": host, **{k.lower(): v.strip() for k, v in (headers or {}).items()}}
    signed = ";".join(sorted(hdrs))
    params = {**(query or {}), "X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-Credential": f"{ak}/{scope}",
              "X-Amz-Date": amz, "X-Amz-Expires": str(min(max(expires, 1), 604800)), "X-Amz-SignedHeaders": signed}
    path = _path(key, bucket or BUCKET)
    canon = "\n".join([method.upper(), path, _canon_query(params),
                       "".join(f"{k}:{hdrs[k]}\n" for k in sorted(hdrs)), signed, "UNSIGNED-PAYLOAD"])
    sts = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(canon.encode()).hexdigest()])
    params["X-Amz-Signature"] = hmac.new(_signing_key(sk, date), sts.encode(), hashlib.sha256).hexdigest()
    return f"{endpoint}{path}?{_canon_query(params)}"


def signed_headers(method: str, key: str | None, body: bytes = b"", bucket: str | None = None,
                   query: dict[str, str] | None = None, headers: dict[str, str] | None = None) -> tuple[str, dict]:
    """Header-signed request (for bucket-level calls such as ?cors that need a signed body hash)."""
    endpoint, ak, sk = _cfg()
    host = urllib.parse.urlparse(endpoint).netloc
    now = _dt.datetime.now(_dt.timezone.utc)
    amz, date = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    scope = f"{date}/{REGION}/{SERVICE}/aws4_request"
    payload = hashlib.sha256(body).hexdigest()
    hdrs = {"host": host, "x-amz-content-sha256": payload, "x-amz-date": amz,
            **{k.lower(): v.strip() for k, v in (headers or {}).items()}}
    signed = ";".join(sorted(hdrs))
    q = _canon_query(query or {})
    path = _path(key, bucket or BUCKET)
    canon = "\n".join([method.upper(), path, q, "".join(f"{k}:{hdrs[k]}\n" for k in sorted(hdrs)), signed, payload])
    sts = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(canon.encode()).hexdigest()])
    sig = hmac.new(_signing_key(sk, date), sts.encode(), hashlib.sha256).hexdigest()
    hdrs["authorization"] = f"AWS4-HMAC-SHA256 Credential={ak}/{scope}, SignedHeaders={signed}, Signature={sig}"
    hdrs.pop("host")
    return f"{endpoint}{path}" + (f"?{q}" if q else ""), hdrs
