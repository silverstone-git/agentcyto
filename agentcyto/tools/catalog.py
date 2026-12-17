"""Tool manifest: what each compute tool does, its inputs, and what it costs.

The manifest is what a model sees (REST `GET /tools`, MCP `tools/list`), so every description says what the
tool is for and its cost tier, letting the model decide whether a call is worth it:

    T1  instant   < 1 s,  < 150 MB  call freely inside a tool loop
    T2  heavy     1-15 s, < 500 MB  call when the check matters; say so to the user if slow
    T3  render    15-120 s          queued, one at a time (not in this image yet: Manim, Playwright)

`measured` numbers come from bench.py on the box (1 vCPU ARM64, 2026-12-15) and are filled in from
bench.json when present; `est_*` are the design estimates.
"""
from __future__ import annotations

import json
import os

_EXPR = "SymPy syntax (x**2, sin(x), exp(-x), sqrt(2), pi, E, oo). '^' also means power; implicit multiplication '2x' is allowed."

TOOLS: list[dict] = [
    {
        "name": "math_sympy",
        "tier": "T1", "est_ms": 400, "est_rss_mb": 90, "timeout_s": 10,
        "description": "Exact symbolic maths with SymPy: simplify, expand, factor, diff, integrate (indefinite or "
                       "definite), limit, series, solve (equations or systems), dsolve (ODEs), equiv (are two "
                       "expressions equal?), evalf, latex. Use it to verify a derivation step or an answer key "
                       "instead of trusting mental algebra. " + _EXPR,
        "input_schema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["simplify", "expand", "factor", "diff", "integrate", "limit",
                                                  "series", "solve", "dsolve", "equiv", "evalf", "latex"]},
                "expr": {"type": "string", "description": "Expression. For solve: one equation 'lhs = rhs' or an expression = 0. For dsolve: e.g. \"f(x).diff(x,2) + f(x) = sin(x)\"."},
                "exprs": {"type": "array", "items": {"type": "string"}, "description": "solve: a system of equations."},
                "expr2": {"type": "string", "description": "equiv: the second expression."},
                "var": {"type": "string", "description": "Variable (default x). solve: comma-separated unknowns."},
                "order": {"type": "integer", "description": "diff: derivative order; series: number of terms (default 6)."},
                "lower": {"type": "string", "description": "integrate: lower limit (makes it definite)."},
                "upper": {"type": "string", "description": "integrate: upper limit."},
                "point": {"type": "string", "description": "limit / series: the point (default 0; 'oo' for infinity)."},
                "direction": {"type": "string", "enum": ["+", "-", "+-"], "description": "limit direction."},
                "ics": {"type": "object", "description": "dsolve initial conditions, e.g. {\"f(0)\": \"1\", \"f(x).diff(x).subs(x,0)\": \"0\"}."},
                "assume": {"type": "string", "enum": ["none", "real", "positive"], "description": "Assumption for all symbols (default none)."},
                "digits": {"type": "integer", "description": "evalf precision (default 15)."},
                "latex_input": {"type": "boolean", "description": "Parse expr/expr2 as LaTeX instead of SymPy syntax."},
            },
            "required": ["op", "expr"],
        },
        "example": {"op": "integrate", "expr": "x*exp(-x)", "lower": "0", "upper": "oo"},
    },
    {
        "name": "verify_integral",
        "tier": "T1", "est_ms": 500, "est_rss_mb": 100, "timeout_s": 15,
        "description": "Check a claimed integral two independent ways. Indefinite: is d/dx F == f (symbolically and "
                       "at random points)? Definite: compare the claimed value with SymPy's exact result and an "
                       "adaptive numerical quadrature (mpmath, 30 digits). Use for answer keys and NAT values. " + _EXPR,
        "input_schema": {
            "type": "object",
            "properties": {
                "f": {"type": "string", "description": "Integrand."},
                "F": {"type": "string", "description": "Claimed antiderivative (indefinite check)."},
                "var": {"type": "string", "description": "Variable (default x)."},
                "lower": {"type": "string"}, "upper": {"type": "string"},
                "value": {"type": "string", "description": "Claimed value of the definite integral (number or exact expression)."},
                "rel_tol": {"type": "number", "description": "Relative tolerance (default 1e-9)."},
            },
            "required": ["f"],
        },
        "example": {"f": "x*cos(x)", "F": "x*sin(x) + cos(x)"},
    },
    {
        "name": "ode_ivp",
        "tier": "T1", "est_ms": 700, "est_rss_mb": 110, "timeout_s": 20,
        "description": "Solve an initial-value problem numerically (SciPy solve_ivp: RK45, DOP853, Radau, BDF, LSODA). "
                       "Give first-order equations dy/dt = rhs for each state variable (rewrite higher-order ODEs as "
                       "systems). Returns values at requested times, final state, solver stats, and optionally an SVG "
                       "plot. Use to check a closed-form solution or get a numerical answer. " + _EXPR,
        "input_schema": {
            "type": "object",
            "properties": {
                "rhs": {"type": "object", "description": "State variable -> right-hand side in t and the state variables, e.g. {\"x\": \"v\", \"v\": \"-x - 0.1*v\"}."},
                "y0": {"type": "object", "description": "Initial values, e.g. {\"x\": 1, \"v\": 0}."},
                "t_span": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                "t_eval": {"type": "array", "items": {"type": "number"}, "description": "Times to report (default: 11 evenly spaced)."},
                "params": {"type": "object", "description": "Named constants used in rhs."},
                "method": {"type": "string", "enum": ["RK45", "DOP853", "Radau", "BDF", "LSODA"]},
                "rtol": {"type": "number"}, "atol": {"type": "number"},
                "plot": {"type": "boolean", "description": "Return an SVG plot of the states against t."},
                "theme": {"type": "string", "enum": ["light", "dark"]},
            },
            "required": ["rhs", "y0", "t_span"],
        },
        "example": {"rhs": {"x": "v", "v": "-x"}, "y0": {"x": 1, "v": 0}, "t_span": [0, 3.14159265]},
    },
    {
        "name": "numerics",
        "tier": "T1", "est_ms": 500, "est_rss_mb": 100, "timeout_s": 15,
        "description": "Numerical methods (SciPy/NumPy): quad (definite integral, infinite limits ok), root (scalar "
                       "root by bracket or start point), nsolve (system of nonlinear equations), minimize, linsolve "
                       "(Ax=b), eig (eigenvalues/vectors), det, inv. Use when an exact answer is not needed or not "
                       "available. " + _EXPR,
        "input_schema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["quad", "root", "nsolve", "minimize", "linsolve", "eig", "det", "inv"]},
                "expr": {"type": "string", "description": "quad/root/minimize: the function."},
                "exprs": {"type": "array", "items": {"type": "string"}, "description": "nsolve: equations (each = 0 or 'lhs = rhs')."},
                "var": {"type": "string", "description": "Variable(s), comma-separated (default x)."},
                "a": {"type": "string"}, "b": {"type": "string"},
                "bracket": {"type": "array", "items": {"type": "number"}},
                "x0": {"type": "array", "items": {"type": "number"}},
                "params": {"type": "object"},
                "A": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
                "rhs": {"type": "array", "items": {"type": "number"}},
            },
            "required": ["op"],
        },
        "example": {"op": "quad", "expr": "exp(-x**2)", "a": "-oo", "b": "oo"},
    },
    {
        "name": "units",
        "tier": "T1", "est_ms": 400, "est_rss_mb": 70, "timeout_s": 10,
        "description": "Units and dimensional analysis (Pint). convert: '9.8 m/s^2' to 'ft/s^2'. check: give each "
                       "variable's unit and a formula; returns the formula's dimensions and whether they match an "
                       "expected unit (catches distractors with the wrong dimensions). dims: dimensions of a unit "
                       "expression.",
        "input_schema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["convert", "check", "dims"]},
                "quantity": {"type": "string", "description": "convert: e.g. '3 kWh'; dims: e.g. 'N*m/s'."},
                "to": {"type": "string", "description": "convert: target unit."},
                "expr": {"type": "string", "description": "check: formula in the variables, e.g. '0.5*m*v**2'."},
                "vars": {"type": "object", "description": "check: variable -> unit, e.g. {\"m\": \"kg\", \"v\": \"m/s\"}."},
                "expect": {"type": "string", "description": "check: the unit the formula should have, e.g. 'J'."},
            },
            "required": ["op"],
        },
        "example": {"op": "check", "expr": "0.5*m*v**2", "vars": {"m": "kg", "v": "m/s"}, "expect": "J"},
    },
    {
        "name": "spice",
        "tier": "T1", "est_ms": 300, "est_rss_mb": 40, "timeout_s": 20,
        "description": "Simulate a circuit with ngspice (batch). Give a SPICE netlist (R, C, L, V, I, D, Q, M, E/F/G/H "
                       "sources, .model lines) and one analysis: '.op' (DC operating point: every node voltage and "
                       "source current), '.dc', '.tran', or '.ac'. Returns the vectors (downsampled) and optionally an "
                       "SVG plot. Use to verify node voltages, currents, Thevenin values, transients and frequency "
                       "responses in electronics/physics questions. .control blocks are not allowed.",
        "input_schema": {
            "type": "object",
            "properties": {
                "netlist": {"type": "string", "description": "Elements and .model lines; ground is node 0."},
                "analysis": {"type": "string", "description": "e.g. '.op', '.tran 10u 5m', '.ac dec 20 10 1meg', '.dc V1 0 5 0.1'."},
                "vectors": {"type": "array", "items": {"type": "string"}, "description": "Vectors to return, e.g. ['v(out)', 'i(v1)'] (default: all)."},
                "max_points": {"type": "integer", "description": "Downsample sweeps to this many points (default 50)."},
                "plot": {"type": "boolean"},
                "theme": {"type": "string", "enum": ["light", "dark"]},
            },
            "required": ["netlist", "analysis"],
        },
        "example": {"netlist": "V1 in 0 10\nR1 in out 1k\nR2 out 0 3k", "analysis": ".op"},
    },
    {
        "name": "chem_molecule",
        "tier": "T1", "est_ms": 400, "est_rss_mb": 90, "timeout_s": 10,
        "description": "Cheminformatics with RDKit: from SMILES (or InChI) get canonical SMILES, molecular formula, "
                       "average and exact mass, InChI/InChIKey, formal charge, H-bond donors/acceptors, rings and "
                       "aromatic rings, rotatable bonds, logP, TPSA, stereocentres with CIP R/S labels, double bonds "
                       "with E/Z, and a 2D skeletal-structure SVG. Use to check structures, isomer counts and "
                       "stereochemistry in organic chemistry questions. No name lookup (no network).",
        "input_schema": {
            "type": "object",
            "properties": {
                "smiles": {"type": "string"},
                "inchi": {"type": "string"},
                "svg": {"type": "boolean", "description": "Return a 2D depiction (default true)."},
                "theme": {"type": "string", "enum": ["light", "dark"]},
                "width": {"type": "integer"}, "height": {"type": "integer"},
                "isomers": {"type": "boolean", "description": "Also enumerate stereoisomers (up to 32)."},
            },
        },
        "example": {"smiles": "C[C@H](N)C(=O)O"},
    },
    {
        "name": "chem_balance",
        "tier": "T1", "est_ms": 400, "est_rss_mb": 80, "timeout_s": 10,
        "description": "Balance a chemical equation exactly (atoms and charge, smallest integer coefficients), including "
                       "ionic/redox equations with e-. Write charges as Fe+3, Fe^3+, MnO4- or MnO4^-; hydrates with "
                       "'.' (CuSO4.5H2O). Example: 'MnO4^- + Fe^2+ + H^+ -> Mn^2+ + Fe^3+ + H2O'.",
        "input_schema": {
            "type": "object",
            "properties": {"equation": {"type": "string", "description": "'reactants -> products' ('=' also accepted)."}},
            "required": ["equation"],
        },
        "example": {"equation": "MnO4^- + Fe^2+ + H^+ -> Mn^2+ + Fe^3+ + H2O"},
    },
    {
        "name": "bio_seq",
        "tier": "T1", "est_ms": 400, "est_rss_mb": 70, "timeout_s": 15,
        "description": "Molecular biology with Biopython: translate (any NCBI codon table), transcribe, "
                       "reverse_complement, gc (GC content), mw (molecular weight), orfs (open reading frames on both "
                       "strands), align (global/local pairwise alignment with score), digest (restriction enzyme "
                       "cut positions and fragment sizes). For NEET/CUET biology and life-science questions.",
        "input_schema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["translate", "transcribe", "reverse_complement", "gc", "mw", "orfs", "align", "digest"]},
                "seq": {"type": "string"},
                "seq2": {"type": "string", "description": "align: second sequence."},
                "kind": {"type": "string", "enum": ["dna", "rna", "protein"], "description": "mw/align: sequence type (default dna)."},
                "table": {"type": "integer", "description": "translate/orfs: NCBI codon table id (default 1)."},
                "to_stop": {"type": "boolean"},
                "min_len": {"type": "integer", "description": "orfs: minimum protein length (default 30 aa)."},
                "mode": {"type": "string", "enum": ["global", "local"]},
                "enzymes": {"type": "array", "items": {"type": "string"}, "description": "digest: e.g. ['EcoRI', 'BamHI']."},
                "circular": {"type": "boolean"},
            },
            "required": ["op", "seq"],
        },
        "example": {"op": "translate", "seq": "ATGGCCATTGTAATGGGCCGCTGAAAGGGTGCCCGATAG"},
    },
    {
        "name": "plot",
        "tier": "T1", "est_ms": 900, "est_rss_mb": 120, "timeout_s": 20,
        "description": "Plot functions and/or data points to a clean SVG (Matplotlib, Outstagram light/dark palette). "
                       "Functions are SymPy expressions in one variable; data series are x/y arrays. Optional axis "
                       "labels, title, ranges, grid, vertical/horizontal reference lines and point annotations. For "
                       "question figures and tutor explanations.",
        "input_schema": {
            "type": "object",
            "properties": {
                "functions": {"type": "array", "items": {"type": "object", "properties": {
                    "expr": {"type": "string"}, "label": {"type": "string"}, "style": {"type": "string", "enum": ["solid", "dashed", "dotted"]}}}},
                "series": {"type": "array", "items": {"type": "object", "properties": {
                    "x": {"type": "array", "items": {"type": "number"}}, "y": {"type": "array", "items": {"type": "number"}},
                    "label": {"type": "string"}, "kind": {"type": "string", "enum": ["line", "scatter"]}}}},
                "var": {"type": "string"},
                "x_range": {"type": "array", "items": {"type": "number"}},
                "y_range": {"type": "array", "items": {"type": "number"}},
                "params": {"type": "object"},
                "title": {"type": "string"}, "xlabel": {"type": "string"}, "ylabel": {"type": "string"},
                "vlines": {"type": "array", "items": {"type": "number"}}, "hlines": {"type": "array", "items": {"type": "number"}},
                "annotate": {"type": "array", "items": {"type": "object", "properties": {
                    "x": {"type": "number"}, "y": {"type": "number"}, "text": {"type": "string"}}}},
                "theme": {"type": "string", "enum": ["light", "dark"]},
                "width": {"type": "number", "description": "Inches (default 6)."}, "height": {"type": "number"},
            },
        },
        "example": {"functions": [{"expr": "sin(x)/x", "label": "sinc"}], "x_range": [-15, 15]},
    },
    {
        "name": "circuit_svg",
        "tier": "T1", "est_ms": 600, "est_rss_mb": 100, "timeout_s": 15,
        "description": "Draw a circuit schematic or logic diagram as SVG with schemdraw, from a list of elements placed "
                       "in order (each continues from the previous one's end unless 'at' is given). Element types: any "
                       "schemdraw.elements name (Resistor, Capacitor, Inductor, Diode, LED, Zener, SourceV, SourceI, "
                       "Battery, Ground, Dot, Line, Switch, Lamp, Opamp, BjtNpn, BjtPnp, NFet, PFet, Transformer, "
                       "Meter variants via 'MeterV'/'MeterA', Arrow...) or schemdraw.logic (And, Or, Not, Nand, Nor, "
                       "Xor). Use 'id' to name an element and 'at': 'R1.end' (or .start, .center, or an anchor like "
                       "'Q1.base', 'U1.out') to branch from it; 'push'/'pop' entries save/restore the drawing position.",
        "input_schema": {
            "type": "object",
            "properties": {
                "elements": {"type": "array", "items": {"type": "object", "properties": {
                    "type": {"type": "string"}, "id": {"type": "string"},
                    "dir": {"type": "string", "enum": ["right", "left", "up", "down"]},
                    "label": {"type": "string"}, "loc": {"type": "string", "enum": ["top", "bottom", "left", "right"]},
                    "length": {"type": "number"}, "at": {"type": "string"}, "to": {"type": "string"},
                    "tox": {"type": "string"}, "toy": {"type": "string"}, "reverse": {"type": "boolean"},
                    "flip": {"type": "boolean"}, "theta": {"type": "number"}}}},
                "theme": {"type": "string", "enum": ["light", "dark"]},
                "unit": {"type": "number", "description": "Default element length (default 3)."},
                "fontsize": {"type": "number"},
            },
            "required": ["elements"],
        },
        "example": {"elements": [
            {"type": "SourceV", "dir": "up", "label": "10 V", "id": "V1"},
            {"type": "Resistor", "dir": "right", "label": "1 kΩ"},
            {"type": "Resistor", "dir": "down", "label": "3 kΩ"},
            {"type": "Line", "dir": "left", "to": "V1.start"}]},
    },
    {
        "name": "latex_check",
        "tier": "T1", "est_ms": 600, "est_rss_mb": 80, "timeout_s": 15,
        "description": "Validate LaTeX maths with the real KaTeX parser (same version as the Outstagram web app, "
                       "0.16.22) before it is saved or shown. Give strings of text with $...$ / $$...$$ / \\(...\\) / "
                       "\\[...\\] delimiters (or pure maths with mode 'math'). Returns per-string errors with the "
                       "failing snippet and position, unbalanced delimiters, and KaTeX strict-mode warnings.",
        "input_schema": {
            "type": "object",
            "properties": {
                "items": {"type": "array", "items": {"type": "string"}},
                "mode": {"type": "string", "enum": ["text", "math"], "description": "text (default): find delimited maths; math: each item is one formula."},
                "macros": {"type": "object", "description": "Extra macros, e.g. {\"\\\\R\": \"\\\\mathbb{R}\"}."},
            },
            "required": ["items"],
        },
        "example": {"items": ["Area is $\\pi r^2$ and $\\frac{1}{2$ is broken."]},
    },
    {
        "name": "typst_render",
        "tier": "T1", "est_ms": 800, "est_rss_mb": 90, "timeout_s": 20,
        "description": "Compile a Typst document to SVG (first page, or all pages) or PDF. Typst covers maths "
                       "($ x^2 $), tables, and diagrams (no packages: offline), and compiles in well under a second, "
                       "so it is the fast way to make a typeset figure, a formula image or a printable sheet. Set the "
                       "page size in the source, e.g. '#set page(width: auto, height: auto, margin: 8pt)'.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "format": {"type": "string", "enum": ["svg", "pdf"]},
                "pages": {"type": "string", "enum": ["first", "all"]},
            },
            "required": ["source"],
        },
        "example": {"source": "#set page(width: auto, height: auto, margin: 8pt)\n$ integral_0^oo e^(-x^2) dif x = sqrt(pi)/2 $"},
    },
    {
        "name": "tikz_render",
        "tier": "T2", "est_ms": 2500, "est_rss_mb": 200, "timeout_s": 60,
        "description": "Compile TikZ to SVG/PNG/PDF with real LaTeX: plain TikZ, circuitikz (circuits), tikz-feynman "
                       "(Feynman diagrams, lualatex automatic layout), pgfplots (2D/3D plots). Pass a bare picture body, a "
                       "tikzpicture/circuitikz environment or a whole document; packages are added automatically when "
                       "the source uses them. Use for textbook-quality physics/chemistry/maths figures.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "TikZ code, an environment, or a full LaTeX document."},
                "packages": {"type": "array", "items": {"type": "string"},
                             "description": "Extra packages, e.g. [\"siunitx\", \"chemfig\"]."},
                "engine": {"type": "string", "enum": ["pdflatex", "lualatex"]},
                "format": {"type": "string", "enum": ["svg", "png", "pdf", "both"], "description": "both = svg + png"},
                "dpi": {"type": "integer", "description": "PNG resolution (default 200, max 400)."},
            },
            "required": ["source"],
        },
        "example": {"source": "\\draw[->] (0,0) -- (2,0) node[right] {$x$};\n\\draw[->] (0,0) -- (0,2) node[above] {$y$};\n"
                              "\\draw[thick,blue] (0,0) parabola (1.5,1.8);"},
    },
    {
        "name": "python_exec",
        "tier": "T2", "est_ms": 2000, "est_rss_mb": 250, "timeout_s": 60,
        "description": "Run a Python 3.12 script in an isolated sandbox (no network, read-only system, 60 s, ~1 GB) "
                       "with numpy, scipy, sympy, mpmath, pint, matplotlib, rdkit, biopython and schemdraw installed. "
                       "Print results to stdout; files written to the working directory (svg, png, csv, json, txt) "
                       "come back as artifacts. Use for computations the other tools don't cover: Monte Carlo, custom "
                       "numerical schemes, simulations, data fitting.",
        "input_schema": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "timeout_s": {"type": "number", "description": "Up to 60 (default 30)."},
                "stdin": {"type": "string"},
            },
            "required": ["code"],
        },
        "example": {"code": "import numpy as np\nrng=np.random.default_rng(0)\np=rng.random((200000,2))\nprint(4*np.mean((p**2).sum(1)<1))"},
    },
]

BY_NAME = {t["name"]: t for t in TOOLS}

_BENCH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bench.json")


def manifest() -> list[dict]:
    measured = {}
    if os.path.exists(_BENCH):
        try:
            measured = json.load(open(_BENCH, encoding="utf-8"))
        except (OSError, ValueError):
            measured = {}
    out = []
    for t in TOOLS:
        d = {k: v for k, v in t.items()}
        if t["name"] in measured:
            d["measured"] = measured[t["name"]]
        out.append(d)
    return out


def cost_line(t: dict) -> str:
    m = t.get("measured") or {}
    ms = m.get("p50_ms", t["est_ms"])
    rss = m.get("peak_rss_mb", t["est_rss_mb"])
    src = "measured" if m else "estimated"
    return f"[cost {t['tier']}: ~{ms} ms, ~{rss} MB ({src}); timeout {t['timeout_s']} s]"
