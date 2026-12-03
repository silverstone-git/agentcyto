"""Health checks for a running OCR job: live balance + spend, and warnings whenever the run drifts from optimal.

Every warning carries a quick action. `auto=True` actions are taken by the worker itself (they're safe and the
runbook says to always do them); the rest are buttons for the admin.

Checks (each from a real incident in book_parsing_plan_and_progress.md):
  FOREIGN_SPEND     other pods on the account are billing (a stray 5090 burned $0.68 unnoticed)
  UNLISTED_SPEND    the spend rate is higher than all listed pods together
  STILL_BILLING     a pod we terminated is still listed (terminate is not proof)
  LOW_THROUGHPUT    pages/s well below what this GPU should do; diagnosis from vLLM /metrics:
                      counters frozen       -> CLIENT_HANG (half-open socket; kill + retry the chunk)
                      server queue empty    -> QUEUE_STARVED (client isn't feeding the server)
                      server busy, slow     -> figure-heavy pages: images off ~2x, or a faster GPU
  ENDPOINT_DOWN     pod RUNNING but its public port stopped answering (route failures happen)
  RUNWAY            balance won't last until the job ends at the current spend rate
  LOW_BALANCE       balance under the floor
  DAILY_CAP         today's spend reached the cap: finish the chunk, terminate, pause
  COST_OVERRUN      $/1k pages far above the estimate for this GPU
  IDLE_POD          a ready pod with no work (auto-terminate after the idle limit)
  SLOW_START        no container / not serving long after deploy (handled by the pod manager; shown here)
"""
from __future__ import annotations

import re
import time
import urllib.request
from collections import deque
from dataclasses import asdict, dataclass, field

METRIC = re.compile(r"^(vllm:[a-z_]+)(?:\{[^}]*\})?\s+([0-9.eE+-]+)\s*$", re.M)


@dataclass
class Warning_:
    code: str
    level: str            # info | warn | critical
    message: str
    action: str           # action id the UI/worker understands
    action_label: str
    auto: bool = False
    data: dict = field(default_factory=dict)


@dataclass
class Settings:
    low_balance_usd: float = 2.0
    daily_cap_usd: float = 15.0
    runway_margin: float = 1.25          # balance must cover remaining hours x this
    low_pps_ratio: float = 0.4           # warn under 40% of the GPU's expected pages/s
    warmup_s: float = 180                # don't judge throughput before this much OCR time
    hang_s: float = 120                  # metrics counters frozen this long while a chunk runs -> hang
    idle_s: float = 600
    endpoint_fail_s: float = 120
    cost_overrun_ratio: float = 2.0


def read_metrics(api: str, timeout: float = 5) -> dict | None:
    """vLLM Prometheus counters (from the server root, not /v1)."""
    url = api.rstrip("/")
    url = url[:-3] if url.endswith("/v1") else url
    try:
        with urllib.request.urlopen(url + "/metrics", timeout=timeout) as r:
            text = r.read().decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return None
    out: dict[str, float] = {}
    for k, v in METRIC.findall(text):
        out[k] = out.get(k, 0.0) + float(v)
    return out


class Monitor:
    def __init__(self, settings: Settings | None = None):
        self.s = settings or Settings()
        self.pages: deque[tuple[float, int]] = deque(maxlen=400)    # (t, pages_done)
        self.metrics: deque[tuple[float, dict]] = deque(maxlen=60)
        self.endpoint_fail_since: float | None = None
        self.ocr_started: float | None = None
        self.idle_since: float | None = None

    # --- samples --------------------------------------------------------------------------------------------
    def note_pages(self, done: int) -> None:
        now = time.time()
        if self.ocr_started is None:
            self.ocr_started = now
        self.pages.append((now, done))

    def note_metrics(self, m: dict | None) -> None:
        now = time.time()
        if m is None:
            self.endpoint_fail_since = self.endpoint_fail_since or now
            return
        self.endpoint_fail_since = None
        self.metrics.append((now, m))

    def note_idle(self, idle: bool) -> None:
        self.idle_since = (self.idle_since or time.time()) if idle else None

    def pps(self, window_s: float = 300) -> float | None:
        if len(self.pages) < 2:
            return None
        now = time.time()
        pts = [p for p in self.pages if now - p[0] <= window_s] or list(self.pages)[-2:]
        if len(pts) < 2 or pts[-1][0] - pts[0][0] < 20:
            pts = list(self.pages)
        dt = pts[-1][0] - pts[0][0]
        return (pts[-1][1] - pts[0][1]) / dt if dt > 0 else None

    def _counter_delta(self, key: str, window_s: float) -> float | None:
        if len(self.metrics) < 2:
            return None
        now = time.time()
        old = next(((t, m) for t, m in self.metrics if now - t <= window_s), None)
        if not old or now - old[0] < window_s * 0.8:
            return None
        return self.metrics[-1][1].get(key, 0) - old[1].get(key, 0)

    # --- evaluation ---------------------------------------------------------------------------------------------
    def evaluate(self, *, account: dict | None, our_pod_ids: set[str], terminated_ids: set[str],
                 pod: dict | None, chunk_running: bool, remaining_pages: int, spent_today: float,
                 spent_job: float, pages_done_job: int) -> dict:
        """Returns {"balance", "spend_per_hr", "pps", "eta_min", "warnings": [...]}."""
        s, now, W = self.s, time.time(), []
        bal = account["balance"] if account else None
        rate = account["spend_per_hr"] if account else None
        pps = self.pps()

        if account:
            mine = lambda p: p["id"] in our_pod_ids or p["id"] in terminated_ids or                 (p.get("name") or "").startswith("agentcyto-chandra")
            listed_cost = sum(float(p.get("costPerHr") or 0) for p in account["pods"])
            foreign = [p for p in account["pods"] if not mine(p)]
            foreign_cost = sum(float(p.get("costPerHr") or 0) for p in foreign)
            if foreign and foreign_cost > 0.01:
                W.append(Warning_("FOREIGN_SPEND", "warn",
                                  f"{len(foreign)} other pod(s) on this RunPod account are billing ${foreign_cost:.2f}/h "
                                  f"({', '.join(p.get('name') or p['id'] for p in foreign)}). They aren't from this pipeline.",
                                  "terminate_foreign", "Terminate them (only if they're not in use)",
                                  data={"pods": [{"id": p["id"], "name": p.get("name"), "costPerHr": p.get("costPerHr")}
                                                 for p in foreign]}))
            elif rate is not None and rate - listed_cost > 0.05:
                W.append(Warning_("UNLISTED_SPEND", "warn",
                                  f"The account spends ${rate:.2f}/h but its pods add up to ${listed_cost:.2f}/h: "
                                  "something else is billing (network volumes, serverless endpoints).",
                                  "open_runpod", "Open the RunPod console"))
            stale = [p for p in account["pods"] if p["id"] in terminated_ids]
            if stale:
                W.append(Warning_("STILL_BILLING", "critical",
                                  f"Terminated pod(s) still listed and billing: {', '.join(p['id'] for p in stale)}.",
                                  "retry_terminate", "Terminate again and verify", auto=True,
                                  data={"pods": [p["id"] for p in stale]}))
            if bal is not None and bal < s.low_balance_usd:
                W.append(Warning_("LOW_BALANCE", "critical", f"RunPod balance is ${bal:.2f}.",
                                  "pause_queue", "Pause after this chunk and terminate", auto=bal < 0.5))
            if bal is not None and rate and remaining_pages and pps:
                hours_left = bal / rate
                hours_needed = remaining_pages / pps / 3600
                if hours_left < hours_needed * s.runway_margin:
                    W.append(Warning_("RUNWAY", "warn",
                                      f"At ${rate:.2f}/h the balance lasts {hours_left:.1f} h, but the queue needs about "
                                      f"{hours_needed:.1f} h more.", "pause_queue", "Pause after this chunk (top up first)",
                                      data={"hours_left": hours_left, "hours_needed": hours_needed}))
        if spent_today >= s.daily_cap_usd:
            W.append(Warning_("DAILY_CAP", "critical", f"Spent ${spent_today:.2f} today (cap ${s.daily_cap_usd:.2f}).",
                              "pause_queue", "Finish the chunk, terminate and pause", auto=True))

        # throughput + endpoint
        if pod and pod.get("api"):
            if self.endpoint_fail_since and now - self.endpoint_fail_since > s.endpoint_fail_s:
                W.append(Warning_("ENDPOINT_DOWN", "critical",
                                  f"The pod's endpoint hasn't answered for {(now - self.endpoint_fail_since) / 60:.0f} min "
                                  "while the pod still bills. Public routes to pods do fail; finished chunks are safe.",
                                  "replace_pod", "Terminate and redeploy (resumes where it stopped)", auto=True))
            exp = float(pod.get("pps") or 0)
            if chunk_running and self.ocr_started and now - self.ocr_started > s.warmup_s:
                frozen = self._counter_delta("vllm:prompt_tokens_total", s.hang_s)
                last = self.metrics[-1][1] if self.metrics else {}
                running, waiting = last.get("vllm:num_requests_running", 0), last.get("vllm:num_requests_waiting", 0)
                # queue depth averaged over the last minute: the tail of every chunk drains briefly by design
                busy = [m.get("vllm:num_requests_running", 0) + m.get("vllm:num_requests_waiting", 0)
                        for t, m in self.metrics if now - t <= 60]
                busy = [x for x in busy if x > 0]          # zero = rendering / post-processing, not starvation
                depth = sum(busy) / len(busy) if busy else running + waiting
                if frozen == 0 and running == 0 and waiting == 0:
                    W.append(Warning_("CLIENT_HANG", "critical",
                                      f"No tokens reached the server for {s.hang_s / 60:.0f} min while a chunk is running: "
                                      "the client is stuck on a dead connection, not the GPU.",
                                      "restart_chunk", "Kill the chunk and retry it (finished chunks are kept)", auto=True))
                elif pps is not None and exp and pps < exp * s.low_pps_ratio:
                    seqs = int(pod.get("seqs") or 0)
                    if seqs and depth < seqs * 0.5:
                        W.append(Warning_("QUEUE_STARVED", "warn",
                                          f"{pps:.2f} pages/s vs ~{exp:.2f} expected: the server averages only "
                                          f"{depth:.0f} of {seqs} slots busy. The client isn't sending enough pages.",
                                          "raise_batch", "Send the whole chunk at once (batch = chunk, 64 workers)",
                                          data={"pps": pps, "expected": exp}))
                    else:
                        W.append(Warning_("LOW_THROUGHPUT", "warn",
                                          f"{pps:.2f} pages/s vs ~{exp:.2f} expected on {pod.get('gpu')}; the server is busy, "
                                          "so the pages are heavy (figures get long captions).",
                                          "images_off", "Turn figure images off for the next chunks (~2x faster), "
                                          "or switch to a faster GPU", data={"pps": pps, "expected": exp}))
            if self.idle_since and now - self.idle_since > s.idle_s:
                W.append(Warning_("IDLE_POD", "warn",
                                  f"The pod has been idle for {(now - self.idle_since) / 60:.0f} min at "
                                  f"${float(pod.get('cost_per_hr') or 0):.2f}/h.", "terminate_pod", "Terminate it", auto=True))
        if pages_done_job >= 50 and spent_job > 0 and pod:
            per_k = spent_job / pages_done_job * 1000
            exp_k = float(pod.get("cost_per_hr") or 0) / (float(pod.get("pps") or 0.28) * 3.6) if pod.get("pps") else None
            if exp_k and per_k > exp_k * s.cost_overrun_ratio:
                W.append(Warning_("COST_OVERRUN", "warn",
                                  f"${per_k:.2f} per 1,000 pages vs ~${exp_k:.2f} expected on this GPU.",
                                  "images_off", "Turn images off or move to the cheaper GPU",
                                  data={"per_k": per_k, "expected_per_k": exp_k}))
        eta = (remaining_pages / pps / 60) if pps and remaining_pages else None
        return {"balance": bal, "spend_per_hr": rate, "pps": pps, "eta_min": eta,
                "warnings": [asdict(w) for w in W], "at": now}
