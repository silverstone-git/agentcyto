"""Benchmark + limit tests for the compute tools (run on the box; talks to the BFF on 127.0.0.1:8890).

    python3 scripts/tools_bench.py            # 3 runs per tool -> prints bench.json to stdout, report to stderr
    python3 scripts/tools_bench.py --limits   # also the sandbox tests (memory bomb, timeout, network, fs)

Copy the JSON into agentcyto/tools/bench.json and rebuild the tools image: the manifest then shows measured
cost (p50 wall ms, peak RSS) instead of estimates.
"""
import json
import statistics
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8890/api/tools"
H = {"X-Auth-User": "bench", "Content-Type": "application/json"}


def call(name, args, timeout=120):
    req = urllib.request.Request(f"{BASE}/{name}", data=json.dumps(args).encode(), headers=H)
    t = time.time()
    try:
        r = json.load(urllib.request.urlopen(req, timeout=timeout))
    except urllib.error.HTTPError as e:
        r = json.loads(e.read() or b"{}")
    r["_http_ms"] = round((time.time() - t) * 1000)
    return r


def main():
    tools = json.load(urllib.request.urlopen(urllib.request.Request(BASE, headers=H)))["tools"]
    out = {}
    for t in tools:
        runs = [call(t["name"], t["example"]) for _ in range(3)]
        ok = all(r.get("ok") for r in runs)
        tele = [r.get("telemetry") or {} for r in runs]
        walls = [x.get("wall_ms") or 0 for x in tele]
        rss = [x.get("peak_rss_mb") or 0 for x in tele]
        out[t["name"]] = {"p50_ms": int(statistics.median(walls)), "max_ms": max(walls),
                          "cpu_ms": int(statistics.median([x.get("cpu_ms") or 0 for x in tele])),
                          "peak_rss_mb": round(max(rss)), "runs": 3, "ok": ok, "date": time.strftime("%Y-%m-%d")}
        err = "" if ok else " ERR " + str(next(r for r in runs if not r.get("ok")).get("error"))[:300]
        res = json.dumps(runs[0].get("result"), default=str)[:160]
        print(f"{t['name']:16} {t['tier']} p50 {out[t['name']]['p50_ms']:6} ms  rss {out[t['name']]['peak_rss_mb']:4} MB"
              f"  arts {len(runs[0].get('artifacts') or [])}  {res}{err}", file=sys.stderr)
    if "--limits" in sys.argv:
        tests = {
            "memory bomb (3 GB)": {"code": "x = bytearray(3*1024**3)\nprint(len(x))"},
            "timeout (sleep 70, cap 5)": {"code": "import time\ntime.sleep(70)", "timeout_s": 5},
            "cpu spin (cap 5)": {"code": "while True: pass", "timeout_s": 5},
            "network": {"code": "import urllib.request\nprint(urllib.request.urlopen('https://example.com', timeout=5).status)"},
            "write outside tmp": {"code": "open('/app/pwned','w').write('x')"},
            "fork bomb": {"code": "import os\nfor _ in range(400):\n    if os.fork()==0:\n        import time; time.sleep(5); os._exit(0)\nprint('forked')"},
            "big stdout": {"code": "print('x'*50_000_000)"},
        }
        for label, args in tests.items():
            r = call("python_exec", args)
            res = r.get("result") or {}
            print(f"LIMIT {label:28} ok={r.get('ok')} exit={res.get('exit_code')} timed_out={res.get('timed_out')} "
                  f"wall={r.get('telemetry', {}).get('wall_ms')} rss={r.get('telemetry', {}).get('peak_rss_mb')} "
                  f"err={(res.get('stderr') or r.get('error') or '')[-160:]!r}", file=sys.stderr)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
