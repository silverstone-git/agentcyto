"""End-to-end self-test of the PDF pipeline against fake RunPod + fake vLLM ($0, ~3-5 min).

  python -m pdfworker.selftest --pdf test.pdf --chunks-json <stem>_chunks.json [--only faults,money,kill,endpoint]

Scenarios (each from a real incident):
  faults    SUPPLY_CONSTRAINT on GPU 1, Error 804 on GPU 2 -> pod on GPU 3; a foreign pod billing (flagged, never
            touched); terminate ignored once (verified retry); a looping page (anti-loop repair), an empty page
            (accepted as blank), a hung request (client-hang watchdog kills + retries the chunk); 3 chunks; merge.
  money     low balance -> auto pause after the chunk, pod terminated, job left resumable.
  kill      kill switch mid-run -> job cancelled, every pod of ours gone (verified), foreign pod untouched.
  endpoint  the pod's port stops answering mid-chunk -> pod replaced, job resumes and finishes.
  throughput pages/s far below the GPU's norm: QUEUE_STARVED (client) vs LOW_THROUGHPUT (heavy pages).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from .monitor import Settings
from .pods import Timing
from .runpod import RunPod
from .store import Store
from .worker import Config, Worker
from . import ocr

PY = sys.executable
V_PORT, R_PORT = 8031, 8032


def http(method: str, url: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"{}")


def wait_port(url: str, secs: float = 120) -> None:
    t0 = time.time()
    while time.time() - t0 < secs:
        try:
            http("GET", url)
            return
        except Exception:  # noqa: BLE001
            time.sleep(1)
    raise SystemExit(f"{url} never came up")


class Fakes:
    def __init__(self, a, vllm_args: list[str], runpod_args: list[str], logdir: Path):
        self.procs = []
        lv = open(logdir / "vllm.log", "w")
        lr = open(logdir / "runpod.log", "w")
        self.procs.append(subprocess.Popen([PY, "-m", "pdfworker.fakes.fake_vllm", "--pdf", a.pdf, "--chunks-json", *a.chunks_json,
                                            "--port", str(V_PORT), "--seqs", "8", "--secs-per-page", "0.15", *vllm_args],
                                           stdout=lv, stderr=subprocess.STDOUT))
        self.procs.append(subprocess.Popen([PY, "-m", "pdfworker.fakes.fake_runpod", "--port", str(R_PORT),
                                            "--vllm", f"http://127.0.0.1:{V_PORT}", "--startup", "1", "--ready", "1",
                                            *runpod_args], stdout=lr, stderr=subprocess.STDOUT))
        wait_port(f"http://127.0.0.1:{V_PORT}/_state")
        wait_port(f"http://127.0.0.1:{R_PORT}/_state")

    def close(self):
        for p in self.procs:
            p.kill()
            p.wait()


def make_worker(work: Path, chunk: int, settings: Settings, workers: int = 16, gpus=None) -> tuple[Worker, Store]:
    store = Store(work / "db.sqlite")
    rp = RunPod("rpa_FAKEKEY", api=f"http://127.0.0.1:{R_PORT}")
    cfg = Config(work_dir=work, chunk=chunk, batch=chunk, workers=workers, gpus=gpus, poll_s=1, account_every_s=1, idle_terminate_s=2,
                 timing=Timing(poll_s=0.5, no_container_s=15, hard_ready_s=40, verify_s=20, verify_poll_s=0.5, resend_s=3),
                 settings=settings, once=True)
    return Worker(store, rp, cfg, log=lambda m: print("   ", time.strftime("%H:%M:%S"), m, flush=True)), store


def enqueue(store: Store, work: Path, pdf: str, chunk: int) -> str:
    pages = ocr.page_count(Path(pdf))
    jid = store.add_job(file_name=Path(pdf).name, stem=Path(pdf).stem, pdf_path="", pages=pages, skill="test",
                        options={"images": True, "chunk": chunk}, est_usd=0.01)
    dest = work / jid / Path(pdf).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(pdf, dest)
    store.update(jid, pdf_path=str(dest))
    return jid


class Check:
    def __init__(self, name):
        self.name, self.fails = name, []

    def __call__(self, ok: bool, what: str):
        print(f"  {'PASS' if ok else 'FAIL'}  {what}", flush=True)
        if not ok:
            self.fails.append(what)


def warnings_seen(store: Store) -> set[str]:
    return {e["msg"].split(":")[0] for e in store.events(limit=2000)} | set(store.kv_get("seen_codes", []))


def track_codes(w: Worker):
    """Record every warning code any snapshot produced (the UI only shows the latest)."""
    orig = w.snapshot
    seen = set()

    def snap(**kw):
        st = orig(**kw)
        seen.update(x["code"] for x in st["warnings"])
        w.store.kv_set("seen_codes", sorted(seen))
        return st
    w.snapshot = snap
    return seen


def scenario_faults(a, base: Path) -> Check:
    c = Check("faults")
    work = base / "faults"
    work.mkdir()
    fk = Fakes(a, ["--loop-pages", "3", "--empty-pages", "12", "--hang-pages", "20"],
               ["--supply-fail", "NVIDIA RTX PRO 4500 Blackwell", "--fatal-gpu", "NVIDIA A100-SXM4-80GB",
                "--foreign", "someones-notebook:0.44", "--sticky-terminate", "1", "--speed", "120", "--balance", "25"], work)
    try:
        w, store = make_worker(work, 12, Settings(warmup_s=3, hang_s=6, idle_s=2, endpoint_fail_s=5))
        seen = track_codes(w)
        jid = enqueue(store, work, a.pdf, 12)
        w.run()
        j = store.job(jid)
        st = http("GET", f"http://127.0.0.1:{R_PORT}/_state")
        flags = {(f["page"], f["kind"]): f["action"] for f in store.flags(jid)}
        evs = " | ".join(e["msg"] for e in store.events(limit=2000))
        c(j["status"] == "ready", f"job ready (status={j['status']}, error={j['error']})")
        r = j["result"] or {}
        c(r.get("pages") == j["pages"] and r.get("markers") == j["pages"], f"merged {r.get('pages')}/{j['pages']} pages, {r.get('markers')} markers")
        c(st["deploys"][:3] == ["NVIDIA RTX PRO 4500 Blackwell", "NVIDIA A100-SXM4-80GB",
                                "NVIDIA RTX PRO 6000 Blackwell Server Edition"], f"GPU fallback order {st['deploys']}")
        c("fatal" in evs and "Error 804" in evs, "Error 804 detected -> next GPU")
        c(flags.get((3, "LOOP")) == "repaired", f"loop page repaired ({flags.get((3, 'LOOP'))})")
        c(flags.get((12, "TINY")) == "accepted", f"empty page accepted as blank ({flags.get((12, 'TINY'))})")
        c("client hang detected" in evs, "client hang -> chunk killed and retried")
        c("FOREIGN_SPEND" in seen, "foreign pod flagged")
        c([p["name"] for p in st["pods"]] == ["someones-notebook"], f"only the foreign pod is left {[p['name'] for p in st['pods']]}")
        c("(verified)" in evs, "terminate verified (after an ignored terminate)")
        c(j["spent_usd"] > 0, f"spend tracked (${j['spent_usd']})")
        md = Path(r.get("cleaned", "/nonexistent"))
        c(md.exists() and "Psychology" in md.read_text(encoding="utf-8"), "cleaned KB markdown written")
        c(Path(r.get("zip", "/nonexistent")).exists(), "zip written")
    finally:
        fk.close()
    return c


def scenario_money(a, base: Path) -> Check:
    c = Check("money")
    work = base / "money"
    work.mkdir()
    fk = Fakes(a, ["--secs-per-page", "0.15"], ["--speed", "3000", "--balance", "1.5"], work)
    try:
        w, store = make_worker(work, 10, Settings(warmup_s=2, low_balance_usd=1.2, idle_s=2))
        seen = track_codes(w)
        jid = enqueue(store, work, a.pdf, 10)
        w.run()
        j = store.job(jid)
        st = http("GET", f"http://127.0.0.1:{R_PORT}/_state")
        c("LOW_BALANCE" in seen, f"low balance flagged (seen {sorted(seen)})")
        c(bool(store.kv_get("paused")), "queue paused automatically")
        c(j["status"] in ("queued", "claimed") and j["pages_done"] < j["pages"], f"job left resumable ({j['status']}, {j['pages_done']}/{j['pages']})")
        c(not st["pods"], f"no pod billing after the pause ({len(st['pods'])} pods)")
    finally:
        fk.close()
    return c


def scenario_kill(a, base: Path) -> Check:
    c = Check("kill")
    work = base / "kill"
    work.mkdir()
    fk = Fakes(a, ["--secs-per-page", "0.6"], ["--foreign", "other-project:0.30", "--speed", "60"], work)
    try:
        w, store = make_worker(work, 10, Settings(warmup_s=2, idle_s=2))
        jid = enqueue(store, work, a.pdf, 10)
        th = threading.Thread(target=w.run, daemon=True)
        th.start()
        t0 = time.time()
        while store.job(jid)["status"] != "ocr" and time.time() - t0 < 60:
            time.sleep(0.5)
        time.sleep(3)
        store.kv_set("kill", True)
        store.cancel(None)
        th.join(120)
        j = store.job(jid)
        st = http("GET", f"http://127.0.0.1:{R_PORT}/_state")
        c(j["status"] == "cancelled", f"job cancelled ({j['status']})")
        c([p["name"] for p in st["pods"]] == ["other-project"], f"our pods gone, foreign kept {[p['name'] for p in st['pods']]}")
        c(not th.is_alive(), "worker stopped")
    finally:
        fk.close()
    return c


def scenario_endpoint(a, base: Path) -> Check:
    c = Check("endpoint")
    work = base / "endpoint"
    work.mkdir()
    fk = Fakes(a, ["--secs-per-page", "0.4"], ["--speed", "60"], work)
    try:
        w, store = make_worker(work, 10, Settings(warmup_s=2, endpoint_fail_s=4, idle_s=2))
        seen = track_codes(w)
        jid = enqueue(store, work, a.pdf, 10)
        th = threading.Thread(target=w.run, daemon=True)
        th.start()
        t0 = time.time()
        while store.job(jid)["pages_done"] < 10 and time.time() - t0 < 120:
            time.sleep(0.5)
        time.sleep(1)
        http("POST", f"http://127.0.0.1:{V_PORT}/_control", {"down": True})
        time.sleep(12)
        http("POST", f"http://127.0.0.1:{V_PORT}/_control", {"down": False})
        th.join(240)
        j = store.job(jid)
        st = http("GET", f"http://127.0.0.1:{R_PORT}/_state")
        c("ENDPOINT_DOWN" in seen, "endpoint loss flagged")
        c(len(st["deploys"]) >= 2, f"pod replaced ({len(st['deploys'])} deploys)")
        c(j["status"] == "ready", f"job finished after the outage ({j['status']}, {j['error']})")
        c(not st["pods"], "no pod left billing")
    finally:
        fk.close()
    return c


def scenario_throughput(a, base: Path) -> Check:
    """Expected pages/s is set high so the fake looks slow. Starved: the client sends 2 pages at a time to a
    8-slot server. Busy: the server has 2 slots and a deep queue, so the pages themselves are slow."""
    c = Check("throughput")
    fast_gpu = [{"id": "NVIDIA RTX PRO 4500 Blackwell", "seqs": 8, "pps": 40.0}]
    for name, vargs, workers in (("starved", ["--seqs", "8", "--secs-per-page", "1.0"], 2),
                                 ("busy", ["--seqs", "2", "--secs-per-page", "1.0"], 24)):
        work = base / f"throughput-{name}"
        work.mkdir()
        fk = Fakes(a, vargs, ["--speed", "60"], work)
        try:
            w, store = make_worker(work, 24, Settings(warmup_s=3, idle_s=2, hang_s=30), workers=workers, gpus=fast_gpu)
            seen = track_codes(w)
            enqueue(store, work, a.pdf, 24)
            w.run()
            want = "QUEUE_STARVED" if name == "starved" else "LOW_THROUGHPUT"
            other = "LOW_THROUGHPUT" if name == "starved" else "QUEUE_STARVED"
            c(want in seen and other not in seen, f"{name}: {want} raised, not {other} (seen {sorted(seen)})")
            st = store.kv_get("status", {})
            c(st.get("balance") is not None and st.get("spend_per_hr") is not None,
              f"{name}: live balance ${st.get('balance')} and spend ${st.get('spend_per_hr')}/h in the status")
        finally:
            fk.close()
    return c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--chunks-json", nargs="+", required=True)
    ap.add_argument("--only", default="faults,money,kill,endpoint,throughput")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    base = Path(tempfile.mkdtemp(prefix="pdfselftest-"))
    results = []
    for name in a.only.split(","):
        print(f"\n== {name}", flush=True)
        results.append(globals()[f"scenario_{name}"](a, base))
    print("\nsummary:", ", ".join(f"{r.name}: {'ok' if not r.fails else f'{len(r.fails)} failed'}" for r in results))
    if not a.keep:
        shutil.rmtree(base, ignore_errors=True)
    else:
        print("kept", base)
    return 1 if any(r.fails for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
