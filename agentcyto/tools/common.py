"""Helpers shared by the tool implementations (imported inside the sandboxed worker only)."""
from __future__ import annotations

import io


class ToolError(Exception):
    """A user-facing error: bad input, no solution. Reported as {ok: false, error}."""


# Outstagram palettes (app light/dark themes): background, foreground, grid, series colours.
THEMES = {
    "light": {"bg": "#ffffff", "fg": "#1c1c1e", "grid": "#e5e5ea",
              "cycle": ["#0a84ff", "#ff375f", "#30d158", "#ff9f0a", "#bf5af2", "#64d2ff", "#8e8e93"]},
    "dark": {"bg": "#0b0b0f", "fg": "#f2f2f7", "grid": "#2c2c2e",
             "cycle": ["#0a84ff", "#ff453a", "#32d74b", "#ffd60a", "#bf5af2", "#64d2ff", "#98989d"]},
}


def theme(name: str | None) -> dict:
    return THEMES.get(name or "light", THEMES["light"])


def parse(s: str, local: dict | None = None, latex: bool = False):
    """Parse a maths string as SymPy (with '^' as power and implicit multiplication) or as LaTeX."""
    import sympy as sp
    from sympy.parsing.sympy_parser import (convert_xor, implicit_multiplication_application, parse_expr,
                                            standard_transformations)
    if latex:
        from sympy.parsing.latex import parse_latex
        e = parse_latex(s)
        if local:
            e = e.subs({sp.Symbol(k): v for k, v in local.items() if isinstance(v, sp.Symbol)})
        return e
    s = str(s).strip().replace("−", "-").replace("×", "*").replace("·", "*")
    tr = standard_transformations + (convert_xor, implicit_multiplication_application)
    ns = {"oo": sp.oo, "pi": sp.pi, "E": sp.E, "I": sp.I, "inf": sp.oo}
    ns.update(local or {})
    return parse_expr(s, local_dict=ns, transformations=tr, evaluate=True)


def symbols_for(a: dict, assume: str = "none") -> dict:
    """Pre-declare common one-letter symbols with the requested assumption."""
    import sympy as sp
    kw = {"real": {"real": True}, "positive": {"positive": True}}.get(assume or "none", {})
    if not kw:
        return {}
    return {n: sp.Symbol(n, **kw) for n in "abcdhkmnpqrstuvwxyz"}


def new_figure(theme_name: str | None, w: float = 6, h: float = 4):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from cycler import cycler
    t = theme(theme_name)
    plt.rcParams.update({
        "svg.fonttype": "path", "font.size": 10, "axes.prop_cycle": cycler(color=t["cycle"]),
        "figure.facecolor": t["bg"], "axes.facecolor": t["bg"], "savefig.facecolor": t["bg"],
        "text.color": t["fg"], "axes.labelcolor": t["fg"], "axes.edgecolor": t["fg"],
        "xtick.color": t["fg"], "ytick.color": t["fg"], "grid.color": t["grid"], "legend.frameon": False,
        "axes.spines.top": False, "axes.spines.right": False, "lines.linewidth": 1.8,
    })
    fig, ax = plt.subplots(figsize=(w, h))
    ax.grid(True, linewidth=0.6)
    return fig, ax


def fig_svg(fig, name: str = "figure.svg") -> dict:
    import matplotlib.pyplot as plt
    buf = io.StringIO()
    fig.tight_layout()
    fig.savefig(buf, format="svg")
    plt.close(fig)
    return {"name": name, "mime": "image/svg+xml", "text": buf.getvalue()}
