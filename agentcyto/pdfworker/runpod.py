"""Minimal RunPod client: GraphQL (account, GPU stock, deploy, terminate) + the pod-logs SSE endpoint.

Stdlib only. The base URL is configurable (RUNPOD_API) so tests can point it at pdfworker/fakes/fake_runpod.py.
Never log the key: it only ever travels in the request URL/header built here.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_API = "https://api.runpod.io"   # rest.runpod.io doesn't resolve from some networks (runbook quirk 10)


class RunPodError(RuntimeError):
    pass


class SupplyError(RunPodError):
    """No instance of that GPU type right now (SUPPLY_CONSTRAINT / 'no longer any instances')."""


class RunPod:
    def __init__(self, key: str, api: str | None = None, timeout: float = 30):
        if not key:
            raise RunPodError("no RunPod API key")
        self._key = key
        self.api = (api or os.environ.get("RUNPOD_API") or DEFAULT_API).rstrip("/")
        self.timeout = timeout

    # --- GraphQL ---------------------------------------------------------------------------------------
    def gql(self, query: str, variables: dict | None = None) -> dict:
        url = f"{self.api}/graphql?api_key={urllib.parse.quote(self._key)}"
        body = json.dumps({"query": query, "variables": variables or {}}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise RunPodError(f"RunPod HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise RunPodError(f"RunPod unreachable: {type(e).__name__}") from None
        errs = data.get("errors") or []
        if errs:
            msg = "; ".join(str(e.get("message", e)) for e in errs)
            if "SUPPLY_CONSTRAINT" in msg or "no longer any instances" in msg.lower():
                raise SupplyError(msg)
            raise RunPodError(msg)
        return data.get("data") or {}

    def account(self) -> dict:
        """Balance, spend rate and every pod on the account (ours and others')."""
        q = """query { myself { clientBalance currentSpendPerHr
                 pods { id name desiredStatus costPerHr machineId
                        runtime { uptimeInSeconds ports { ip isIpPublic privatePort publicPort type } } } } }"""
        me = self.gql(q).get("myself") or {}
        return {"balance": float(me.get("clientBalance") or 0), "spend_per_hr": float(me.get("currentSpendPerHr") or 0),
                "pods": me.get("pods") or []}

    def gpu_stock(self) -> dict[str, dict]:
        q = """query { gpuTypes { id displayName memoryInGb
                 lowestPrice(input:{gpuCount:1, secureCloud:true}) { uninterruptablePrice stockStatus } } }"""
        out = {}
        for g in self.gql(q).get("gpuTypes") or []:
            lp = g.get("lowestPrice") or {}
            out[g["id"]] = {"price": lp.get("uninterruptablePrice"), "stock": lp.get("stockStatus"),
                            "memory": g.get("memoryInGb")}
        return out

    def deploy(self, *, name: str, gpu: str, image: str, docker_args: str, disk_gb: int = 60) -> dict:
        # Secure cloud only, no dataCenterIds, no allowedCudaVersions (runbook quirks 2-4).
        inp = {"cloudType": "SECURE", "gpuCount": 1, "gpuTypeId": gpu, "name": name, "imageName": image,
               "dockerArgs": docker_args, "containerDiskInGb": disk_gb, "volumeInGb": 0, "ports": "8000/tcp",
               "supportPublicIp": True, "minVcpuCount": 4, "minMemoryInGb": 16}
        q = "mutation($i: PodFindAndDeployOnDemandInput){ podFindAndDeployOnDemand(input:$i){ id costPerHr machineId } }"
        pod = self.gql(q, {"i": inp}).get("podFindAndDeployOnDemand")
        if not pod or not pod.get("id"):
            raise SupplyError(f"deploy of {gpu} returned no pod")
        return pod

    def terminate(self, pod_id: str) -> None:
        self.gql('mutation($id: String!){ podTerminate(input:{podId:$id}) }', {"id": pod_id})

    # --- logs (undocumented SSE; sends nothing until it has a line, so always bounded) --------------------
    def logs(self, pod_id: str, tail: int = 200, since: str | None = None, source: str | None = None,
             max_time: float = 8) -> list[str]:
        qs = {"tail": str(tail)}
        if since:
            qs["since"] = since
        if source:
            qs["source"] = source
        url = f"{self.api}/v2/pods/{pod_id}/logs?{urllib.parse.urlencode(qs)}"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._key}", "Accept": "text/event-stream"})
        lines: list[str] = []
        try:
            with urllib.request.urlopen(req, timeout=max_time) as r:
                for raw in r:
                    s = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if s.startswith("data:"):
                        s = s[5:].strip()
                        try:
                            obj = json.loads(s)
                            s = obj.get("message") or obj.get("log") or s
                        except ValueError:
                            pass
                        lines.append(s)
        except (TimeoutError, OSError, urllib.error.URLError):
            pass  # a stream that has nothing more to say times out: that's the normal end
        return lines


def pod_endpoint(pod: dict, private_port: int = 8000) -> str | None:
    """http://IP:PORT/v1 for the pod's public mapping of `private_port`, if it has one yet."""
    rt = pod.get("runtime") or {}
    for p in rt.get("ports") or []:
        if p.get("privatePort") == private_port and p.get("isIpPublic") and p.get("publicPort"):
            return f"http://{p['ip']}:{p['publicPort']}/v1"
    return None
