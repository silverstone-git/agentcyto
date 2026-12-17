"""Sandboxed worker: one tool call per process.

stdin:  {"tool": name, "args": {...}}
stdout: one JSON line {"ok": true, "result": {...}, "artifacts": [...]} or {"ok": false, "error": "..."}

server.py starts this with rlimits (memory, CPU, file size) in a fresh temp dir; this file never sees the
network (the container has none) or anything outside its temp dir worth reading.
"""
import json
import sys
import traceback

sys.path.insert(0, "/app")

from common import ToolError  # noqa: E402

DISPATCH = {
    "math_sympy": ("impl_math", "math_sympy"),
    "verify_integral": ("impl_math", "verify_integral"),
    "ode_ivp": ("impl_math", "ode_ivp"),
    "numerics": ("impl_math", "numerics"),
    "units": ("impl_math", "units"),
    "spice": ("impl_sci", "spice"),
    "chem_molecule": ("impl_sci", "chem_molecule"),
    "chem_balance": ("impl_sci", "chem_balance"),
    "bio_seq": ("impl_sci", "bio_seq"),
    "plot": ("impl_fig", "plot"),
    "circuit_svg": ("impl_fig", "circuit_svg"),
    "latex_check": ("impl_fig", "latex_check"),
    "typst_render": ("impl_fig", "typst_render"),
    "tikz_render": ("impl_fig", "tikz_render"),
    "python_exec": ("impl_fig", "python_exec"),
}


def main() -> None:
    req = json.loads(sys.stdin.read())
    real_stdout = sys.stdout
    sys.stdout = sys.stderr  # library prints must not corrupt the JSON line
    try:
        mod, fn = DISPATCH[req["tool"]]
        res = getattr(__import__(mod), fn)(req.get("args") or {})
        arts = res.pop("_artifacts", []) if isinstance(res, dict) else []
        res.pop("ok", None) if isinstance(res, dict) else None
        out = {"ok": True, "result": res, "artifacts": arts}
    except ToolError as e:
        out = {"ok": False, "error": str(e)}
    except KeyError as e:
        out = {"ok": False, "error": f"missing or unknown field: {e}"}
    except Exception as e:  # noqa: BLE001
        tb = traceback.format_exc().splitlines()
        out = {"ok": False, "error": f"{type(e).__name__}: {e}", "trace": tb[-6:]}
    real_stdout.write(json.dumps(out, default=str) + "\n")
    real_stdout.flush()


if __name__ == "__main__":
    main()
