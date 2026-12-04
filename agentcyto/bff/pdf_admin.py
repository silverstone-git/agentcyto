"""Books from PDF (admin): RunPod key + account, PDF jobs, kill switch. The OCR itself runs in the pdfworker
container (agentcyto/pdfworker); this module only reads its SQLite store, sets flags, and holds the key file.

Shared with the worker:
  PDFWORK=/pdfwork           job files + PDF_DB (default /pdfwork/pdfworker.db), the worker's queue/status
  RUNPOD_KEY_FILE            secrets/pdfworker/runpod.key (rw here, ro in the worker). Never returned or logged:
                             the API only ever shows the last 4 characters.

The kill switch works even when the worker is down: it sets the `kill` flag for the worker AND terminates every
`agentcyto-chandra-*` pod itself, then verifies the account shows none of ours.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from admin_gate import require_kb_admin
from pdfworker.pods import PodManager, Timing
from pdfworker.runpod import RunPod, RunPodError
from pdfworker.store import TERMINAL, Store

PDFWORK = Path(os.environ.get("PDFWORK", "/pdfwork"))
PDF_DB = os.environ.get("PDF_DB") or str(PDFWORK / "pdfworker.db")
KEY_FILE = Path(os.environ.get("RUNPOD_KEY_FILE", "/pdf-secrets/runpod.key"))
KEY_RE = re.compile(r"^rpa_[A-Za-z0-9_]{20,200}$")
STALE_S = 120          # worker status older than this -> "worker offline"

router = APIRouter(prefix="/api/pdf")
_store: Store | None = None


def enabled() -> bool:
    return PDFWORK.is_dir()


def store() -> Store:
    global _store
    if not enabled():
        raise HTTPException(503, "Books from PDF is not set up on this server (no /pdfwork volume).")
    if _store is None:
        _store = Store(PDF_DB)
    return _store


def _key() -> str:
    try:
        m = re.search(r"rpa_[A-Za-z0-9_]+", KEY_FILE.read_text(encoding="utf-8"))
        return m.group(0) if m else ""
    except OSError:
        return ""


def _key_status() -> dict:
    k = _key()
    return {"set": bool(k), "last4": k[-4:] if k else None,
            "updated": KEY_FILE.stat().st_mtime if k else None}


def _write_key(k: str) -> None:
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = KEY_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(k + "\n")
    os.replace(tmp, KEY_FILE)


def _job_view(j: dict) -> dict:
    j = dict(j)
    j.pop("pdf_path", None)                       # server paths stay server-side
    r = j.get("result") or {}
    j["result"] = r and {k: r.get(k) for k in ("pages", "markers", "headings", "flagged", "unrepaired", "spent_usd")}
    return j


def _kill(rp: RunPod) -> dict:
    res = PodManager(rp, timing=Timing(verify_s=300, verify_poll_s=5), log=lambda m: None).kill_all()
    acct = rp.account()
    ours = [p["id"] for p in acct["pods"] if (p.get("name") or "").startswith("agentcyto-chandra")]
    return {**res, "still_billing": sorted(set(res["still_billing"]) | set(ours)),
            "spend_per_hr": acct["spend_per_hr"], "balance": acct["balance"]}


# --- account + key ------------------------------------------------------------------------------------------

@router.get("/account")
async def account(_admin: str = Depends(require_kb_admin)):
    st = store()
    status = st.kv_get("status", {}) or {}
    at = status.get("at") or 0
    worker_ok = bool(at) and time.time() - at < STALE_S
    out = {"key": _key_status(), "worker_online": worker_ok, "status_at": at or None,
           "paused": bool(st.kv_get("paused")), "kill_pending": bool(st.kv_get("kill")),
           "status": status, "pods": st.pods(active_only=True)}
    if out["key"]["set"] and not worker_ok:
        # Worker offline: still show live money facts straight from RunPod.
        try:
            acct = await asyncio.to_thread(RunPod(_key()).account)
            out["live"] = {"balance": acct["balance"], "spend_per_hr": acct["spend_per_hr"],
                           "pods": [{"id": p["id"], "name": p.get("name"), "costPerHr": p.get("costPerHr"),
                                     "ours": (p.get("name") or "").startswith("agentcyto-chandra")} for p in acct["pods"]]}
        except RunPodError as e:
            out["live_error"] = str(e)
    return out


class KeyBody(BaseModel):
    key: str = Field(min_length=20, max_length=200)


@router.put("/key")
async def put_key(body: KeyBody, admin: str = Depends(require_kb_admin)):
    k = body.key.strip()
    if not KEY_RE.match(k):
        raise HTTPException(400, "That doesn't look like a RunPod API key (rpa_…).")
    try:
        acct = await asyncio.to_thread(RunPod(k).account)
    except RunPodError as e:
        raise HTTPException(400, f"RunPod rejected the key: {e}") from None
    old = _key()
    if old and old != k:
        st = store()
        if any(j["status"] not in TERMINAL + ("queued",) for j in st.jobs(200)):
            raise HTTPException(409, "A book is being converted. Stop it (or wait) before replacing the key.")
    await asyncio.to_thread(_write_key, k)
    store().event(None, f"RunPod key saved by {admin} (…{k[-4:]})")
    return {"key": _key_status(), "balance": acct["balance"], "spend_per_hr": acct["spend_per_hr"]}


@router.delete("/key")
async def delete_key(admin: str = Depends(require_kb_admin)):
    """Removing the key first terminates our pods (verified) with it, so nothing keeps billing unseen."""
    k = _key()
    if not k:
        return {"key": _key_status()}
    st = store()
    st.cancel(None)
    try:
        res = await asyncio.to_thread(_kill, RunPod(k))
    except RunPodError as e:
        raise HTTPException(502, f"Couldn't verify with RunPod that our pods are gone ({e}); key kept.") from None
    if res["still_billing"]:
        raise HTTPException(409, f"Pods still billing ({', '.join(res['still_billing'])}); key kept. Retry the kill switch.")
    KEY_FILE.unlink(missing_ok=True)
    st.event(None, f"RunPod key removed by {admin}")
    return {"key": _key_status(), "kill": res}


# --- kill switch + queue ------------------------------------------------------------------------------------

@router.post("/kill")
async def kill(admin: str = Depends(require_kb_admin)):
    st = store()
    st.kv_set("kill", True)                         # the worker applies it on its next tick
    n = st.cancel(None)
    st.event(None, f"kill switch pressed by {admin}")
    k = _key()
    if not k:
        return {"cancelled": n, "terminated": [], "still_billing": [], "foreign": [], "verified": True,
                "note": "No RunPod key saved, so nothing can be billing."}
    try:
        res = await asyncio.to_thread(_kill, RunPod(k))
    except RunPodError as e:
        raise HTTPException(502, f"Kill switch couldn't reach RunPod: {e}. Check the RunPod console.") from None
    st.event(None, f"kill switch: terminated {res['terminated']}, still billing {res['still_billing']}")
    return {"cancelled": n, **res, "verified": not res["still_billing"]}


@router.post("/pause")
async def pause(_admin: str = Depends(require_kb_admin)):
    store().kv_set("paused", True)
    return {"paused": True}


@router.post("/resume")
async def resume(_admin: str = Depends(require_kb_admin)):
    st = store()
    st.kv_set("paused", False)
    st.kv_set("kill", False)
    return {"paused": False}


@router.get("/jobs")
async def jobs(_admin: str = Depends(require_kb_admin)):
    return {"jobs": [_job_view(j) for j in store().jobs(100)]}


@router.get("/jobs/{jid}")
async def job(jid: str, _admin: str = Depends(require_kb_admin)):
    st = store()
    j = st.job(jid)
    if not j:
        raise HTTPException(404, "job not found")
    return {**_job_view(j), "chunks": st.chunks(jid), "flags": st.flags(jid), "events": st.events(jid, 80)}


@router.post("/jobs/{jid}/cancel")
async def cancel(jid: str, _admin: str = Depends(require_kb_admin)):
    if not store().cancel(jid):
        raise HTTPException(404, "job not found")
    return {"cancel_requested": True}


@router.post("/jobs/{jid}/retry")
async def retry(jid: str, _admin: str = Depends(require_kb_admin)):
    st = store()
    j = st.job(jid)
    if not j:
        raise HTTPException(404, "job not found")
    if j["status"] not in ("error", "cancelled"):
        raise HTTPException(409, f"Only failed or cancelled jobs can be retried (this one is {j['status']}).")
    st.retry(jid)
    return {"status": "queued"}


@router.get("/events")
async def events(_admin: str = Depends(require_kb_admin)):
    return {"events": store().events(None, 100)}
