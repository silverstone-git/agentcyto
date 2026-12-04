"""PDF -> Markdown worker (Chandra OCR on RunPod).

  python -m pdfworker enqueue book.pdf [--skill physics] [--no-images]
  python -m pdfworker run [--once]            # the worker loop (--once: exit when the queue is empty)
  python -m pdfworker status                  # live balance/spend, warnings, jobs
  python -m pdfworker kill                    # kill switch: cancel jobs, terminate our pods, verify
  python -m pdfworker pause | resume

Env: PDFWORK (work dir, default ./pdfwork), PDF_DB (default $PDFWORK/pdfworker.db), RUNPOD_API_KEY or
RUNPOD_KEY_FILE (a file containing an rpa_... key), RUNPOD_API (default https://api.runpod.io; tests point it at
the fake). PDF_TIMING=fast shortens pod polling for local tests.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from . import ocr
from .monitor import Settings
from .pods import GPUS, PodManager, Timing
from .runpod import RunPod
from .store import Store
from .worker import Config, Worker, estimate


def _key() -> str:
    k = os.environ.get("RUNPOD_API_KEY", "")
    f = Path(os.environ.get("RUNPOD_KEY_FILE") or "/nonexistent")
    if not k and f.is_file():
        m = re.search(r"rpa_[A-Za-z0-9_]+", f.read_text(encoding="utf-8"))
        k = m.group(0) if m else ""
    return k


def _env():
    work = Path(os.environ.get("PDFWORK", "pdfwork")).resolve()
    work.mkdir(parents=True, exist_ok=True)
    store = Store(os.environ.get("PDF_DB", str(work / "pdfworker.db")))
    return work, store


def _timing() -> Timing | None:
    if os.environ.get("PDF_TIMING") == "fast":
        return Timing(poll_s=1, no_container_s=20, hard_ready_s=60, verify_s=20, verify_poll_s=1)
    return None


def main() -> int:
    ap = argparse.ArgumentParser(prog="pdfworker")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("enqueue")
    e.add_argument("pdf", type=Path)
    e.add_argument("--skill")
    e.add_argument("--no-images", action="store_true")
    e.add_argument("--chunk", type=int, default=ocr.CHUNK, help="pages per chunk (fixed for the job once started)")
    r = sub.add_parser("run")
    r.add_argument("--once", action="store_true")
    r.add_argument("--gpu", help="preferred GPU type id")
    r.add_argument("--poll", type=float, default=10)
    r.add_argument("--idle", type=float, default=600, help="terminate an idle pod after this many seconds")
    r.add_argument("--daily-cap", type=float, default=15.0)
    r.add_argument("--confirm-usd", type=float, default=10.0, help="hold jobs estimated above this for confirmation")
    r.add_argument("--max-pages", type=int, default=2000)
    sub.add_parser("status")
    sub.add_parser("kill")
    sub.add_parser("pause")
    sub.add_parser("resume")
    a = ap.parse_args()
    work, store = _env()

    if a.cmd == "enqueue":
        if a.pdf.read_bytes()[:5] != b"%PDF-":
            sys.exit("not a PDF")
        pages = ocr.page_count(a.pdf)
        est = estimate(pages, GPUS[0]["pps"], 0.72)
        jid = store.add_job(file_name=a.pdf.name, stem=a.pdf.stem, pdf_path="", pages=pages, skill=a.skill,
                            options={"images": not a.no_images, "chunk": a.chunk}, est_usd=est["usd"])
        dest = work / jid / a.pdf.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(a.pdf, dest)
        store.update(jid, pdf_path=str(dest))
        print(f"queued {jid}: {a.pdf.name}, {pages} pages, est. {est['hours']} h / ${est['usd']} on {GPUS[0]['id']}")
        return 0
    if a.cmd in ("pause", "resume"):
        store.kv_set("paused", a.cmd == "pause")
        print(a.cmd + "d")
        return 0
    if a.cmd == "status":
        st = store.kv_get("status", {})
        bal, rate = st.get("balance"), st.get("spend_per_hr")
        print(f"balance ${bal if bal is not None else '?'}  spend ${rate if rate is not None else '?'}/h  "
              f"pps {st.get('pps') and round(st['pps'], 3)}  eta {st.get('eta_min') and round(st['eta_min'])} min  "
              f"today ${st.get('spent_today')}  paused={st.get('paused')}")
        if st.get("pod"):
            print(f"pod {st['pod']['id']} {st['pod']['gpu']} ${st['pod']['cost_per_hr']}/h {st['pod']['api']}")
        for w in st.get("warnings", []):
            print(f"  [{w['level']}] {w['code']}: {w['message']}  -> {w['action_label']}{' (auto)' if w['auto'] else ''}")
        for j in store.jobs(20):
            print(f"{j['id']} {j['status']:10s} {j['pages_done']}/{j['pages']} {j['file_name']}  {j['stage_detail'] or ''}"
                  f"{'  ERROR ' + j['error'] if j['error'] else ''}")
        return 0
    if a.cmd == "kill":
        rp = RunPod(_key())
        store.kv_set("kill", True)          # a running worker applies it on its next tick
        res = PodManager(rp, timing=_timing()).kill_all()
        store.cancel(None)
        acct = rp.account()
        print(json.dumps({**res, "spend_per_hr": acct["spend_per_hr"], "balance": acct["balance"]}))
        return 0 if not res["still_billing"] else 2
    cfg = Config(work_dir=work, poll_s=a.poll, idle_terminate_s=a.idle, gpu_pref=a.gpu, timing=_timing(),
                 settings=Settings(daily_cap_usd=a.daily_cap), once=a.once, key_loader=_key,
                 confirm_usd=a.confirm_usd, max_pages=a.max_pages)
    w = Worker(store, None, cfg)
    try:
        w.run()
    except KeyboardInterrupt:
        pass
    finally:
        if w.pod:
            w.drop_pod("worker exiting")
    return 0


if __name__ == "__main__":
    sys.exit(main())
