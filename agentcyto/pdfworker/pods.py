"""Pod lifecycle for Chandra on RunPod: pick a GPU, deploy, wait until vLLM serves, terminate *and verify*.

Encodes runpod_chandra_runbook.md and the failures in book_parsing_plan_and_progress.md:
- secure cloud only, a fixed GPU preference order, SUPPLY_CONSTRAINT -> next GPU, two failed deploys of one
  type -> skip it for the rest of the run;
- readiness = `/v1/models` lists `chandra`; fatal log lines (Error 804, cuda>=12.9, CUDA unknown, OOM) or no
  container after `no_container_s` -> terminate and try the next GPU;
- terminate is not proof: poll the account until the pod is gone and the spend rate drops (retry terminate);
- our pods are named `<prefix>-*`; anything else on the account is someone else's and is never touched.
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from dataclasses import dataclass, field

from .runpod import RunPod, RunPodError, SupplyError, pod_endpoint

# Order from the runbook (cost per page first). seqs = --max-num-seqs; pps = expected pages/s (for the monitor).
GPUS = [
    {"id": "NVIDIA RTX PRO 4500 Blackwell", "seqs": 32, "pps": 0.28},
    {"id": "NVIDIA A100-SXM4-80GB", "seqs": 64, "pps": 0.45},
    {"id": "NVIDIA RTX PRO 6000 Blackwell Server Edition", "seqs": 64, "pps": 0.45},
    {"id": "NVIDIA H100 PCIe", "seqs": 64, "pps": 0.45},
]
NEVER = re.compile(r"RTX 4090|RTX 3090|RTX A6000|L40S|\bA40\b", re.I)   # old drivers / flaky hosts
IMAGE = "vllm/vllm-openai:v0.17.0"
FATAL = re.compile(r"Error 804|cuda>=12\.9|CUDA unknown error|CUDA out of memory|OutOfMemoryError|"
                   r"nvidia-container-cli: requirement error", re.I)


def docker_args(seqs: int) -> str:
    # space-split by RunPod: never pass JSON args here (quirk 5)
    return (f"datalab-to/chandra-ocr-2 --no-enforce-eager --max-num-seqs {seqs} --dtype bfloat16 "
            "--max-model-len 18000 --max-num-batched-tokens 4096 --gpu-memory-utilization 0.90 "
            "--enable-prefix-caching --served-model-name chandra")


@dataclass
class Timing:
    poll_s: float = 15
    no_container_s: float = 16 * 60      # no runtime after this -> bad host
    hard_ready_s: float = 45 * 60        # never ready after this -> give up on the host
    verify_s: float = 5 * 60             # terminate verification budget
    verify_poll_s: float = 10
    resend_s: float = 30                 # re-send podTerminate this often while the pod is still listed


@dataclass
class Pod:
    id: str
    gpu: str
    cost_per_hr: float
    seqs: int
    pps: float
    api: str | None = None
    ready_at: float | None = None
    created: float = field(default_factory=time.time)


class PodFailed(RuntimeError):
    pass


class PodStopped(PodFailed):
    """Start aborted on purpose (kill switch / cancel / pause) or the pod was terminated from outside. Never
    answered by deploying on the next GPU: that would re-bill right after someone stopped it."""


def models_ok(api: str, timeout: float = 8) -> bool:
    try:
        with urllib.request.urlopen(api.rstrip("/") + "/models", timeout=timeout) as r:
            data = json.loads(r.read() or b"{}")
        return any(m.get("id") == "chandra" for m in data.get("data") or [])
    except Exception:  # noqa: BLE001 - anything but a model list means "not yet"
        return False


class PodManager:
    def __init__(self, rp: RunPod, prefix: str = "agentcyto-chandra", timing: Timing | None = None,
                 log=print, gpus: list[dict] | None = None):
        self.rp, self.prefix, self.t, self.log = rp, prefix, timing or Timing(), log
        self.gpus = [g for g in (gpus or GPUS) if not NEVER.search(g["id"])]
        self.failures: dict[str, int] = {}
        self.still_billing: set[str] = set()     # terminated but still listed: retried until gone

    def ours(self, pod: dict) -> bool:
        return (pod.get("name") or "").startswith(self.prefix)

    # --- deploy + readiness ------------------------------------------------------------------------------
    def start(self, gpu_pref: str | None = None, should_stop=None) -> Pod:
        stop = should_stop or (lambda: False)
        order = sorted(self.gpus, key=lambda g: g["id"] != gpu_pref) if gpu_pref else list(self.gpus)
        stock = {}
        try:
            stock = self.rp.gpu_stock()
        except RunPodError as e:
            self.log(f"gpu stock query failed ({e}); trying the list in order")
        last = None
        for g in order:
            if self.failures.get(g["id"], 0) >= 2:
                continue                                 # two failed deploys of one type -> switch (rule 6)
            s = stock.get(g["id"])
            if stock and (not s or not s.get("stock")):
                self.log(f"{g['id']}: no secure stock, skipping")
                continue
            if stop():
                raise PodStopped("start cancelled")
            try:
                p = self.rp.deploy(name=f"{self.prefix}-{int(time.time())}", gpu=g["id"], image=IMAGE,
                                   docker_args=docker_args(g["seqs"]))
            except SupplyError as e:
                self.log(f"{g['id']}: {e}")
                continue
            pod = Pod(id=p["id"], gpu=g["id"], cost_per_hr=float(p.get("costPerHr") or 0), seqs=g["seqs"], pps=g["pps"])
            self.log(f"deployed {pod.id} on {pod.gpu} at ${pod.cost_per_hr:.2f}/h")
            try:
                self.wait_ready(pod, stop)
                return pod
            except PodStopped as e:
                self.log(f"{pod.id}: {e}; terminating, not trying another GPU")
                self.terminate_verified(pod.id)
                raise
            except PodFailed as e:
                last = e
                self.failures[g["id"]] = self.failures.get(g["id"], 0) + 1
                self.log(f"{pod.id} failed: {e}; terminating and trying the next GPU")
                self.terminate_verified(pod.id)
        raise PodFailed(f"no GPU could be started ({last or 'no stock'})")

    def wait_ready(self, pod: Pod, should_stop=None) -> None:
        t0, since, seen_runtime = time.time(), None, False
        while True:
            el = time.time() - t0
            if should_stop and should_stop():
                raise PodStopped("start cancelled")
            acct = self.rp.account()
            cur = next((p for p in acct["pods"] if p["id"] == pod.id), None)
            if not cur:
                raise PodStopped("pod vanished from the account (terminated outside the worker?)")
            rt = cur.get("runtime")
            if rt:
                seen_runtime = True
                pod.api = pod_endpoint(cur) or pod.api
            lines = self.rp.logs(pod.id, tail=0 if since else 200, since=since, max_time=3)
            since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            for ln in lines:
                if FATAL.search(ln):
                    raise PodFailed(f"fatal: {ln.strip()[:160]}")
            if pod.api and models_ok(pod.api):
                pod.ready_at = time.time()
                self.log(f"{pod.id} ready after {el / 60:.1f} min at {pod.api}")
                return
            if not seen_runtime and el > self.t.no_container_s:
                raise PodFailed(f"no container after {el / 60:.0f} min (image pull / host problem)")
            if el > self.t.hard_ready_s:
                raise PodFailed(f"not serving after {el / 60:.0f} min")
            time.sleep(self.t.poll_s)

    # --- terminate + verify --------------------------------------------------------------------------------
    def terminate_verified(self, pod_id: str) -> bool:
        """Terminate, then poll until the pod is gone from the account. Re-sends terminate every `resend_s`.
        A pod still listed at the end goes into `still_billing` (the worker keeps retrying and alerts)."""
        t0, last_send = time.time(), 0.0
        resend = min(self.t.resend_s, max(self.t.verify_s / 4, self.t.verify_poll_s))
        while time.time() - t0 < self.t.verify_s:
            if last_send == 0 or time.time() - last_send >= resend:
                try:
                    self.rp.terminate(pod_id)
                except RunPodError as e:
                    self.log(f"terminate {pod_id}: {e}")
                last_send = time.time()
            time.sleep(self.t.verify_poll_s)
            try:
                acct = self.rp.account()
            except RunPodError:
                continue
            if not any(p["id"] == pod_id for p in acct["pods"]):
                self.log(f"{pod_id} terminated (verified)")
                self.still_billing.discard(pod_id)
                return True
        self.log(f"STILL BILLING: {pod_id} is listed {(time.time() - t0) / 60:.1f} min after terminate")
        self.still_billing.add(pod_id)
        return False

    def kill_all(self) -> dict:
        """Kill switch: every pod with our prefix, verified. Foreign pods are reported, never touched."""
        acct = self.rp.account()
        res = {"terminated": [], "still_billing": [], "foreign": []}
        for p in acct["pods"]:
            if self.ours(p):
                (res["terminated"] if self.terminate_verified(p["id"]) else res["still_billing"]).append(p["id"])
            else:
                res["foreign"].append(p["id"])
        return res

    def reconcile(self, active_ids: set[str]) -> list[str]:
        """Terminate our-prefix pods that no job owns (orphans from a crash or an earlier run)."""
        gone = []
        for p in self.rp.account()["pods"]:
            if self.ours(p) and p["id"] not in active_ids:
                self.log(f"orphan pod {p['id']} ({p.get('desiredStatus')}): terminating")
                if self.terminate_verified(p["id"]):
                    gone.append(p["id"])
        return gone
