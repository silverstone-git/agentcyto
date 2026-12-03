"""A fake RunPod API (GraphQL + pod-logs SSE) that bills a fake balance, for $0 pipeline tests.

  python -m pdfworker.fakes.fake_runpod --port 8012 --vllm http://127.0.0.1:8011 [--balance 10] [--speed 60]
      [--supply-fail "NVIDIA RTX PRO 4500 Blackwell"] [--fatal-gpu "NVIDIA A100-SXM4-80GB"]
      [--foreign "someones-notebook:0.44"] [--sticky-terminate 1] [--startup 2] [--ready 3]

- Every pod "boots": no runtime for --startup s, then its port 8000 maps to the fake vLLM after --ready s.
- --speed multiplies billing time (60 = a real second bills a minute) so spend shows up in short tests.
- --supply-fail: deploys of that GPU type fail with SUPPLY_CONSTRAINT.
- --fatal-gpu: pods of that type log `Error 804` and never serve (the pod manager must move on).
- --foreign: a pod that isn't ours, already billing (name:costPerHr); the monitor must flag it, never kill it.
- --sticky-terminate N: the first N podTerminate calls for each pod are ignored (terminate is not proof).
POST /_control {"balance": x, "foreign": "name:cost", "kill_foreign": true}; GET /_state.
"""
from __future__ import annotations

import argparse
import json
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

PRICES = {"NVIDIA RTX PRO 4500 Blackwell": 0.72, "NVIDIA A100-SXM4-80GB": 2.19,
          "NVIDIA RTX PRO 6000 Blackwell Server Edition": 2.69, "NVIDIA H100 PCIe": 2.89}
LOCK = threading.Lock()
S = {"balance": 10.0, "pods": {}, "t": time.time(), "terminate_calls": {}, "deploys": [], "billed": 0.0}
CFG: argparse.Namespace


def bill() -> None:
    now = time.time()
    dt = (now - S["t"]) * CFG.speed
    S["t"] = now
    cost = sum(p["costPerHr"] for p in S["pods"].values()) * dt / 3600
    S["balance"] -= cost
    S["billed"] += cost


def pod_view(p: dict) -> dict:
    age = time.time() - p["created"]
    runtime = None
    if age >= CFG.startup:
        ports = []
        if age >= CFG.startup + CFG.ready and not p["fatal"]:
            u = urlparse(CFG.vllm)
            ports = [{"ip": u.hostname, "isIpPublic": True, "privatePort": 8000, "publicPort": u.port, "type": "tcp"}]
        runtime = {"uptimeInSeconds": int(age - CFG.startup), "ports": ports}
    return {"id": p["id"], "name": p["name"], "desiredStatus": "RUNNING", "costPerHr": p["costPerHr"],
            "machineId": p["machineId"], "runtime": runtime}


def add_foreign(spec: str) -> None:
    name, cost = spec.rsplit(":", 1)
    pid = "foreign" + uuid.uuid4().hex[:8]
    S["pods"][pid] = {"id": pid, "name": name, "costPerHr": float(cost), "machineId": "m-foreign", "gpu": "?",
                      "created": time.time() - 3600, "fatal": False, "logs": []}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        with LOCK:
            bill()
        if self.path.startswith("/_state"):
            with LOCK:
                return self._json(200, {"balance": S["balance"], "billed": S["billed"], "deploys": S["deploys"],
                                        "pods": [pod_view(p) for p in S["pods"].values()]})
        m = re.match(r"^/v2/pods/([^/]+)/logs", self.path)
        if m:
            with LOCK:
                p = S["pods"].get(m.group(1))
                lines = list(p["logs"]) if p else []
                if p and p["fatal"] and time.time() - p["created"] >= CFG.startup:
                    lines.append("RuntimeError: Error 804: forward compatibility was attempted on non supported HW")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for ln in lines:
                self.wfile.write(f"data: {json.dumps({'message': ln})}\n\n".encode())
            return
        self._json(404, {})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        with LOCK:
            bill()
            if self.path.startswith("/_control"):
                if "balance" in body:
                    S["balance"] = float(body["balance"])
                if body.get("foreign"):
                    add_foreign(body["foreign"])
                if body.get("kill_foreign"):
                    S["pods"] = {k: v for k, v in S["pods"].items() if not k.startswith("foreign")}
                return self._json(200, {"ok": True})
            if not self.path.startswith("/graphql"):
                return self._json(404, {})
            if "api_key=" not in self.path:
                return self._json(401, {"errors": [{"message": "unauthorized"}]})
            q, v = body.get("query", ""), body.get("variables") or {}
            if "podFindAndDeployOnDemand" in q:
                i = v["i"]
                gpu = i["gpuTypeId"]
                S["deploys"].append(gpu)
                if i.get("cloudType") != "SECURE":
                    return self._json(200, {"errors": [{"message": "test: only SECURE expected"}]})
                if gpu in (CFG.supply_fail or []):
                    return self._json(200, {"errors": [{"message": "SUPPLY_CONSTRAINT: There are no longer any instances available"}]})
                pid = uuid.uuid4().hex[:14]
                S["pods"][pid] = {"id": pid, "name": i["name"], "costPerHr": PRICES.get(gpu, 1.0), "gpu": gpu,
                                  "machineId": "m" + pid[:6], "created": time.time(), "fatal": gpu in (CFG.fatal_gpu or []),
                                  "logs": [f"vllm serve {i['dockerArgs'][:60]}"]}
                return self._json(200, {"data": {"podFindAndDeployOnDemand": {"id": pid, "costPerHr": PRICES.get(gpu, 1.0),
                                                                              "machineId": "m" + pid[:6]}}})
            if "podTerminate" in q:
                pid = v.get("id")
                c = S["terminate_calls"][pid] = S["terminate_calls"].get(pid, 0) + 1
                if pid in S["pods"] and c > CFG.sticky_terminate:
                    del S["pods"][pid]
                return self._json(200, {"data": {"podTerminate": None}})
            if "gpuTypes" in q:
                return self._json(200, {"data": {"gpuTypes": [
                    {"id": g, "displayName": g, "memoryInGb": 32,
                     "lowestPrice": {"uninterruptablePrice": p, "stockStatus": "High"}} for g, p in PRICES.items()]}})
            if "myself" in q:
                pods = [pod_view(p) for p in S["pods"].values()]
                return self._json(200, {"data": {"myself": {"clientBalance": round(S["balance"], 4),
                                                            "currentSpendPerHr": round(sum(p["costPerHr"] for p in pods), 4),
                                                            "pods": pods}}})
            return self._json(200, {"errors": [{"message": "fake: unsupported query"}]})


def main():
    global CFG
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8012)
    ap.add_argument("--vllm", required=True)
    ap.add_argument("--balance", type=float, default=10.0)
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--startup", type=float, default=2)
    ap.add_argument("--ready", type=float, default=3)
    ap.add_argument("--supply-fail", action="append")
    ap.add_argument("--fatal-gpu", action="append")
    ap.add_argument("--foreign", action="append")
    ap.add_argument("--sticky-terminate", type=int, default=0)
    CFG = ap.parse_args()
    S["balance"] = CFG.balance
    for f in CFG.foreign or []:
        add_foreign(f)
    srv = ThreadingHTTPServer((CFG.host, CFG.port), H)
    srv.daemon_threads = True
    print(f"fake runpod listening on http://{CFG.host}:{CFG.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
