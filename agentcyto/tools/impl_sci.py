"""Science tools: spice (ngspice), chem_molecule (RDKit), chem_balance (SymPy), bio_seq (Biopython)."""
from __future__ import annotations

import os
import re
import subprocess

from common import ToolError, fig_svg, new_figure, theme

NGSPICE = os.environ.get("NGSPICE_BIN", "ngspice")

# --------------------------------------------------------------------------- spice

_FORBIDDEN = re.compile(r"^\s*\.(control|endc|include|inc|lib|save|print|plot|probe|meas|measure|end)\b|^\s*(shell|system)\b",
                        re.I | re.M)


def _read_raw(path: str) -> tuple[list[str], list[list[complex]], str]:
    """Parse an ngspice ASCII rawfile (first plot). Returns (names, columns, plotname)."""
    lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
    names: list[str] = []
    nvars = npoints = 0
    plotname = ""
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("Plotname:"):
            plotname = ln.split(":", 1)[1].strip()
        elif ln.startswith("No. Variables:"):
            nvars = int(ln.split(":")[1])
        elif ln.startswith("No. Points:"):
            npoints = int(ln.split(":")[1])
        elif ln.startswith("Variables:"):
            for j in range(nvars):
                parts = lines[i + 1 + j].split()
                names.append(parts[1])
            i += nvars
        elif ln.startswith("Values:"):
            vals: list[list[complex]] = [[] for _ in names]
            tokens = " ".join(lines[i + 1:]).split()
            k = 0
            for _ in range(npoints):
                k += 1  # point index
                for v in range(nvars):
                    t = tokens[k]
                    k += 1
                    if "," in t:
                        re_, im = t.split(",")
                        vals[v].append(complex(float(re_), float(im)))
                    else:
                        vals[v].append(complex(float(t), 0))
            return names, vals, plotname
        i += 1
    raise ToolError("ngspice produced no data")


def spice(a: dict) -> dict:
    import numpy as np
    netlist = a["netlist"].strip()
    analysis = a["analysis"].strip()
    if _FORBIDDEN.search(netlist) or _FORBIDDEN.search(analysis):
        raise ToolError(".control/.include/.lib/.print/.end and shell lines are not allowed; give elements, .model, .param, .subckt and one analysis")
    if not re.match(r"^\.(op|dc|tran|ac)\b", analysis, re.I):
        raise ToolError("analysis must be .op, .dc, .tran or .ac")
    deck = f"* agentcyto spice\n{netlist}\n{analysis}\n.control\nset filetype=ascii\nset noaskquit\nrun\nwrite out.raw all\nquit\n.endc\n.end\n"
    open("deck.cir", "w").write(deck)
    p = subprocess.run([NGSPICE, "-b", "deck.cir"], capture_output=True, text=True, timeout=15)
    log = (p.stdout + p.stderr)[-3000:]
    if not os.path.exists("out.raw"):
        raise ToolError("ngspice failed:\n" + log)
    names, cols, plotname = _read_raw("out.raw")
    want = [v.lower() for v in (a.get("vectors") or [])]
    lower = [n.lower() for n in names]

    def pick(n: str) -> bool:
        return not want or n.lower() in want or n.lower().replace("#branch", "") in [w.replace("i(", "").rstrip(")") for w in want]

    real = all(abs(z.imag) < 1e-300 for c in cols for z in c[:3])
    out: dict = {"plot": plotname, "warnings": [l for l in log.splitlines() if "warning" in l.lower()][:10]}
    if analysis.lower().startswith(".op"):
        res = {}
        for n, c in zip(names, cols):
            if pick(n):
                key = f"i({n.replace('#branch', '')})" if n.endswith("#branch") else (f"v({n})" if not n.startswith(("v(", "i(", "@")) else n)
                res[key] = c[0].real
        out["values"] = res
        out["note"] = "source currents follow SPICE sign: current flowing into the + terminal is positive (a supplying source shows a negative current)"
        return out
    mx = int(a.get("max_points") or 50)
    n_pts = len(cols[0])
    idx = np.unique(np.linspace(0, n_pts - 1, min(mx, n_pts)).round().astype(int))
    data = {}
    for n, c in zip(names, cols):
        if n == names[0] or pick(n):
            arr = np.array(c)[idx]
            if real or n == names[0]:
                data[n] = [float(v.real) for v in arr]
            else:
                data[n] = {"mag": [float(abs(v)) for v in arr], "phase_deg": [float(np.degrees(np.angle(v))) for v in arr]}
    out["sweep"] = names[0]
    out["data"] = data
    out["points_total"] = n_pts
    if a.get("plot"):
        fig, ax = new_figure(a.get("theme"), 6.4, 3.8)
        x = np.array([v.real for v in cols[0]])
        for n, c in zip(names[1:], cols[1:]):
            if not pick(n):
                continue
            y = np.array(c)
            if real:
                ax.plot(x, y.real, label=n)
            else:
                ax.plot(x, 20 * np.log10(np.maximum(np.abs(y), 1e-300)), label=f"{n} (dB)")
        if analysis.lower().startswith(".ac"):
            ax.set_xscale("log")
        ax.set_xlabel(names[0])
        ax.legend()
        out["_artifacts"] = [fig_svg(fig, "spice.svg")]
    return out


# --------------------------------------------------------------------------- chemistry

def chem_molecule(a: dict) -> dict:
    from rdkit import Chem
    from rdkit.Chem import Crippen, Descriptors, Lipinski, rdCIPLabeler, rdMolDescriptors
    if a.get("smiles"):
        mol = Chem.MolFromSmiles(a["smiles"])
    elif a.get("inchi"):
        mol = Chem.MolFromInchi(a["inchi"])
    else:
        raise ToolError("give smiles or inchi")
    if mol is None:
        raise ToolError("RDKit could not parse the structure (check valence, ring closures, brackets)")
    rdCIPLabeler.AssignCIPLabels(mol)
    stereo = []
    for at in mol.GetAtoms():
        if at.HasProp("_CIPCode"):
            stereo.append({"atom": at.GetIdx() + 1, "element": at.GetSymbol(), "cip": at.GetProp("_CIPCode")})
    unassigned = [c[0] + 1 for c in Chem.FindMolChiralCenters(mol, includeUnassigned=True, useLegacyImplementation=False)
                  if c[1] == "?"]
    dbl = []
    for b in mol.GetBonds():
        if b.HasProp("_CIPCode"):
            dbl.append({"bond_atoms": [b.GetBeginAtomIdx() + 1, b.GetEndAtomIdx() + 1], "cip": b.GetProp("_CIPCode")})
    out = {
        "canonical_smiles": Chem.MolToSmiles(mol),
        "formula": rdMolDescriptors.CalcMolFormula(mol),
        "mol_weight": round(Descriptors.MolWt(mol), 4),
        "exact_mass": round(Descriptors.ExactMolWt(mol), 6),
        "inchi": Chem.MolToInchi(mol), "inchikey": Chem.MolToInchiKey(mol),
        "formal_charge": Chem.GetFormalCharge(mol),
        "heavy_atoms": mol.GetNumHeavyAtoms(),
        "h_bond_donors": Lipinski.NumHDonors(mol), "h_bond_acceptors": Lipinski.NumHAcceptors(mol),
        "rings": rdMolDescriptors.CalcNumRings(mol), "aromatic_rings": rdMolDescriptors.CalcNumAromaticRings(mol),
        "rotatable_bonds": rdMolDescriptors.CalcNumRotatableBonds(mol),
        "logP": round(Crippen.MolLogP(mol), 3), "tpsa": round(rdMolDescriptors.CalcTPSA(mol), 2),
        "degree_of_unsaturation": _dbe(mol),
        "stereocentres": stereo, "unassigned_stereocentres": unassigned, "double_bond_stereo": dbl,
    }
    if a.get("isomers"):
        from rdkit.Chem.EnumerateStereoisomers import EnumerateStereoisomers, StereoEnumerationOptions
        isos = list(EnumerateStereoisomers(mol, options=StereoEnumerationOptions(unique=True, maxIsomers=32)))
        out["stereoisomers"] = [Chem.MolToSmiles(m) for m in isos]
    if a.get("svg", True):
        from rdkit.Chem.Draw import rdMolDraw2D
        t = theme(a.get("theme"))
        d = rdMolDraw2D.MolDraw2DSVG(int(a.get("width") or 360), int(a.get("height") or 280))
        opts = d.drawOptions()
        opts.addStereoAnnotation = True
        opts.clearBackground = False
        if a.get("theme") == "dark":
            opts.setBackgroundColour((0.043, 0.043, 0.059, 1))
            opts.updateAtomPalette({6: (0.95, 0.95, 0.97)})
            opts.setSymbolColour((0.95, 0.95, 0.97, 1))
            opts.setAnnotationColour((0.75, 0.75, 0.8, 1))
            opts.clearBackground = True
        rdMolDraw2D.PrepareAndDrawMolecule(d, mol)
        d.FinishDrawing()
        out["_artifacts"] = [{"name": "molecule.svg", "mime": "image/svg+xml", "text": d.GetDrawingText()}]
        _ = t
    return out


def _dbe(mol) -> float:
    from rdkit import Chem
    m = Chem.AddHs(mol)
    c = {"C": 0, "H": 0, "N": 0, "X": 0}
    for at in m.GetAtoms():
        s = at.GetSymbol()
        if s in ("F", "Cl", "Br", "I"):
            c["X"] += 1
        elif s in c:
            c[s] += 1
    return c["C"] + 1 + (c["N"] - c["H"] - c["X"]) / 2


_SPECIES = re.compile(r"^\s*(\d+(?:\.\d+)?)?\s*(.+?)\s*$")
_CHARGE = re.compile(r"(?:\^\{?([0-9]*)([+-])\}?|([+-])([0-9]*)|\(([0-9]*)([+-])\))$")


def _split_charge(sp: str) -> tuple[str, int]:
    sp = sp.strip()
    if sp in ("e-", "e^-", "e", "e−"):
        return "", -1
    m = _CHARGE.search(sp)
    if not m or m.start() == 0:
        return sp, 0
    g = m.groups()
    if g[1]:
        n, s = g[0], g[1]
    elif g[2]:
        s, n = g[2], g[3]
    else:
        n, s = g[4], g[5]
    q = int(n or 1) * (1 if s == "+" else -1)
    return sp[:m.start()], q


def _atoms(formula: str) -> dict:
    """Count atoms in a formula with nested () [] and hydrate dots (CuSO4.5H2O)."""
    total: dict = {}
    for part in re.split(r"[.·*]", formula):
        m = re.match(r"^(\d+)(.*)$", part)
        mult, body = (int(m[1]), m[2]) if m else (1, part)
        for k, v in _atoms_one(body).items():
            total[k] = total.get(k, 0) + v * mult
    return total


def _atoms_one(f: str) -> dict:
    stack: list[dict] = [{}]
    i = 0
    while i < len(f):
        ch = f[i]
        if ch in "([{":
            stack.append({})
            i += 1
        elif ch in ")]}":
            i += 1
            m = re.match(r"\d+", f[i:])
            n = int(m.group()) if m else 1
            i += len(m.group()) if m else 0
            top = stack.pop()
            for k, v in top.items():
                stack[-1][k] = stack[-1].get(k, 0) + v * n
        else:
            m = re.match(r"([A-Z][a-z]?)(\d*)", f[i:])
            if not m:
                raise ToolError(f"cannot read formula '{f}' at '{f[i:]}'")
            stack[-1][m[1]] = stack[-1].get(m[1], 0) + int(m[2] or 1)
            i += len(m.group())
    if len(stack) != 1:
        raise ToolError(f"unbalanced brackets in '{f}'")
    return stack[0]


def chem_balance(a: dict) -> dict:
    import sympy as sp
    eq = a["equation"]
    for arrow in ("<=>", "<->", "⇌", "→", "⟶", "==", "="):
        eq = eq.replace(arrow, "->")
    if "->" not in eq:
        raise ToolError("write 'reactants -> products'")
    lhs, rhs = eq.split("->", 1)

    def species(side: str) -> list[str]:
        # split on ' + ' (spaces) so charges like Fe+3 / H^+ stay attached
        return [s.strip() for s in re.split(r"\s+\+\s+", side.strip()) if s.strip()]

    sides = [species(lhs), species(rhs)]
    names, comps = [], []
    for sign, side in ((1, sides[0]), (-1, sides[1])):
        for s in side:
            m = _SPECIES.match(s)
            body = m[2]
            form, q = _split_charge(body)
            atoms = _atoms(form) if form else {}
            names.append(body)
            comps.append((sign, atoms, q))
    elements = sorted({e for _, at, _ in comps for e in at})
    rows = [[sign * at.get(e, 0) for sign, at, _ in comps] for e in elements]
    rows.append([sign * q for sign, _, q in comps])
    M = sp.Matrix(rows)
    ns = M.nullspace()
    if not ns:
        raise ToolError("no balanced solution (check species: an element appears on one side only?)")
    if len(ns) > 1:
        note = f"{len(ns)} independent balanced combinations exist; showing one (the equation is a sum of reactions)"
    else:
        note = None
    v = ns[0]
    lcm = sp.ilcm(*[term.q for term in v])
    v = [int(x * lcm) for x in v]
    if all(x <= 0 for x in v):
        v = [-x for x in v]
    if any(x <= 0 for x in v):
        raise ToolError("could not balance with all-positive coefficients; check which side each species is on")
    g = 0
    for x in v:
        g = sp.igcd(g, x)
    v = [x // g for x in v]
    nl = len(sides[0])
    fmt = lambda c, n: (f"{c} " if c != 1 else "") + n
    text = " + ".join(fmt(c, n) for c, n in zip(v[:nl], names[:nl])) + " -> " + \
        " + ".join(fmt(c, n) for c, n in zip(v[nl:], names[nl:]))
    out = {"balanced": text, "coefficients": dict(zip(names, v))}
    if note:
        out["note"] = note
    return out


# --------------------------------------------------------------------------- biology

def bio_seq(a: dict) -> dict:
    from Bio.Seq import Seq
    from Bio.SeqUtils import gc_fraction, molecular_weight
    op = a["op"]
    raw = re.sub(r"\s+", "", a["seq"]).upper()
    s = Seq(raw)
    table = int(a.get("table") or 1)
    if op == "translate":
        return {"protein": str(s.translate(table=table, to_stop=bool(a.get("to_stop")))), "table": table}
    if op == "transcribe":
        return {"rna": str(s.transcribe())}
    if op == "reverse_complement":
        return {"reverse_complement": str(s.reverse_complement_rna() if "U" in raw else s.reverse_complement())}
    if op == "gc":
        return {"gc_fraction": round(gc_fraction(s), 6), "length": len(s)}
    if op == "mw":
        kind = a.get("kind") or "dna"
        return {"molecular_weight_da": round(molecular_weight(s, seq_type={"dna": "DNA", "rna": "RNA", "protein": "protein"}[kind]), 3)}
    if op == "orfs":
        min_len = int(a.get("min_len") or 30)
        found = []
        n = len(s)
        for strand, seq in ((1, s), (-1, s.reverse_complement())):
            for frame in range(3):
                trans = str(seq[frame:frame + ((n - frame) // 3) * 3].translate(table=table))
                pos = 0
                for prot in trans.split("*"):
                    start = prot.find("M")
                    if start >= 0 and len(prot) - start >= min_len:
                        aa_start = pos + start
                        nt_start = frame + aa_start * 3
                        nt_end = nt_start + (len(prot) - start) * 3 + 3
                        if strand == 1:
                            loc = [nt_start + 1, min(nt_end, n)]
                        else:
                            loc = [n - min(nt_end, n) + 1, n - nt_start]
                        found.append({"strand": strand, "frame": frame + 1, "start": loc[0], "end": loc[1],
                                      "length_aa": len(prot) - start, "protein": prot[start:]})
                    pos += len(prot) + 1
        found.sort(key=lambda o: -o["length_aa"])
        return {"orfs": found[:50], "count": len(found)}
    if op == "align":
        from Bio import Align
        from Bio.Align import substitution_matrices
        al = Align.PairwiseAligner()
        al.mode = a.get("mode") or "global"
        s2 = re.sub(r"\s+", "", a["seq2"]).upper()
        if (a.get("kind") or "dna") == "protein":
            al.substitution_matrix = substitution_matrices.load("BLOSUM62")
            al.open_gap_score, al.extend_gap_score = -10, -0.5
        else:
            al.match_score, al.mismatch_score, al.open_gap_score, al.extend_gap_score = 2, -1, -2, -0.5
        best = al.align(raw, s2)[0]
        txt = str(best)
        ident = sum(1 for x, y in zip(*best) if x == y and x != "-") if hasattr(best, "__iter__") else None
        return {"score": best.score, "alignment": txt[:6000], "identities": ident, "mode": al.mode}
    if op == "digest":
        from Bio import Restriction
        enz = a.get("enzymes") or ["EcoRI"]
        rb = Restriction.RestrictionBatch([e for e in enz])
        res = rb.search(s, linear=not a.get("circular"))
        out = {}
        for e, cuts in res.items():
            frags = [len(f) for f in e.catalyse(s, linear=not a.get("circular"))] if cuts else [len(s)]
            out[str(e)] = {"cut_positions": cuts, "site": str(e.site), "fragments_bp": frags}
        return {"enzymes": out, "length": len(s), "topology": "circular" if a.get("circular") else "linear"}
    raise ToolError(f"unknown op {op}")
