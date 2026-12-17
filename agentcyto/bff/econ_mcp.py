"""`economics(action, args)`: one MCP gateway tool over the IndiaMacro HTTP API (~/cyto/indiamacro).

IndiaMacro does the deterministic part (fetching MoSPI/RBI/IMF/FRED/... data, transforms, correlations, event
studies, dashboard analyses with computed insights); the calling AI does the reasoning. Read-only: no `ask`
(IndiaMacro's own LLM), no event writes, no cache refresh. `action="help"` lists the sub-actions.

Reached through nginx (`INDIAMACRO_API_URL`, basic auth `INDIAMACRO_USERNAME`/`INDIAMACRO_KEY` in secrets/bff.env),
because the service listens on the host's 127.0.0.1 only.
"""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

API = os.environ.get("INDIAMACRO_API_URL", "https://t.aryan.cfd/indiamacro/api").rstrip("/")
MAX_CHARS = 30_000
TAIL = 24  # points per trace returned by default

ACTIONS: dict[str, dict[str, Any]] = {
    "help": {"args": {}, "does": "this list"},
    "catalog": {"args": {}, "does": "dashboard analyses (stories/templates): id, title, section, question"},
    "story": {"args": {"id": "str (from catalog)", "params": "object, optional (template params, e.g. {post: 10})",
                       "points": f"int, optional, last N points per chart trace (default {TAIL}, max 400)"},
              "does": "run one analysis: computed insights, method, caveats, chart data (slow: 5-60 s)"},
    "series_list": {"args": {}, "does": "series keys/aliases usable in get_series/correlate/window, and transforms"},
    "get_series": {"args": {"names": "[str] <=6", "start": "YYYY-MM-DD?",
                            "transform": "level|yoy|pct|diff|log|zscore|index100?", "freq": "D|W|M|Q|A?"},
                   "does": "series with computed summary statistics"},
    "correlate": {"args": {"a": "str", "b": "str", "freq": "W|M|Q|A? (M)", "transform": "auto|...?",
                           "max_lag": "int? (12)", "start": "YYYY-MM-DD?"},
                  "does": "correlation and lead/lag between two series"},
    "compare_countries": {"args": {"indicator": "IMF WEO key or code (e.g. gdp_growth, NGDP_RPCH)",
                                   "countries": "group (BRICS, G7, G20, SOUTH_ASIA, ASEAN, EM_ASIA, QUAD) or 'IND,CHN'?",
                                   "start": "int year?"},
                          "does": "India vs peers incl. IMF projections"},
    "window": {"args": {"series": "str", "date": "YYYY-MM-DD", "before": "days? (30)", "after": "days? (60)"},
               "does": "how a series moved around a date (event window)"},
    "live_snapshot": {"args": {}, "does": "latest markets + India headline numbers"},
    "live": {"args": {"feed": "quotes|india|events|chokepoints|econ|quakes|weather",
                      "indicator": "for econ: IMF WEO code?", "year": "for econ?"},
             "does": "one live feed envelope (status live|sim; SIM rows are simulated and must be called so)"},
    "events": {"args": {}, "does": "dated shock events (built-in + user) used by event studies"},
}

TOOL_DEFS: list[dict[str, Any]] = [{
    "name": "economics",
    "description": (
        "India-first macroeconomic data and analysis (IndiaMacro): official MoSPI/RBI/Budget data plus IMF, World "
        "Bank, FRED, BIS, OECD, PWT, energy markets. Returns numbers computed in Python with sources and caveats; "
        "you do the interpretation. Call action='help' first for the sub-actions and their args. Cite the original "
        "producer named in `sources`, keep dates, and say 'simulated' for any sim=true value. "
        "[cost: 0.2-60 s per call; timeout 120 s]"),
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": list(ACTIONS), "description": "Sub-action; 'help' lists them."},
            "args": {"type": "object", "description": "Arguments for the action (see help).", "default": {}},
        },
        "required": ["action"],
    },
}]
TOOL_NAMES = {t["name"] for t in TOOL_DEFS}

_TOOL_ACTIONS = {"get_series", "correlate", "compare_countries", "window", "live_snapshot"}
_FEEDS = {"quotes", "india", "events", "chokepoints", "econ", "quakes", "weather"}


def _auth() -> tuple[str, str] | None:
    u, k = os.environ.get("INDIAMACRO_USERNAME"), os.environ.get("INDIAMACRO_KEY")
    return (u, k) if u and k else None


async def _req(method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> Any:
    async with httpx.AsyncClient(timeout=120, auth=_auth(), headers={"User-Agent": "agentcyto-bff/econ"}) as c:
        r = await c.request(method, API + path, params=params, json=body)
    if r.status_code >= 400:
        try:
            msg = r.json().get("error") or r.text
        except Exception:  # noqa: BLE001
            msg = r.text
        raise ValueError(f"IndiaMacro HTTP {r.status_code}: {str(msg)[:400]}")
    return r.json()


def _trim_trace(t: dict, n: int) -> dict:
    x, y = t.get("x") or [], t.get("y") or []
    out = {k: v for k, v in t.items() if k not in ("x", "y")}
    ys = [v for v in y if isinstance(v, (int, float))]
    out.update(n=len(y))
    if ys:
        out.update(min=min(ys), max=max(ys))
    if len(x) > n:
        out["note"] = f"last {n} of {len(x)} points"
    out["x"], out["y"] = x[-n:], y[-n:]
    return out


def _trim_chart(ch: Any, n: int) -> Any:
    if not isinstance(ch, dict):
        return ch
    out = {}
    for k, v in ch.items():
        if k == "traces" and isinstance(v, list):
            out[k] = [_trim_trace(t, n) if isinstance(t, dict) else t for t in v]
        elif k in ("layout", "style", "colors"):
            continue
        elif isinstance(v, dict):
            out[k] = _trim_chart(v, n)
        elif isinstance(v, list) and v and isinstance(v[0], dict):
            out[k] = [_trim_chart(i, n) for i in v]
        else:
            out[k] = v
    return out


def _dump(obj: Any) -> str:
    s = json.dumps(obj, ensure_ascii=False, default=str)
    if len(s) > MAX_CHARS:
        s = s[:MAX_CHARS] + f'... [truncated at {MAX_CHARS} chars; ask for fewer points/rows]'
    return s


async def _run(action: str, a: dict[str, Any]) -> Any:
    if action == "help":
        return {"actions": ACTIONS, "notes": [
            "Dates mark the start of the period (FY 2024-25 -> 2024-04-01). Never splice across base years.",
            "Numbers in `text` are computed by IndiaMacro; explain them, don't recompute from memory.",
            "Sources lag (CPI ~2 weeks, GDP ~2 months); quote the date of the latest observation."]}
    if action == "catalog":
        d = await _req("GET", "/catalog")
        return {"stories": d.get("stories"), "sections": d.get("sections")}
    if action == "story":
        sid = str(a.get("id") or "").strip()
        if not sid or "/" in sid:
            raise ValueError("story needs args.id from action='catalog'")
        n = max(1, min(int(a.get("points") or TAIL), 400))
        d = await _req("GET", f"/story/{sid}", params={k: str(v) for k, v in (a.get("params") or {}).items()})
        d["blocks"] = [_trim_chart(b, n) for b in d.get("blocks") or []]
        return d
    if action == "series_list":
        return await _req("GET", "/series")
    if action in _TOOL_ACTIONS:
        d = await _req("POST", "/tool", body={"name": action, "args": a})
        d["charts"] = [_trim_chart(c, max(1, min(int(a.get("points") or TAIL), 400))) for c in d.get("charts") or []]
        return d
    if action == "live":
        feed = str(a.get("feed") or "")
        if feed not in _FEEDS:
            raise ValueError(f"live needs args.feed in {sorted(_FEEDS)}")
        q = {k: str(a[k]) for k in ("indicator", "year") if a.get(k) is not None}
        d = await _req("GET", f"/live/{feed}", params=q)
        rows = d.get("data")
        if isinstance(rows, list) and len(rows) > 80:
            d["data"], d["note"] = rows[:80], (d.get("note") or "") + f" [first 80 of {len(rows)} rows]"
        return d
    if action == "events":
        return await _req("GET", "/events")
    raise ValueError(f"unknown action {action!r}; call action='help'")


async def call_tool(name: str, arguments: dict[str, Any] | None) -> tuple[str, bool]:
    args = arguments or {}
    action = str(args.get("action") or "help")
    sub = args.get("args") or {}
    if not isinstance(sub, dict):
        return "args must be an object", True
    try:
        return _dump(await _run(action, sub)), False
    except httpx.TimeoutException:
        return "IndiaMacro timed out (120 s); try a shorter window or another action", True
    except (ValueError, TypeError) as e:
        return str(e), True
    except httpx.HTTPError as e:
        return f"IndiaMacro unreachable: {type(e).__name__}", True
