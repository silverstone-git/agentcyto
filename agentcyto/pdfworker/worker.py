"""The OCR worker loop: claim a job, make sure one pod serves, OCR chunk by chunk under the monitor, audit,
repair, merge, clean, and terminate the pod (verified) once the queue is empty.

One shared pod for all queued books (each new pod re-downloads the 10.6 GB model, ~6 min). Auto actions from the
monitor are applied here; everything else is surfaced in the status snapshot (kv `status`) for the admin UI.
"""
from __future__ import annotations

import json
import shutil
import os
import socket
import threading
import time
import zipfile
from dataclasses import dataclass
from typing import Callable
from pathlib import Path

from . import ocr
from .monitor import Monitor, Settings, read_metrics
from .pods import GPUS, Pod, PodFailed, PodManager, PodStopped, Timing
from .runpod import RunPod, RunPodError
from .store import Store


@dataclass
class Config:
    work_dir: Path
    chunk: int = ocr.CHUNK
    batch: int = ocr.CHUNK           # whole chunk at once: never let the server queue drain
    workers: int = 64
    poll_s: float = 10
    account_every_s: float = 30
    idle_terminate_s: float = 600
    gpu_pref: str | None = None
    timing: Timing | None = None
    settings: Settings | None = None
    once: bool = False               # exit when the queue is empty (CLI / tests) instead of waiting for jobs
    gpus: list[dict] | None = None   # override the GPU table (tests)
    key_loader: Callable[[], str] | None = None   # re-read every tick: no key -> idle; a new key -> new client
    max_pages: int = 2000            # per PDF
    confirm_usd: float = 10.0        # estimates above these wait for an admin's confirmation (options.confirmed)
    confirm_hours: float = 10.0


def estimate(pages: int, gpu_pps: float = 0.28, usd_per_hr: float = 0.72) -> dict:
    hours = pages / gpu_pps / 3600
    return {"hours": round(hours, 2), "usd": round(hours * usd_per_hr + 0.10, 2)}


class Worker:
    def __init__(self, store: Store, rp: RunPod | None, cfg: Config, log=None):
        self.store, self.rp, self.cfg = store, rp, cfg
        self.name = f"{socket.gethostname()}-{os.getpid()}"
        self._log = log or (lambda m: print(time.strftime("%H:%M:%S"), m, flush=True))
        self.pm = PodManager(rp, timing=cfg.timing, log=self.log, gpus=cfg.gpus)
        self.mon = Monitor(cfg.settings)
        self.pod: Pod | None = None
        self.terminated = self.pm.still_billing      # shared: terminated but still listed
        self.account: dict | None = None
        self._acct_at = 0.0
        self.paused = False
        self.job_id: str | None = None
        self.images_off = False
        self._key = rp._key if rp else ""

    def log(self, msg: str) -> None:
        self._log(msg)
        try:
            self.store.event(self.job_id, msg)
        except Exception:  # noqa: BLE001
            pass

    # --- account + spend bookkeeping -------------------------------------------------------------------------
    def refresh_account(self, force: bool = False) -> dict | None:
        if not force and time.time() - self._acct_at < self.cfg.account_every_s:
            return self.account
        try:
            self.account = self.rp.account()
            self._acct_at = time.time()
            day = time.strftime("%Y-%m-%d")
            d = self.store.kv_get("day", {})
            if d.get("day") != day or self.account["balance"] > d.get("last", 0) + 0.5:   # new day or a top-up
                d = {"day": day, "start": self.account["balance"], "topups": 0.0, "last": self.account["balance"]}
            d["last"] = self.account["balance"]
            self.store.kv_set("day", d)
            # pods we terminated that are finally gone
            listed = {p["id"] for p in self.account["pods"]}
            for pid in list(self.terminated):
                if pid not in listed:
                    self.terminated.discard(pid)
        except RunPodError as e:
            self.log(f"account check failed: {e}")
        return self.account

    def spent_today(self) -> float:
        d = self.store.kv_get("day", {})
        return max(0.0, d.get("start", 0) - d.get("last", 0))

    # --- pod ----------------------------------------------------------------------------------------------------
    def ensure_pod(self) -> Pod:
        if self.pod and self.pod.api:
            return self.pod
        self.pod = self.pm.start(self.cfg.gpu_pref, should_stop=self._stop_requested)
        self.store.put_pod(self.pod, "ready")
        return self.pod

    def _stop_requested(self) -> bool:
        """Kill switch, pause or a cancelled job: checked while a pod boots, so nothing new gets deployed."""
        return bool(self.store.kv_get("kill") or self.store.kv_get("paused")
                    or (self.job_id and self.store.cancelled(self.job_id)))

    def drop_pod(self, why: str) -> None:
        if not self.pod:
            return
        pid = self.pod.id
        self.log(f"terminating pod {pid}: {why}")
        ok = self.pm.terminate_verified(pid)
        self.store.pod_gone(pid, ok)
        self.pod = None

    def retry_still_billing(self) -> None:
        for pid in list(self.terminated):
            if self.pm.terminate_verified(pid):
                self.store.pod_gone(pid, True)

    # --- status snapshot for the UI -------------------------------------------------------------------------------
    def snapshot(self, *, chunk_running: bool, job: dict | None) -> dict:
        acct = self.refresh_account()
        our = {self.pod.id} if self.pod else set()
        pod = None
        if self.pod:
            pod = {"id": self.pod.id, "gpu": self.pod.gpu, "api": self.pod.api, "pps": self.pod.pps,
                   "seqs": self.pod.seqs, "cost_per_hr": self.pod.cost_per_hr}
        spent_job = 0.0
        if job:
            start_bal = self.store.kv_get(f"job_start_balance:{job['id']}")
            if start_bal is not None and acct:
                spent_job = max(0.0, start_bal - acct["balance"])
        st = self.mon.evaluate(account=acct, our_pod_ids=our, terminated_ids=self.terminated, pod=pod,
                               chunk_running=chunk_running, remaining_pages=self.store.remaining_pages(),
                               spent_today=self.spent_today(), spent_job=spent_job,
                               pages_done_job=(job or {}).get("pages_done", 0))
        st.update({"pod": pod, "job": job and {"id": job["id"], "file": job["file_name"], "pages": job["pages"]},
                   "spent_today": round(self.spent_today(), 4), "spent_job": round(spent_job, 4), "paused": self.paused,
                   "images_off": self.images_off,
                   "other_pods": [{"id": p["id"], "name": p.get("name"), "costPerHr": p.get("costPerHr")}
                                  for p in (acct or {}).get("pods", []) if p["id"] not in our]})
        self.store.kv_set("status", st)
        if job:
            self.store.update(job["id"], spent_usd=round(spent_job, 4))
        return st

    # --- main loop -----------------------------------------------------------------------------------------------
    def _reconcile(self) -> None:
        active = {p["pod_id"] for p in self.store.pods(active_only=True)}
        try:
            for pid in self.pm.reconcile(set()):          # a fresh worker owns no pod: every one of ours is an orphan
                self.store.pod_gone(pid, True)
        except RunPodError as e:
            self.log(f"reconcile failed: {e}")
        for pid in active:
            self.store.pod_gone(pid, True)

    def _key_ready(self) -> bool:
        """Picks up a key saved/replaced/removed in the admin page. Without a key nothing can bill: idle."""
        if not self.cfg.key_loader:
            return self.rp is not None
        k = self.cfg.key_loader()
        if k != self._key:
            if self.pod:
                self.drop_pod("RunPod key changed")
            self._key = k
            self.rp = RunPod(k) if k else None
            self.pm.rp = self.rp
            self.account, self._acct_at = None, 0.0
            self.log("RunPod key " + ("loaded" if k else "removed"))
            if k:
                self._reconcile()
        if not self.rp:
            self.store.kv_set("status", {"no_key": True, "warnings": [], "at": time.time(), "paused": self.paused})
        return self.rp is not None

    def run(self) -> None:
        if self._key_ready():
            self._reconcile()
        idle_since = None
        while True:
            if not self._key_ready():
                if self.cfg.once:
                    return
                time.sleep(self.cfg.poll_s)
                continue
            if self.store.kv_get("kill"):
                self.kill_switch()
                self.store.kv_set("kill", False)
            self.paused = bool(self.store.kv_get("paused"))
            job = None if self.paused else self.store.claim(self.name)
            if not job:
                if self.pod:
                    idle_since = idle_since or time.time()
                    self.mon.note_idle(True)
                    self.snapshot(chunk_running=False, job=None)
                    if time.time() - idle_since > self.cfg.idle_terminate_s or self.cfg.once:
                        self.drop_pod("queue empty")
                else:
                    self.snapshot(chunk_running=False, job=None)
                self.retry_still_billing()
                if self.cfg.once and (self.paused or not self.store.pending()):
                    for _ in range(3):
                        if not self.terminated:
                            break
                        self.retry_still_billing()
                    self.snapshot(chunk_running=False, job=None)
                    return
                time.sleep(self.cfg.poll_s)
                continue
            job = self.prepare(job)
            if not job:
                continue
            idle_since = None
            self.mon.note_idle(False)
            self.job_id = job["id"]
            try:
                self.process(job)
            except PodStopped as e:
                self.log(f"job {job['id']}: GPU start stopped ({e})")
                if self.store.cancelled(job["id"]) or self.store.kv_get("kill"):
                    self.store.update(job["id"], status="cancelled", stage_detail="cancelled")
                elif self.store.kv_get("paused"):
                    self.store.update(job["id"], status="queued", worker=None, stage_detail="paused")
                else:
                    self.store.update(job["id"], status="error", error=f"GPU pod stopped: {e}"[:500])
            except Exception as e:  # noqa: BLE001 - a job error must never leave a pod billing
                self.log(f"job {job['id']} failed: {type(e).__name__}: {e}")
                self.store.update(job["id"], status="error", error=f"{type(e).__name__}: {e}"[:500])
            finally:
                self.job_id = None
                if self.paused and self.pod:
                    self.drop_pod("queue paused")

    def kill_switch(self) -> dict:
        self.store.cancel(None)
        if self.pod:
            self.drop_pod("kill switch")
        res = self.pm.kill_all()
        self.log(f"kill switch: {res}")
        self.refresh_account(force=True)
        return res

    # --- one job ---------------------------------------------------------------------------------------------------
    def prepare(self, job: dict) -> dict | None:
        """Before any GPU: count pages of an uploaded PDF (only this container parses PDFs), price it, and hold
        big jobs for the admin's confirmation. Returns the job to run, or None (held / rejected)."""
        jid, pdf = job["id"], Path(job["pdf_path"])
        if not job["pages"]:
            try:
                if pdf.read_bytes()[:5] != b"%PDF-":
                    raise ValueError("not a PDF")
                pages = ocr.page_count(pdf)
            except Exception as e:  # noqa: BLE001 - a broken upload is the admin's to fix, not a crash
                self.store.update(jid, status="error", error=f"Couldn't read the PDF: {type(e).__name__}: {e}"[:300])
                return None
            if pages > self.cfg.max_pages:
                self.store.update(jid, status="error", pages=pages,
                                  error=f"{pages} pages: the limit is {self.cfg.max_pages} per file (split the PDF).")
                return None
            gpu = (self.cfg.gpus or GPUS)[0]
            est = estimate(pages, gpu["pps"], 0.72)
            self.store.update(jid, pages=pages, est_usd=est["usd"])
            job = self.store.job(jid)
        est = estimate(job["pages"], (self.cfg.gpus or GPUS)[0]["pps"], 0.72)
        if not job["options"].get("confirmed") and (est["usd"] > self.cfg.confirm_usd or est["hours"] > self.cfg.confirm_hours):
            self.store.update(jid, status="confirm", worker=None,
                              stage_detail=f"needs confirmation: about ${est['usd']} / {est['hours']} h")
            self.log(f"job {jid} held for confirmation (${est['usd']}, {est['hours']} h)")
            return None
        return job

    def process(self, job: dict) -> None:
        jid, pdf = job["id"], Path(job["pdf_path"])
        out = self.cfg.work_dir / jid / "out"
        stem, pages = job["stem"], job["pages"]
        opts = job["options"]
        chunk = int(opts.get("chunk") or self.cfg.chunk)        # fixed per job once started (output identity)
        images = opts.get("images", True)
        self.images_off = not images
        self.refresh_account(force=True)
        if self.store.kv_get(f"job_start_balance:{jid}") is None and self.account:
            self.store.kv_set(f"job_start_balance:{jid}", self.account["balance"])
        self.store.update(jid, status="starting", stage_detail="starting GPU")
        self.ensure_pod()
        done_pages = sum(e - s + 1 for s, e in ocr.chunk_ranges(pages, chunk) if ocr.chunk_md(out, stem, s, e).exists())
        self.store.update(jid, status="ocr", pages_done=done_pages, stage_detail=f"OCR {done_pages}/{pages}")

        for s, e in ocr.chunk_ranges(pages, chunk):
            md = ocr.chunk_md(out, stem, s, e)
            attempts = 0
            while not md.exists():
                if self.store.cancelled(jid):
                    self.store.update(jid, status="cancelled", stage_detail="cancelled")
                    return
                if self.paused or self.store.kv_get("paused"):
                    self.paused = True
                    self.store.update(jid, status="queued", worker=None, stage_detail="paused")
                    return
                attempts += 1
                if attempts > 3:
                    raise RuntimeError(f"chunk p{s:04d}-{e:04d} failed 3 times")
                rc, secs = self.run_chunk(job, pdf, out, s, e, done_pages, images)
                self.store.set_chunk(jid, s, e, "done" if md.exists() else "failed", rc=rc, seconds=secs, attempt=True)
                if rc in (5, 6):            # pod replaced / endpoint lost: don't count against the chunk
                    attempts -= 1
            done_pages = sum(e2 - s2 + 1 for s2, e2 in ocr.chunk_ranges(pages, chunk)
                             if ocr.chunk_md(out, stem, s2, e2).exists())
            self.mon.note_pages(done_pages)
            self.store.update(jid, pages_done=done_pages, stage_detail=f"OCR {done_pages}/{pages}")
            st = self.snapshot(chunk_running=False, job=self.store.job(jid))
            if self._pause_requested(st):
                self.store.kv_set("paused", True)

        # audit -> re-run broken chunks -> repair pages
        self.store.update(jid, status="audit", stage_detail="audit")
        issues = []
        for s, e in ocr.chunk_ranges(pages, chunk):
            md = ocr.chunk_md(out, stem, s, e)
            iss = ocr.audit_chunk(md, s, e)
            if any(i.kind in ("MISSING", "MARKERS") for i in iss):
                self.log(f"chunk p{s:04d}-{e:04d} incomplete ({iss[0].detail}); re-running it")
                if md.exists():
                    md.replace(md.with_suffix(".md.incomplete"))
                self.run_chunk(job, pdf, out, s, e, done_pages, images)
                iss = ocr.audit_chunk(md, s, e)
            issues += iss
        bad_pages = sorted({i.page for i in issues if i.page is not None and i.kind in ("TINY", "HUGE", "REPEAT", "LOOP")})
        for i in issues:
            self.store.flag(jid, i.page if i.page is not None else -1, i.kind, i.detail)
        if bad_pages:
            self.store.update(jid, status="repair", stage_detail=f"repair {len(bad_pages)} page(s)")
            self.ensure_pod()
            for pg in bad_pages:
                if self.store.cancelled(jid):
                    break
                status, why = ocr.repair_page(pdf, out, self.cfg.work_dir / jid / "repair", self.pod.api, pg,
                                              chunk=chunk, pages=pages)
                kinds = [i.kind for i in issues if i.page == pg]
                action = "repaired" if status == "OK" else ("accepted" if kinds == ["TINY"] else "rejected")
                for k in kinds:
                    self.store.flag(jid, pg, k, why, action)
                self.log(f"repair page {pg}: {status} ({why})")

        self.store.update(jid, status="merge", stage_detail="merge")
        res = ocr.merge(out, stem, pages, chunk)
        merged = Path(res["path"])
        cleaned = ocr.clean_for_kb(merged.read_text(encoding="utf-8"))
        rdir = self.cfg.work_dir / jid / "result"
        rdir.mkdir(parents=True, exist_ok=True)
        (rdir / f"{stem}.md").write_text(cleaned, encoding="utf-8")
        shutil.copyfile(merged, rdir / f"{stem}.raw.md")    # kept after archiving: re-clean for the KB (G3)
        outline = ocr.outline(cleaned)
        (rdir / "outline.json").write_text(json.dumps(outline, ensure_ascii=False, indent=1), encoding="utf-8")
        flags = self.store.flags(jid)
        (rdir / "audit.json").write_text(json.dumps(flags, indent=1), encoding="utf-8")
        zpath = rdir / f"{stem}.zip"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for f in merged.parent.iterdir():
                z.write(f, f"merged/{f.name}")
            for name in (f"{stem}.md", "outline.json", "audit.json"):
                z.write(rdir / name, f"kb/{name}" if name.endswith(".md") else name)
        self.refresh_account(force=True)
        st = self.snapshot(chunk_running=False, job=self.store.job(jid))
        unrepaired = [f for f in flags if f.get("action") == "rejected"]
        result = {**res, "cleaned": str(rdir / f"{stem}.md"), "zip": str(zpath), "headings": len(outline),
                  "flagged": len(flags), "unrepaired": len(unrepaired), "spent_usd": st.get("spent_job")}
        self.store.update(jid, status="ready", stage_detail=f"ready ({res['pages']}/{pages} pages)", result=result)
        self.log(f"job {jid} ready: {res['pages']}/{pages} pages, {res['markers']} markers, "
                 f"{len(flags)} flagged, {len(unrepaired)} unrepaired")

    def _pause_requested(self, st: dict) -> bool:
        return any(w["code"] in ("DAILY_CAP", "LOW_BALANCE") and w["auto"] for w in st["warnings"])

    def run_chunk(self, job: dict, pdf: Path, out: Path, s: int, e: int, done_before: int, images: bool) -> tuple[int, float]:
        """Runs one chunk in a thread while sampling metrics + the account; applies auto actions.
        rc: chandra's, 3 = watchdog, 4 = cancelled, 5 = client hang (killed), 6 = endpoint lost (pod replaced)."""
        jid = job["id"]
        self.ensure_pod()
        stop = threading.Event()
        res = {}
        why = {"rc": None}

        def target():
            res["rc"] = ocr.run_chandra(pdf, out / f"p{s:04d}-{e:04d}", self.pod.api, s, e, batch=min(self.cfg.batch, e - s + 1),
                                        workers=self.cfg.workers, images=images and not self.images_off,
                                        should_stop=stop.is_set)

        t0 = time.time()
        base = read_metrics(self.pod.api) or {}
        th = threading.Thread(target=target, daemon=True)
        th.start()
        self.log(f"chunk p{s:04d}-{e:04d} ({e - s + 1} pages) on {self.pod.gpu}")
        n, sending = e - s + 1, False
        while th.is_alive():
            th.join(self.cfg.poll_s)
            m = read_metrics(self.pod.api)
            self.mon.note_metrics(m)
            in_chunk = 0
            if m:
                in_chunk = int(m.get("vllm:request_success_total", 0) - base.get("vllm:request_success_total", 0))
                sending = sending or m.get("vllm:prompt_tokens_total", 0) > base.get("vllm:prompt_tokens_total", 0)
                self.mon.note_pages(done_before + min(max(in_chunk, 0), n))
            # Only judge "hung" while pages are actually in flight: chandra renders every page image before the
            # first request and post-processes after the last one, and neither moves the server's counters.
            st = self.snapshot(chunk_running=sending and in_chunk < n, job=self.store.job(jid))
            codes = {w["code"] for w in st["warnings"] if w["auto"]}
            if self.store.cancelled(jid):
                stop.set()
            elif "CLIENT_HANG" in codes and why["rc"] is None:
                self.log("client hang detected: killing the chunk to retry it")
                why["rc"] = 5
                stop.set()
            elif "ENDPOINT_DOWN" in codes and why["rc"] is None:
                self.log("pod endpoint lost: killing the chunk, replacing the pod")
                why["rc"] = 6
                stop.set()
            if "STILL_BILLING" in codes:
                self.retry_still_billing()
        th.join()
        rc = why["rc"] or res.get("rc", 1)
        if rc == 6:
            self.mon.endpoint_fail_since = None
            self.drop_pod("endpoint lost")
        elif rc == 5:
            self.mon.metrics.clear()
        return rc, round(time.time() - t0, 1)
