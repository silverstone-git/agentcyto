"""Symbolic and numerical maths tools: math_sympy, verify_integral, ode_ivp, numerics, units."""
from __future__ import annotations

import random

from common import ToolError, fig_svg, new_figure, parse, symbols_for


def _sym(name: str, assume: str = "none"):
    import sympy as sp
    kw = {"real": {"real": True}, "positive": {"positive": True}}.get(assume or "none", {})
    return sp.Symbol(name, **kw)


def _out(e) -> dict:
    import sympy as sp
    d = {"result": sp.sstr(e), "latex": sp.latex(e)}
    try:
        if getattr(e, "is_number", False) and e.is_number:
            d["numeric"] = str(sp.N(e, 15))
    except Exception:
        pass
    return d


def _eq(s: str, local: dict, latex: bool = False):
    import sympy as sp
    if "==" in s:
        lhs, rhs = s.split("==", 1)
    elif "=" in s and not any(op in s for op in ("<=", ">=", "!=")):
        lhs, rhs = s.split("=", 1)
    else:
        return parse(s, local, latex)
    return sp.Eq(parse(lhs, local, latex), parse(rhs, local, latex))


def math_sympy(a: dict) -> dict:
    import sympy as sp
    op = a["op"]
    latex = bool(a.get("latex_input"))
    assume = a.get("assume") or "none"
    var_names = [v.strip() for v in (a.get("var") or "x").split(",") if v.strip()]
    local = symbols_for(a, assume)
    vars_ = [local.setdefault(n, _sym(n, assume)) for n in var_names]
    x = vars_[0]

    if op == "dsolve":
        f = sp.Function("f")
        local.setdefault("f", f)
        for nm in ("g", "y", "u"):
            local.setdefault(nm, sp.Function(nm))
        eq = _eq(a["expr"], local, latex)
        ics = None
        if a.get("ics"):
            ics = {parse(k, local): parse(str(v), local) for k, v in a["ics"].items()}
        sol = sp.dsolve(eq, ics=ics) if ics else sp.dsolve(eq)
        sols = sol if isinstance(sol, list) else [sol]
        checks = []
        for s in sols:
            try:
                checks.append(sp.checkodesol(eq, s)[0])
            except Exception:
                checks.append(None)
        return {"solutions": [_out(s) for s in sols], "verified": checks}

    if op == "solve":
        eqs = [_eq(s, local, latex) for s in (a.get("exprs") or [a["expr"]])]
        sol = sp.solve(eqs if len(eqs) > 1 else eqs[0], vars_ if len(vars_) > 1 or len(eqs) > 1 else x, dict=True)
        return {"solutions": [{str(k): _out(v) for k, v in s.items()} for s in sol], "count": len(sol)}

    e = parse(a["expr"], local, latex)
    if op == "simplify":
        return _out(sp.simplify(e))
    if op == "expand":
        return _out(sp.expand(e))
    if op == "factor":
        return _out(sp.factor(e))
    if op == "latex":
        return _out(e)
    if op == "evalf":
        return {"result": str(sp.N(e, int(a.get("digits") or 15)))}
    if op == "diff":
        return _out(sp.simplify(sp.diff(e, x, int(a.get("order") or 1))))
    if op == "integrate":
        if a.get("lower") is not None and a.get("upper") is not None:
            lo, hi = parse(a["lower"], local), parse(a["upper"], local)
            r = sp.integrate(e, (x, lo, hi))
            d = _out(sp.simplify(r))
            d["definite"] = True
            if isinstance(r, sp.Integral) or r.has(sp.Integral):
                d["note"] = "no closed form; use numerics op=quad"
            return d
        r = sp.integrate(e, x)
        d = _out(r)
        d["note"] = "add + C"
        if r.has(sp.Integral):
            d["note"] = "SymPy found no closed form (result still contains an Integral)"
        return d
    if op == "limit":
        p = parse(a.get("point") or "0", local)
        return _out(sp.limit(e, x, p, a.get("direction") or "+-"))
    if op == "series":
        p = parse(a.get("point") or "0", local)
        return _out(sp.series(e, x, p, int(a.get("order") or 6)))
    if op == "equiv":
        e2 = parse(a["expr2"], local, latex)
        diff = sp.simplify(e - e2)
        symbolic = diff == 0
        # numeric spot checks at random points (catches cases simplify can't close)
        free = sorted((e.free_symbols | e2.free_symbols), key=str)
        rng = random.Random(7)
        numeric, tested = True, 0
        for _ in range(8):
            subs = {s: sp.Rational(rng.randint(5, 95), 37) for s in free}
            try:
                v1, v2 = complex(sp.N(e.subs(subs))), complex(sp.N(e2.subs(subs)))
            except Exception:
                continue
            tested += 1
            if abs(v1 - v2) > 1e-9 * max(1.0, abs(v1), abs(v2)):
                numeric = False
                break
        return {"equivalent": bool(symbolic) or (numeric and tested > 0), "symbolic": bool(symbolic),
                "numeric_points_agree": numeric, "points_tested": tested, "difference": sp.sstr(diff)}
    raise ToolError(f"unknown op {op}")


def verify_integral(a: dict) -> dict:
    import mpmath
    import sympy as sp
    local = symbols_for(a)
    x = local.setdefault(a.get("var") or "x", sp.Symbol(a.get("var") or "x"))
    f = parse(a["f"], local)
    tol = float(a.get("rel_tol") or 1e-9)
    out: dict = {}
    if a.get("F"):
        F = parse(a["F"], local)
        d = sp.simplify(sp.diff(F, x) - f)
        rng = random.Random(11)
        pts = []
        for _ in range(10):
            xv = sp.Rational(rng.randint(-300, 300), 97)
            try:
                lhs = complex(sp.N(sp.diff(F, x).subs(x, xv)))
                rhs = complex(sp.N(f.subs(x, xv)))
            except Exception:
                continue
            if any(map(lambda z: z != z, (lhs.real, rhs.real))):
                continue
            pts.append(abs(lhs - rhs) <= 1e-8 * max(1.0, abs(lhs), abs(rhs)))
        out["antiderivative"] = {"correct": d == 0 or (bool(pts) and all(pts)), "symbolic": d == 0,
                                 "points_checked": len(pts), "points_ok": sum(pts),
                                 "dF_minus_f": sp.sstr(d)}
    if a.get("lower") is not None and a.get("upper") is not None:
        lo, hi = parse(a["lower"], local), parse(a["upper"], local)
        exact = None
        try:
            r = sp.integrate(f, (x, lo, hi))
            if not r.has(sp.Integral):
                exact = sp.simplify(r)
        except Exception:
            pass
        mpmath.mp.dps = 30
        fn = sp.lambdify(x, f, "mpmath")
        conv = lambda v: mpmath.inf if v == sp.oo else (-mpmath.inf if v == -sp.oo else mpmath.mpf(str(sp.N(v, 40))))
        try:
            num = mpmath.quad(fn, [conv(lo), conv(hi)])
            num_s = mpmath.nstr(num, 20)
        except Exception as e:  # noqa: BLE001
            num, num_s = None, f"quadrature failed: {e}"
        d = {"exact": sp.sstr(exact) if exact is not None else None,
             "exact_latex": sp.latex(exact) if exact is not None else None,
             "exact_numeric": str(sp.N(exact, 20)) if exact is not None else None, "numeric": num_s}
        if exact is not None and num is not None:
            ev = complex(sp.N(exact, 25))
            d["methods_agree"] = abs(ev - complex(num)) <= 1e-12 * max(1.0, abs(ev))
        if a.get("value") is not None:
            claim = complex(sp.N(parse(str(a["value"]), local), 25))
            ref = complex(sp.N(exact, 25)) if exact is not None else (complex(num) if num is not None else None)
            d["claimed"] = str(a["value"])
            d["claim_correct"] = None if ref is None else abs(claim - ref) <= tol * max(1.0, abs(ref))
        out["definite"] = d
    if not out:
        raise ToolError("give F (antiderivative) and/or lower+upper (definite integral)")
    return out


def ode_ivp(a: dict) -> dict:
    import numpy as np
    import sympy as sp
    from scipy.integrate import solve_ivp
    names = list(a["rhs"].keys())
    params = a.get("params") or {}
    local = {n: sp.Symbol(n) for n in names + ["t"] + list(params)}
    t = local["t"]
    exprs = [parse(str(a["rhs"][n]), local).subs({local[k]: v for k, v in params.items()}) for n in names]
    fn = sp.lambdify([t, [local[n] for n in names]], exprs, "numpy")
    y0 = [float(a["y0"][n]) for n in names]
    t0, t1 = map(float, a["t_span"])
    t_eval = a.get("t_eval") or list(np.linspace(t0, t1, 11))
    dense = np.linspace(t0, t1, 400) if a.get("plot") else None
    ev = sorted(set(map(float, t_eval)) | (set(dense.tolist()) if dense is not None else set()))
    sol = solve_ivp(lambda tt, yy: np.asarray(fn(tt, yy), dtype=float), (t0, t1), y0, method=a.get("method") or "RK45",
                    t_eval=ev, rtol=float(a.get("rtol") or 1e-9), atol=float(a.get("atol") or 1e-12))
    if not sol.success:
        raise ToolError(f"solver failed: {sol.message}")
    want = set(map(float, t_eval))
    rows = [{"t": float(tt), **{n: float(sol.y[i][k]) for i, n in enumerate(names)}}
            for k, tt in enumerate(sol.t) if float(tt) in want]
    out = {"values": rows, "final": {n: float(sol.y[i][-1]) for i, n in enumerate(names)},
           "nfev": int(sol.nfev), "method": a.get("method") or "RK45", "status": sol.message}
    if a.get("plot"):
        fig, ax = new_figure(a.get("theme"), 6, 3.6)
        for i, n in enumerate(names):
            ax.plot(sol.t, sol.y[i], label=n)
        ax.set_xlabel("t")
        ax.legend()
        out["_artifacts"] = [fig_svg(fig, "ode.svg")]
    return out


def numerics(a: dict) -> dict:
    import numpy as np
    import sympy as sp
    op = a["op"]
    if op in ("linsolve", "eig", "det", "inv"):
        A = np.array(a["A"], dtype=float)
        if op == "linsolve":
            x, res, rank, sv = np.linalg.lstsq(A, np.array(a["rhs"], dtype=float), rcond=None)
            return {"x": x.tolist(), "rank": int(rank), "condition_number": float(np.linalg.cond(A))}
        if op == "det":
            return {"det": float(np.linalg.det(A))}
        if op == "inv":
            return {"inverse": np.linalg.inv(A).tolist()}
        w, v = np.linalg.eig(A)
        conv = lambda z: [complex(c).real if abs(complex(c).imag) < 1e-12 else str(complex(c)) for c in z]
        return {"eigenvalues": conv(w), "eigenvectors_columns": [conv(col) for col in v.T]}

    params = a.get("params") or {}
    names = [v.strip() for v in (a.get("var") or "x").split(",") if v.strip()]
    local = {n: sp.Symbol(n) for n in names + list(params)}
    sub = {local[k]: v for k, v in params.items()}
    xs = [local[n] for n in names]
    if op == "nsolve":
        exprs = []
        for s in a["exprs"]:
            e = _eq(s, local)
            exprs.append((e.lhs - e.rhs) if isinstance(e, sp.Equality) else e)
        exprs = [e.subs(sub) for e in exprs]
        from scipy.optimize import root
        fn = sp.lambdify([xs], exprs, "numpy")
        r = root(lambda v: np.asarray(fn(v), dtype=float), a.get("x0") or [1.0] * len(xs))
        return {"x": dict(zip(names, map(float, r.x))), "success": bool(r.success), "message": r.message,
                "residual": float(np.max(np.abs(r.fun)))}
    e = parse(a["expr"], local).subs(sub)
    if op == "quad":
        from scipy.integrate import quad
        fn = sp.lambdify(xs[0], e, "numpy")
        conv = lambda s: float(sp.N(parse(str(s), local))) if str(s) not in ("oo", "-oo", "inf", "-inf") else \
            (np.inf if not str(s).startswith("-") else -np.inf)
        val, err = quad(fn, conv(a["a"]), conv(a["b"]), limit=200)
        return {"value": val, "abs_error_estimate": err}
    if op == "root":
        from scipy.optimize import brentq, newton
        fn = sp.lambdify(xs[0], e, "numpy")
        if a.get("bracket"):
            lo, hi = a["bracket"]
            r = brentq(fn, lo, hi, xtol=1e-14)
            return {"root": r, "method": "brentq", "f_at_root": float(fn(r))}
        r = newton(fn, (a.get("x0") or [1.0])[0], tol=1e-13, maxiter=200)
        return {"root": float(r), "method": "newton/secant", "f_at_root": float(fn(r))}
    if op == "minimize":
        from scipy.optimize import minimize
        fn = sp.lambdify([xs], e, "numpy")
        r = minimize(lambda v: float(fn(v)), a.get("x0") or [0.0] * len(xs), method="Nelder-Mead" if len(xs) == 1 else "BFGS")
        return {"x": dict(zip(names, map(float, r.x))), "fun": float(r.fun), "success": bool(r.success)}
    raise ToolError(f"unknown op {op}")


_ureg = None


def _u():
    global _ureg
    if _ureg is None:
        import pint
        _ureg = pint.UnitRegistry(autoconvert_offset_to_baseunit=True)
    return _ureg


def units(a: dict) -> dict:
    ureg = _u()
    op = a["op"]
    if op == "convert":
        q = ureg.Quantity(a["quantity"].replace("^", "**"))
        r = q.to(a["to"].replace("^", "**"))
        return {"value": float(r.magnitude), "unit": f"{r.units:~P}", "text": f"{r:~P}"}
    if op == "dims":
        q = ureg.Quantity(a["quantity"].replace("^", "**"))
        return {"dimensionality": str(q.dimensionality), "si": f"{q.to_base_units():~P}"}
    if op == "check":
        import sympy as sp
        vars_ = a.get("vars") or {}
        local = {k: sp.Symbol(k) for k in vars_}
        e = parse(a["expr"], local)
        import math
        qmath = {"sqrt": lambda q: q ** 0.5, "pi": math.pi, "E": math.e}
        fn = sp.lambdify(list(local.values()), e, [qmath, "math"])
        q = fn(*[ureg.Quantity(1, str(vars_[k]).replace("^", "**")) for k in local])
        if not hasattr(q, "dimensionality"):
            q = ureg.Quantity(q, "dimensionless")
        out = {"dimensionality": str(q.dimensionality), "si": f"{q.to_base_units().units:~P}"}
        if a.get("expect"):
            exp = ureg.Quantity(1, a["expect"].replace("^", "**"))
            out["expect"] = a["expect"]
            out["expect_dimensionality"] = str(exp.dimensionality)
            out["matches"] = q.dimensionality == exp.dimensionality
        return out
    raise ToolError(f"unknown op {op}")
