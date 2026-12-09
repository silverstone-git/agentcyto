#!/usr/bin/env python3
"""Summarise the gateway's per-call log lines (guard.py prints one `GW {...}` JSON line per call / failure).

  docker logs --since 24h cli-gateway-gateway-1 2>&1 | python3 cli-gateway/scripts/gwstats.py
  ... | python3 cli-gateway/scripts/gwstats.py --by asked      # what clients asked for (default: served backend)

Per model: calls, failures (+ the most common error/quota), fallbacks, empty replies, finish=length,
median/p90 latency, median reasoning and output tokens, and how often the guard changed a request.
"""
import json
import statistics
import sys
from collections import Counter, defaultdict


def pct(xs, q):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def main() -> None:
    by = "asked" if "--by" in sys.argv and sys.argv[sys.argv.index("--by") + 1] == "asked" else "served"
    rows = []
    for line in sys.stdin:
        i = line.find("GW {")
        if i < 0:
            continue
        try:
            rows.append(json.loads(line[i + 3:]))
        except ValueError:
            continue
    if not rows:
        print("no GW lines (is guard.py registered under litellm_settings.callbacks?)")
        return
    g = defaultdict(list)
    for r in rows:
        g[str(r.get(by) or "?")].append(r)
    hdr = f"{by:44} {'calls':>5} {'fail':>4} {'fb':>3} {'empty':>5} {'len':>3} {'p50 s':>6} {'p90 s':>6} {'reason':>6} {'out':>5}  notes"
    print(hdr)
    print("-" * len(hdr))
    for k, rs in sorted(g.items(), key=lambda kv: -len(kv[1])):
        ok = [r for r in rs if r.get("ok")]
        fails = [r for r in rs if not r.get("ok")]
        errs = Counter((r.get("quota") or r.get("error") or "?") for r in fails)
        guard = Counter(n.split("+")[0] for r in rs for n in (r.get("guard") or []))
        med = lambda key: statistics.median([r[key] for r in ok if isinstance(r.get(key), (int, float))] or [0])
        notes = []
        if errs:
            notes.append("errors: " + ", ".join(f"{e} x{n}" for e, n in errs.most_common(3)))
        if guard:
            notes.append("guard: " + ", ".join(f"{e} x{n}" for e, n in guard.most_common()))
        print(f"{k[:44]:44} {len(rs):5} {len(fails):4} {sum(1 for r in ok if r.get('fallback')):3} "
              f"{sum(1 for r in ok if r.get('empty')):5} {sum(1 for r in ok if r.get('finish') == 'length'):3} "
              f"{pct([r.get('s') for r in ok], .5) or 0:6.1f} {pct([r.get('s') for r in ok], .9) or 0:6.1f} "
              f"{med('reason'):6.0f} {med('out'):5.0f}  {'; '.join(notes)}")
    fb = [r for r in rows if r.get("ok") and r.get("fallback")]
    if fb:
        print("\nfallbacks (asked -> served):")
        for (a, s), n in Counter((r.get("asked"), r.get("group")) for r in fb).most_common(10):
            print(f"  {a} -> {s}: {n}")


if __name__ == "__main__":
    main()
