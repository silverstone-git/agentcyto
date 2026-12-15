"""agentcyto compute tools: REST + MCP over one sandboxed runner.

    GET  /health
    GET  /tools                 manifest (name, description, input_schema, tier, cost, example)
    POST /tools/{name}          body = the tool's arguments -> {ok, result|error, artifacts, telemetry}
    POST /mcp                   MCP (streamable HTTP, JSON responses): initialize, tools/list, tools/call, ping

Every call runs `worker.py` in a new process with its own temp dir under /tmp (tmpfs) and rlimits (address
space, CPU seconds, file size, open files); the container itself has no network, a read-only root, a memory
cap and a pids cap (docker-compose.yml). Only the BFF can reach this service; it adds the bearer-key check.
"""
from __future__ import annotations

import asyncio
import json
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

import catalog

MAX_PARALLEL = int(os.environ.get("TOOLS_MAX_PARALLEL", "2"))
MAX_OUTPUT = 6 * 1024 * 1024
WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py")
# Address-space caps per tier. V8 (latex_check) reserves a large virtual cage, so it relies on the container cap.
AS_LIMIT_MB = {"T1": 1200, "T2": 1600}
NO_AS_LIMIT = {"latex_check"}
MCP_PROTOCOL = "2025-06-18"

app = FastAPI(title="agentcyto tools")
_sem = asyncio.Semaphore(MAX_PARALLEL)


def _limits(tool: dict):
    timeout = int(tool["timeout_s"])

    def apply():
        os.setsid()
        if tool["name"] not in NO_AS_LIMIT:
            mb = AS_LIMIT_MB.get(tool["tier"], 1200) * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (mb, mb))
        resource.setrlimit(resource.RLIMIT_CPU, (timeout + 2, timeout + 4))
        resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return apply


def _run_blocking(tool: dict, args: dict) -> dict:
    """Run one worker process; returns the worker's JSON plus telemetry (wall, cpu, peak RSS, exit, timeout)."""
    timeout = float(tool["timeout_s"])
    if tool["name"] == "python_exec":
        timeout = min(float(args.get("timeout_s") or 30), 58) + 2
    work = tempfile.mkdtemp(prefix="t-", dir="/tmp")
    mpl = os.path.join(work, ".mpl")
    if os.path.isdir("/opt/mpl"):
        shutil.copytree("/opt/mpl", mpl)
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": work, "LANG": "C.UTF-8",
           "MPLCONFIGDIR": mpl, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
           "PYTHONDONTWRITEBYTECODE": "1", "TYPST_BIN": os.environ.get("TYPST_BIN", "typst"),
           "KATEX_JS": os.environ.get("KATEX_JS", "/opt/katex/katex.min.js"),
           "XDG_CACHE_HOME": work, "TYPST_PACKAGE_CACHE_PATH": work}
    t0 = time.monotonic()
    p = subprocess.Popen([sys.executable, WORKER], cwd=work, env=env, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, preexec_fn=_limits(tool))
    out_buf, err_buf = bytearray(), bytearray()

    def pump(src, buf):
        while True:
            chunk = src.read(65536)
            if not chunk:
                break
            if len(buf) < MAX_OUTPUT:
                buf.extend(chunk)

    ts = [threading.Thread(target=pump, args=(p.stdout, out_buf), daemon=True),
          threading.Thread(target=pump, args=(p.stderr, err_buf), daemon=True)]
    for t in ts:
        t.start()
    try:
        p.stdin.write(json.dumps({"tool": tool["name"], "args": args}).encode())
        p.stdin.close()
    except BrokenPipeError:
        pass
    timed_out = False
    status, ru = 0, None
    while True:
        pid, status, ru = os.wait4(p.pid, os.WNOHANG)
        if pid:
            break
        if time.monotonic() - t0 > timeout:
            timed_out = True
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            _, status, ru = os.wait4(p.pid, 0)
            break
        time.sleep(0.01)
    p.returncode = os.waitstatus_to_exitcode(status)
    for t in ts:
        t.join(timeout=2)
    try:
        os.killpg(p.pid, signal.SIGKILL)  # stray grandchildren (python_exec)
    except (ProcessLookupError, PermissionError):
        pass
    wall = (time.monotonic() - t0) * 1000
    shutil.rmtree(work, ignore_errors=True)
    tele = {"wall_ms": round(wall), "cpu_ms": round((ru.ru_utime + ru.ru_stime) * 1000) if ru else None,
            "peak_rss_mb": round(ru.ru_maxrss / 1024, 1) if ru else None, "exit_code": p.returncode,
            "timed_out": timed_out}
    res = None
    for line in reversed(out_buf.decode(errors="replace").splitlines()):
        if line.startswith("{"):
            try:
                res = json.loads(line)
                break
            except ValueError:
                continue
    if res is None:
        err = err_buf.decode(errors="replace")[-1500:]
        if timed_out:
            msg = f"timed out after {timeout:.0f} s"
        elif p.returncode and p.returncode < 0:
            sig = -p.returncode
            msg = {9: "killed (CPU or memory limit)", 24: "CPU time limit"}.get(sig, f"killed by signal {sig}")
        elif "MemoryError" in err:
            msg = "out of memory (address-space limit)"
        else:
            msg = "worker produced no result"
        res = {"ok": False, "error": msg, "stderr": err or None}
    res["tool"] = tool["name"]
    res["telemetry"] = tele
    print("TOOL " + json.dumps({"tool": tool["name"], "ok": res.get("ok"), **tele}), flush=True)
    return res


async def run_tool(name: str, args: dict) -> dict:
    tool = catalog.BY_NAME.get(name)
    if not tool:
        return {"ok": False, "error": f"unknown tool '{name}'", "tools": list(catalog.BY_NAME)}
    if not isinstance(args, dict):
        return {"ok": False, "error": "arguments must be a JSON object"}
    missing = [k for k in tool["input_schema"].get("required", []) if k not in args]
    if missing:
        return {"ok": False, "tool": name, "error": f"missing required field(s): {', '.join(missing)}"}
    async with _sem:
        return await asyncio.to_thread(_run_blocking, tool, args)


@app.get("/health")
async def health():
    return {"status": "ok", "tools": len(catalog.TOOLS), "max_parallel": MAX_PARALLEL}


@app.get("/tools")
async def list_tools():
    return {"tools": catalog.manifest(),
            "tiers": {"T1": "instant, < 1 s, < 150 MB: call freely", "T2": "1-15 s, < 500 MB: call when it matters",
                      "T3": "15-120 s queued renders (not available yet)"},
            "box": "1 vCPU ARM64, shared; at most %d tool calls run at once, the rest wait" % MAX_PARALLEL}


@app.post("/tools/{name}")
async def call_tool(name: str, request: Request):
    try:
        args = await request.json()
    except ValueError:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    res = await run_tool(name, args)
    return JSONResponse(res, status_code=200 if res.get("ok") or "telemetry" in res else 400)


# --------------------------------------------------------------------------- MCP

def _mcp_tools() -> list[dict]:
    out = []
    for t in catalog.manifest():
        out.append({"name": t["name"], "description": f"{t['description']} {catalog.cost_line(t)}",
                    "inputSchema": t["input_schema"]})
    return out


def _mcp_content(res: dict) -> tuple[list[dict], bool]:
    content: list[dict] = []
    body = {k: v for k, v in res.items() if k != "artifacts"}
    content.append({"type": "text", "text": json.dumps(body, ensure_ascii=False, default=str)})
    for a in res.get("artifacts") or []:
        if a.get("mime", "").startswith("image/") and a.get("base64"):
            content.append({"type": "image", "data": a["base64"], "mimeType": a["mime"]})
        elif "text" in a:
            content.append({"type": "text", "text": f"--- artifact {a['name']} ({a['mime']}) ---\n{a['text']}"})
        elif a.get("base64"):
            content.append({"type": "resource", "resource": {"uri": f"artifact://{a['name']}", "mimeType": a["mime"],
                                                              "blob": a["base64"]}})
    return content, not res.get("ok")


async def _mcp_one(msg: dict) -> dict | None:
    mid = msg.get("id")
    method = msg.get("method") or ""
    params = msg.get("params") or {}
    if mid is None:  # notification (e.g. notifications/initialized)
        return None
    try:
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion") or MCP_PROTOCOL,
                      "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "agentcyto-tools", "version": "1.0"},
                      "instructions": "Deterministic compute tools (SymPy, SciPy, ngspice, RDKit, Biopython, "
                                      "Matplotlib, schemdraw, KaTeX, Typst, sandboxed Python). Each description ends "
                                      "with its cost; prefer T1 tools inside loops."}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": _mcp_tools()}
        elif method == "tools/call":
            res = await run_tool(params.get("name") or "", params.get("arguments") or {})
            content, is_err = _mcp_content(res)
            result = {"content": content, "isError": is_err}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    except Exception as e:  # noqa: BLE001
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}


@app.post("/mcp")
async def mcp(request: Request):
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}, 400)
    if isinstance(body, list):
        outs = [o for o in await asyncio.gather(*[_mcp_one(m) for m in body]) if o is not None]
        return JSONResponse(outs) if outs else Response(status_code=202)
    out = await _mcp_one(body)
    return JSONResponse(out) if out is not None else Response(status_code=202)


@app.get("/mcp")
async def mcp_get():
    return Response(status_code=405, headers={"Allow": "POST"})
