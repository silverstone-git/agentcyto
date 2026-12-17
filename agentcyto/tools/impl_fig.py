"""Figure, typesetting and code tools: plot, circuit_svg, latex_check, typst_render, tikz_render, python_exec."""
from __future__ import annotations

import base64
import os
import re
import subprocess
import sys

from common import ToolError, fig_svg, new_figure, parse, theme

TYPST = os.environ.get("TYPST_BIN", "typst")
KATEX_JS = os.environ.get("KATEX_JS", "/opt/katex/katex.min.js")


def plot(a: dict) -> dict:
    import numpy as np
    import sympy as sp
    var = a.get("var") or "x"
    params = a.get("params") or {}
    local = {var: sp.Symbol(var), **{k: sp.Symbol(k) for k in params}}
    x = local[var]
    lo, hi = (a.get("x_range") or [-10, 10])[:2]
    fig, ax = new_figure(a.get("theme"), float(a.get("width") or 6), float(a.get("height") or 4))
    xs = np.linspace(float(lo), float(hi), 1200)
    styles = {"solid": "-", "dashed": "--", "dotted": ":"}
    for f in a.get("functions") or []:
        e = parse(f["expr"], local).subs({local[k]: v for k, v in params.items()})
        fn = sp.lambdify(x, e, "numpy")
        with np.errstate(all="ignore"):
            ys = np.asarray(fn(xs), dtype=complex) * np.ones_like(xs)
        ys = np.where(np.abs(ys.imag) < 1e-12, ys.real, np.nan)
        # break the line at poles (huge jumps) instead of drawing vertical spikes
        jump = np.abs(np.diff(ys, prepend=ys[0]))
        finite = ys[np.isfinite(ys)]
        if finite.size:
            spread = np.nanpercentile(np.abs(finite), 95) + 1e-9
            ys = np.where(jump > 20 * spread, np.nan, ys)
        ax.plot(xs, ys, styles.get(f.get("style") or "solid", "-"), label=f.get("label") or f"${sp.latex(e)}$")
    for s in a.get("series") or []:
        if (s.get("kind") or "line") == "scatter":
            ax.scatter(s["x"], s["y"], s=16, label=s.get("label"))
        else:
            ax.plot(s["x"], s["y"], marker="o", markersize=3, label=s.get("label"))
    fg = theme(a.get("theme"))["fg"]
    for v in a.get("vlines") or []:
        ax.axvline(v, color=fg, linewidth=0.8, linestyle="--", alpha=0.6)
    for v in a.get("hlines") or []:
        ax.axhline(v, color=fg, linewidth=0.8, linestyle="--", alpha=0.6)
    for an in a.get("annotate") or []:
        ax.annotate(an["text"], (an["x"], an["y"]), textcoords="offset points", xytext=(6, 6))
        ax.plot([an["x"]], [an["y"]], "o", color=fg, markersize=3)
    ax.axhline(0, color=fg, linewidth=0.6)
    ax.axvline(0, color=fg, linewidth=0.6) if float(lo) < 0 < float(hi) else None
    if a.get("y_range"):
        ax.set_ylim(*a["y_range"][:2])
    ax.set_xlim(float(lo), float(hi))
    if a.get("title"):
        ax.set_title(a["title"])
    ax.set_xlabel(a.get("xlabel") or var)
    if a.get("ylabel"):
        ax.set_ylabel(a["ylabel"])
    if any((f.get("label") or True) for f in (a.get("functions") or []) + (a.get("series") or [])):
        ax.legend()
    return {"ok": True, "_artifacts": [fig_svg(fig, "plot.svg")]}


def circuit_svg(a: dict) -> dict:
    import matplotlib
    matplotlib.use("Agg")
    import schemdraw
    import schemdraw.elements as elm
    from schemdraw import logic
    t = theme(a.get("theme"))
    schemdraw.config(unit=float(a.get("unit") or 3), fontsize=float(a.get("fontsize") or 12), color=t["fg"],
                     bgcolor=t["bg"] if a.get("theme") == "dark" else "none")
    named: dict = {}

    def ref(s: str):
        if "." not in s:
            raise ToolError(f"'{s}': use id.anchor, e.g. R1.end")
        nid, anchor = s.split(".", 1)
        if nid not in named:
            raise ToolError(f"unknown element id '{nid}'")
        try:
            return getattr(named[nid], anchor)
        except AttributeError:
            raise ToolError(f"element '{nid}' has no anchor '{anchor}' (try start, end, center)")

    with schemdraw.Drawing(show=False) as d:
        for i, spec in enumerate(a["elements"][:200]):
            typ = spec.get("type") or ""
            if typ == "push":
                d.push()
                continue
            if typ == "pop":
                d.pop()
                continue
            cls = getattr(elm, typ, None) or getattr(logic, typ, None)
            if cls is None or not isinstance(cls, type):
                raise ToolError(f"element {i}: unknown type '{typ}'")
            e = cls()
            if spec.get("at"):
                e = e.at(ref(spec["at"]))
            if spec.get("theta") is not None:
                e = e.theta(float(spec["theta"]))
            elif spec.get("dir"):
                e = getattr(e, spec["dir"])()
            if spec.get("length") is not None and hasattr(e, "length"):
                e = e.length(float(spec["length"]) * 1.0)
            if spec.get("to"):
                e = e.to(ref(spec["to"]))
            if spec.get("tox"):
                e = e.tox(ref(spec["tox"]))
            if spec.get("toy"):
                e = e.toy(ref(spec["toy"]))
            if spec.get("reverse"):
                e = e.reverse()
            if spec.get("flip"):
                e = e.flip()
            if spec.get("label"):
                e = e.label(spec["label"], loc=spec.get("loc") or "top")
            d += e
            if spec.get("id"):
                named[spec["id"]] = e
        svg = d.get_imagedata("svg")
    svg = svg.decode() if isinstance(svg, bytes) else svg
    return {"elements": len(a["elements"]), "_artifacts": [{"name": "circuit.svg", "mime": "image/svg+xml", "text": svg}]}


_DELIMS = [("$$", "$$", True), ("\\[", "\\]", True), ("\\(", "\\)", False), ("$", "$", False)]


def _find_math(text: str) -> tuple[list[tuple[str, bool, int]], list[str]]:
    """Return ([(tex, display, offset)], problems) for delimited maths in text (KaTeX auto-render rules)."""
    out, problems = [], []
    i, n = 0, len(text)
    while i < n:
        if text[i] == "\\" and i + 1 < n and text[i + 1] == "$":
            i += 2
            continue
        hit = None
        for l, r, disp in _DELIMS:
            if text.startswith(l, i):
                hit = (l, r, disp)
                break
        if not hit:
            i += 1
            continue
        l, r, disp = hit
        j = i + len(l)
        while True:
            k = text.find(r, j)
            if k < 0:
                problems.append(f"unclosed {l} at offset {i}: {text[i:i + 40]!r}")
                return out, problems
            if text[k - 1] == "\\" and r == "$":
                j = k + 1
                continue
            break
        out.append((text[i + len(l):k], disp, i))
        i = k + len(r)
    return out, problems


def latex_check(a: dict) -> dict:
    from py_mini_racer import MiniRacer
    ctx = MiniRacer()
    ctx.eval(open(KATEX_JS, encoding="utf-8").read())
    ctx.eval("""
    function check(tex, display, macros) {
      var warnings = [];
      try {
        katex.renderToString(tex, {displayMode: display, throwOnError: true, macros: macros,
          strict: function(code, msg) { warnings.push(code + ': ' + msg); return 'ignore'; }});
        return JSON.stringify({ok: true, warnings: warnings});
      } catch (e) {
        return JSON.stringify({ok: false, error: String(e.message || e), position: e.position === undefined ? null : e.position, warnings: warnings});
      }
    }""")
    import json
    macros = json.dumps(a.get("macros") or {})
    results = []
    all_ok = True
    for idx, item in enumerate(a["items"][:500]):
        if (a.get("mode") or "text") == "math":
            spans, problems = [(item, True, 0)], []
        else:
            spans, problems = _find_math(item)
        errs = [{"error": p} for p in problems]
        warns = []
        for tex, disp, off in spans:
            r = json.loads(ctx.eval(f"check({json.dumps(tex)}, {str(disp).lower()}, {macros})"))
            if not r["ok"]:
                pos = r.get("position")
                snippet = tex[max(0, (pos or 0) - 15):(pos or 0) + 15] if pos is not None else tex[:40]
                errs.append({"tex": tex[:200], "error": r["error"], "near": snippet, "offset": off})
            warns += r.get("warnings") or []
        ok = not errs
        all_ok &= ok
        results.append({"index": idx, "ok": ok, "math_spans": len(spans), "errors": errs, "warnings": warns[:10]})
    return {"all_ok": all_ok, "katex": ctx.eval("katex.version"), "results": results}


def typst_render(a: dict) -> dict:
    fmt = a.get("format") or "svg"
    open("main.typ", "w", encoding="utf-8").write(a["source"])
    out = "page-{p}.svg" if fmt == "svg" else "main.pdf"
    p = subprocess.run([TYPST, "compile", "--root", ".", "main.typ", out], capture_output=True, text=True, timeout=18)
    if p.returncode != 0:
        raise ToolError((p.stderr or p.stdout)[-3000:])
    arts = []
    if fmt == "svg":
        pages = sorted((f for f in os.listdir(".") if re.match(r"page-\d+\.svg$", f)), key=lambda f: int(re.findall(r"\d+", f)[0]))
        if (a.get("pages") or "first") == "first":
            pages = pages[:1]
        for f in pages[:20]:
            arts.append({"name": f, "mime": "image/svg+xml", "text": open(f, encoding="utf-8").read()})
    else:
        arts.append({"name": "main.pdf", "mime": "application/pdf", "base64": base64.b64encode(open("main.pdf", "rb").read()).decode()})
    return {"pages_returned": len(arts), "warnings": (p.stderr or "")[-1500:] or None, "_artifacts": arts}


_TIKZ_ENVS = ("tikzpicture", "circuitikz", "feynman")


def _tikz_document(src: str, packages: list[str]) -> str:
    """A bare picture (or picture body) -> a full standalone document; a full document passes through."""
    if "\\documentclass" in src:
        return src
    pk = {p.strip() for p in packages if re.fullmatch(r"[A-Za-z0-9-]+", p.strip() or "")}
    if "circuitikz" in src or "to[R" in src or "to[C" in src:
        pk.add("circuitikz")
    if "feynman" in src:
        pk.add("tikz-feynman")
    if "\\begin{axis}" in src or "\\addplot" in src:
        pk.add("pgfplots")
    lines = ["\\documentclass[tikz,border=4pt]{standalone}", "\\usepackage{amsmath,amssymb}"]
    for p in sorted(pk):
        if p == "tikz-feynman":
            lines.append("\\usepackage[compat=1.1.0]{tikz-feynman}")
        elif p == "pgfplots":
            lines.append("\\usepackage{pgfplots}\\pgfplotsset{compat=1.18}")
        elif p != "tikz":
            lines.append(f"\\usepackage{{{p}}}")
    lines.append("\\usetikzlibrary{arrows.meta,calc,positioning,decorations.pathmorphing,decorations.markings,3d,"
                 "shapes,patterns,angles,quotes}")
    body = src
    if not any(f"\\begin{{{e}}}" in src for e in _TIKZ_ENVS) and "\\feynmandiagram" not in src:
        body = "\\begin{tikzpicture}\n" + src + "\n\\end{tikzpicture}"
    return "\n".join(lines) + "\n\\begin{document}\n" + body + "\n\\end{document}\n"


def tikz_render(a: dict) -> dict:
    doc = _tikz_document(a["source"], a.get("packages") or [])
    engine = a.get("engine") or ("lualatex" if "tikz-feynman" in doc else "pdflatex")
    if engine not in ("pdflatex", "lualatex"):
        raise ToolError("engine must be pdflatex or lualatex")
    open("main.tex", "w", encoding="utf-8").write(doc)
    env = {**os.environ, "HOME": os.getcwd()}
    if engine == "lualatex":  # luaotfload must write its cache: copy the prebuilt one into this call's temp dir
        import shutil
        src = os.environ.get("TEXMFVAR", "/opt/texmf-var")
        if os.path.isdir(src):
            shutil.copytree(src, "texmf-var", dirs_exist_ok=True)
        env["TEXMFVAR"] = os.path.join(os.getcwd(), "texmf-var")
    p = subprocess.run([engine, "-interaction=nonstopmode", "-halt-on-error", "-no-shell-escape", "main.tex"],
                       capture_output=True, text=True, timeout=55, env=env)
    if p.returncode != 0 or not os.path.exists("main.pdf"):
        log = open("main.log", encoding="utf-8", errors="replace").read() if os.path.exists("main.log") else p.stdout
        errs = [ln for ln in log.splitlines() if ln.startswith("!") or ln.startswith("l.")]
        raise ToolError("LaTeX failed: " + ("\n".join(errs[:12]) or log[-2500:]))
    fmt = a.get("format") or "svg"
    arts = []
    if fmt in ("svg", "both"):
        subprocess.run(["pdftocairo", "-svg", "-f", "1", "-l", "1", "main.pdf", "main.svg"], check=True, timeout=20)
        arts.append({"name": "figure.svg", "mime": "image/svg+xml", "text": open("main.svg", encoding="utf-8").read()})
    if fmt in ("png", "both"):
        dpi = str(min(int(a.get("dpi") or 200), 400))
        subprocess.run(["pdftocairo", "-png", "-r", dpi, "-singlefile", "-f", "1", "main.pdf", "figure"], check=True, timeout=20)
        arts.append({"name": "figure.png", "mime": "image/png", "base64": base64.b64encode(open("figure.png", "rb").read()).decode()})
    if fmt == "pdf":
        arts.append({"name": "figure.pdf", "mime": "application/pdf", "base64": base64.b64encode(open("main.pdf", "rb").read()).decode()})
    return {"engine": engine, "_artifacts": arts}


_ART_EXT = {".svg": "image/svg+xml", ".png": "image/png", ".csv": "text/csv", ".json": "application/json",
            ".txt": "text/plain", ".pdf": "application/pdf"}


def python_exec(a: dict) -> dict:
    open("main.py", "w", encoding="utf-8").write(a["code"])
    timeout = min(float(a.get("timeout_s") or 30), 58)
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "MPLCONFIGDIR", "OPENBLAS_NUM_THREADS",
                                                        "OMP_NUM_THREADS", "MKL_NUM_THREADS", "PYTHONDONTWRITEBYTECODE")}
    env["MPLBACKEND"] = "Agg"
    try:
        p = subprocess.run([sys.executable, "-I", "main.py"], input=a.get("stdin") or "", capture_output=True, text=True,
                           timeout=timeout, env=env)
        rc, so, se, to = p.returncode, p.stdout, p.stderr, False
    except subprocess.TimeoutExpired as e:
        rc, so, se, to = None, (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or ""), \
            (e.stderr or b"").decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or ""), True
    arts = []
    for f in sorted(os.listdir(".")):
        ext = os.path.splitext(f)[1].lower()
        if f in ("main.py",) or ext not in _ART_EXT or len(arts) >= 10:
            continue
        data = open(f, "rb").read()
        if len(data) > 1_500_000:
            continue
        if ext in (".png", ".pdf"):
            arts.append({"name": f, "mime": _ART_EXT[ext], "base64": base64.b64encode(data).decode()})
        else:
            arts.append({"name": f, "mime": _ART_EXT[ext], "text": data.decode(errors="replace")})
    return {"exit_code": rc, "timed_out": to, "stdout": so[-20000:], "stderr": se[-8000:], "_artifacts": arts}
