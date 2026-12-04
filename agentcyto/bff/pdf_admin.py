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
import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

import r2

from admin_gate import require_kb_admin
from pdfworker.ocr import CLEANERS, outline as md_outline, stats as md_stats
from pdfworker.pods import PodManager, Timing
from pdfworker.runpod import RunPod, RunPodError
from pdfworker.store import TERMINAL, Store

PDFWORK = Path(os.environ.get("PDFWORK", "/pdfwork"))
PDF_DB = os.environ.get("PDF_DB") or str(PDFWORK / "pdfworker.db")
KEY_FILE = Path(os.environ.get("RUNPOD_KEY_FILE", "/pdf-secrets/runpod.key"))
KEY_RE = re.compile(r"^rpa_[A-Za-z0-9_]{20,200}$")
STALE_S = 120          # worker status older than this -> "worker offline"
UPLOAD_MAX = int(os.environ.get("PDF_UPLOAD_MAX_MB", "300")) * 1024 * 1024
MIN_FREE = 3 * 1024 ** 3                       # refuse uploads below 3 GB free (the box disk is shared)
NAME_RE = re.compile(r"^[\w\-. ()&,'+]{1,150}\.pdf$", re.I)
SKILL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}$")
UPLOAD_ID_RE = re.compile(r"^[0-9a-f]{32}$")

router = APIRouter(prefix="/api/pdf")
_store: Store | None = None
RESULT_LOCK = threading.Lock()    # read-modify-write of a job's result (archiver thread vs. KB ingest)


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
    j["result"] = r and {**{k: r.get(k) for k in ("pages", "markers", "headings", "flagged", "unrepaired", "spent_usd")},
                         "zip_ready": bool(r.get("r2_zip")), "archived_at": r.get("archived_at"),
                         **{k: r.get(k) for k in ("document_id", "kb_skill", "kb_file", "kb_title", "kb_cleaner",
                                                  "ingested_at")}}
    return j


def merge_result(jid: str, **fields) -> dict:
    """Merge fields into a job's result (and optionally set other columns via _cols)."""
    st = store()
    cols = fields.pop("_cols", {})
    with RESULT_LOCK:
        r = (st.job(jid) or {}).get("result") or {}
        r = {**r, **fields}
        st.update(jid, result=r, **cols)
    return r


# --- books: preview + text for "Add to Knowledge Base" (the ingest endpoint itself lives in app.py) ----------

def book_text(j: dict, cleaner: str = "generic") -> str:
    """The cleaned Markdown of a finished job. New jobs keep the raw merge (<stem>.raw.md); older ones only
    the generic-cleaned <stem>.md, which the textbook cleaner can still run over."""
    if cleaner not in CLEANERS:
        raise HTTPException(400, f"cleaner must be one of {', '.join(CLEANERS)}")
    if j["status"] not in ("ready", "ingested"):
        raise HTTPException(409, f"This book isn't finished yet ({j['status']}).")
    rdir = PDFWORK / j["id"] / "result"
    raw = rdir / f"{j['stem']}.raw.md"
    if raw.is_file():
        return CLEANERS[cleaner](raw.read_text(encoding="utf-8", errors="replace"))
    gen = rdir / f"{j['stem']}.md"
    if not gen.is_file():
        raise HTTPException(410, "This book's Markdown is no longer on the server.")
    t = gen.read_text(encoding="utf-8", errors="replace")
    return t if cleaner == "generic" else CLEANERS[cleaner](t)


def suggest_file(stem: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")[:120] or "book"
    return base + ".md"


@router.get("/jobs/{jid}/preview")
async def job_preview(jid: str, cleaner: str = "generic", _admin: str = Depends(require_kb_admin)):
    st = store()
    j = st.job(jid)
    if not j:
        raise HTTPException(404, "job not found")
    text = await asyncio.to_thread(book_text, j, cleaner)
    ol = md_outline(text)
    r = j.get("result") or {}
    return {"cleaner": cleaner, "cleaners": list(CLEANERS), "outline": ol,
            "stats": {**md_stats(text), "headings": sum(1 for _ in re.finditer(r"(?m)^#{1,6} ", text)),
                      "flagged": len(st.flags(jid)), "unrepaired": r.get("unrepaired")},
            "sample": text[:3000], "suggested_file": r.get("kb_file") or suggest_file(j["stem"]),
            "suggested_title": r.get("kb_title") or next((h["title"] for h in ol if h["level"] == 1),
                                                         j["stem"].replace("_", " ")),
            "skill": r.get("kb_skill") or j.get("skill"), "document_id": r.get("document_id")}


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
    st = store()
    j = st.job(jid)
    if not j or not st.cancel(jid):
        raise HTTPException(404, "job not found")
    if j["status"] in ("queued", "confirm"):           # no worker holds it: cancel right away
        st.update(jid, status="cancelled", stage_detail="cancelled", worker=None)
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


# --- uploads (chunked through the bff: nginx caps bodies at 1 MB; R2 CORS isn't ours to change) -------------

def _uploads() -> Path:
    d = PDFWORK / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


class UploadStart(BaseModel):
    file_name: str = Field(min_length=5, max_length=160)
    size: int = Field(gt=0)


@router.post("/uploads")
async def upload_start(body: UploadStart, _admin: str = Depends(require_kb_admin)):
    store()
    if not NAME_RE.match(body.file_name):
        raise HTTPException(400, "Use a .pdf file name with letters, digits, spaces and - _ . ( ) & , ' + only.")
    if body.size > UPLOAD_MAX:
        raise HTTPException(413, f"PDFs are limited to {UPLOAD_MAX // 1024 ** 2} MB.")
    if shutil.disk_usage(PDFWORK).free - body.size < MIN_FREE:
        raise HTTPException(507, "Not enough free disk on the server for this PDF right now.")
    uid = uuid.uuid4().hex
    (_uploads() / f"{uid}.part").write_bytes(b"")
    return {"upload_id": uid, "chunk_bytes": 512 * 1024}


@router.put("/uploads/{uid}")
async def upload_chunk(uid: str, request: Request, offset: int = 0, _admin: str = Depends(require_kb_admin)):
    if not UPLOAD_ID_RE.match(uid):
        raise HTTPException(400, "bad upload id")
    part = _uploads() / f"{uid}.part"
    if not part.exists():
        raise HTTPException(404, "Upload not found (start it again).")
    body = await request.body()
    size = part.stat().st_size
    if offset != size:
        raise HTTPException(409, f"Upload out of order (expected offset {size}).")
    if size == 0 and body[:5] != b"%PDF-":
        part.unlink(missing_ok=True)
        raise HTTPException(400, "That file isn't a PDF.")
    if size + len(body) > UPLOAD_MAX:
        part.unlink(missing_ok=True)
        raise HTTPException(413, f"PDFs are limited to {UPLOAD_MAX // 1024 ** 2} MB.")
    with part.open("ab") as f:
        f.write(body)
    return {"received": size + len(body)}


class JobCreate(BaseModel):
    upload_id: str
    file_name: str = Field(min_length=5, max_length=160)
    skill: str | None = Field(default=None, max_length=61)
    images: bool = True


@router.post("/jobs")
async def job_create(body: JobCreate, admin: str = Depends(require_kb_admin)):
    st = store()
    if not UPLOAD_ID_RE.match(body.upload_id) or not NAME_RE.match(body.file_name):
        raise HTTPException(400, "bad upload id or file name")
    if body.skill and not SKILL_RE.match(body.skill):
        raise HTTPException(400, "Skill names are lowercase letters, digits and dashes.")
    part = _uploads() / f"{body.upload_id}.part"
    if not part.exists() or part.stat().st_size < 5:
        raise HTTPException(404, "Upload not found or empty.")
    stem = Path(body.file_name).stem          # chandra names its output folder after the file stem
    jid = st.add_job(file_name=body.file_name, stem=stem, pdf_path="",
                     pages=0, skill=body.skill, options={"images": body.images}, est_usd=None, created_by=admin)
    dest = PDFWORK / jid / body.file_name
    dest.parent.mkdir(parents=True, exist_ok=True)
    part.replace(dest)
    st.update(jid, pdf_path=str(dest), status="queued", stage_detail="counting pages")
    st.event(jid, f"queued by {admin}: {body.file_name} ({dest.stat().st_size // 1024} KB)")
    return _job_view(st.job(jid))


@router.post("/jobs/{jid}/confirm")
async def job_confirm(jid: str, admin: str = Depends(require_kb_admin)):
    st = store()
    j = st.job(jid)
    if not j:
        raise HTTPException(404, "job not found")
    if j["status"] != "confirm":
        raise HTTPException(409, f"This job isn't waiting for confirmation ({j['status']}).")
    st.update(jid, options=json.dumps({**j["options"], "confirmed": True}), status="queued",
              stage_detail="confirmed")
    st.event(jid, f"confirmed by {admin} (est ${j['est_usd']})")
    return _job_view(st.job(jid))


@router.delete("/jobs/{jid}")
async def job_delete(jid: str, admin: str = Depends(require_kb_admin)):
    """Removes a finished/failed/cancelled job's local files and its R2 archive."""
    st = store()
    j = st.job(jid)
    if not j:
        raise HTTPException(404, "job not found")
    if j["status"] not in ("ready", "ingested", "error", "cancelled", "confirm"):
        raise HTTPException(409, "Cancel the job first.")
    r = j.get("result") or {}
    for key in (r.get("r2_zip"), r.get("r2_pdf")):
        if key and r2.configured():
            await asyncio.to_thread(_r2_delete, key)
    d = PDFWORK / jid
    if d.is_dir() and d.resolve().parent == PDFWORK.resolve():
        await asyncio.to_thread(shutil.rmtree, d, True)
    with st._c() as c:
        for t in ("pdf_chunks", "pdf_pages_flagged", "pdf_events"):
            c.execute(f"DELETE FROM {t} WHERE job_id=?", (jid,))
        c.execute("DELETE FROM pdf_jobs WHERE id=?", (jid,))
    st.event(None, f"job {jid} ({j['file_name']}) deleted by {admin}")
    return {"deleted": jid}


@router.get("/jobs/{jid}/zip")
async def job_zip(jid: str, _admin: str = Depends(require_kb_admin)):
    j = store().job(jid)
    key = ((j or {}).get("result") or {}).get("r2_zip")
    if not key:
        raise HTTPException(404, "The ZIP isn't ready yet.")
    name = f"{j['stem']}.zip"
    url = r2.presign("GET", key, expires=900,
                     query={"response-content-disposition": f'attachment; filename="{name}"'})
    return {"url": url, "expires_in": 900}


# --- archiver: ready jobs -> R2 (zip + original PDF), then drop bulky local files ---------------------------

def _r2_put(key: str, path: Path, content_type: str) -> None:
    url = r2.presign("PUT", key, expires=3600)
    with path.open("rb") as f:
        r = httpx.put(url, content=f, headers={"Content-Length": str(path.stat().st_size), "Content-Type": content_type},
                      timeout=httpx.Timeout(600, connect=30))
    if r.status_code >= 300:
        raise RuntimeError(f"R2 PUT {r.status_code}")


def _r2_delete(key: str) -> None:
    try:
        httpx.delete(r2.presign("DELETE", key, expires=300), timeout=60)
    except httpx.HTTPError:
        pass


def archive_once() -> int:
    if not (enabled() and r2.configured()):
        return 0
    st, n = store(), 0
    for j in st.jobs(200):
        r = j.get("result") or {}
        if j["status"] not in ("ready", "ingested") or r.get("r2_zip") or not r.get("zip"):
            continue
        z, pdf = Path(r["zip"]), Path(j["pdf_path"] or "")
        base = f"{r2.PREFIX}{j['id']}/"
        try:
            _r2_put(base + z.name, z, "application/zip")
            if pdf.is_file():
                _r2_put(base + pdf.name, pdf, "application/pdf")
        except Exception as e:  # noqa: BLE001 - retried next round
            st.event(j["id"], f"archive to R2 failed: {type(e).__name__}: {e}")
            continue
        jd = PDFWORK / j["id"]
        for sub in ("out", "repair"):
            shutil.rmtree(jd / sub, ignore_errors=True)
        z.unlink(missing_ok=True)
        if pdf.is_file():
            pdf.unlink()
        merge_result(j["id"], r2_zip=base + z.name, r2_pdf=base + pdf.name if pdf.name else None,
                     archived_at=time.time())
        st.event(j["id"], "archived to R2 (zip + original PDF); local OCR files removed")
        n += 1
    return n


async def archiver_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(archive_once)
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(60)
