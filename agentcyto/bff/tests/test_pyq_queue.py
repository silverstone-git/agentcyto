"""Run: python tests/test_pyq_queue.py (from agentcyto/bff). Flagged review flow on a temp SQLite DB."""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db as dbmod
import pyq_mcp


def make_db():
    return dbmod.DB(os.path.join(tempfile.mkdtemp(), "q.db"))


def add(d, qid, exam, status, result=None, payload=None, claimed_at=None):
    now = time.time()
    with d.conn() as c:
        c.execute(
            "INSERT INTO pyq_queue (id, exam, payload, status, claimed_at, result, updated_at) VALUES (?,?,?,?,?,?,?)",
            (qid, exam, json.dumps(payload or {"id": qid, "exam": exam}), status, claimed_at,
             json.dumps(result) if result is not None else None, now),
        )


d = make_db()
add(d, "gate_2023_q19", "GATE_PH", "flagged",
    {"verdict": "unsure", "key_note": "figure missing", "problem": "verdict unsure", "hints": ["h1", "h2"],
     "explanation": "old", "key_equations": [], "at": "2026-12-18T01:00:00"})
add(d, "tifr_2021_phd_qB28", "TIFR_GS", "flagged",
    {"verdict": "disagree", "key_note": "key seems wrong", "problem": "verdict disagree"})
add(d, "tifr_2021_phd_qB33", "TIFR_GS", "pending")
add(d, "gate_2007_q70", "GATE_PH", "pending")

# normal claim still only sees pending rows (never flagged)
out = json.loads(pyq_mcp.call_tool(d, "pyq_claim_batch", {"count": 10})[0])
assert out["claimed"] == 2 and {q["id"] for q in out["questions"]} == {"tifr_2021_phd_qB33", "gate_2007_q70"}, out

# flagged review: TIFR first, previous attempt attached, status recheck
out = json.loads(pyq_mcp.call_tool(d, "pyq_claim_flagged", {"count": 1})[0])
assert out["claimed"] == 1 and out["questions"][0]["id"] == "tifr_2021_phd_qB28", out
q = out["questions"][0]
assert q["previous_attempt"]["verdict"] == "disagree" and q["previous_attempt"]["key_note"] == "key seems wrong", q
with d.conn() as c:
    assert c.execute("SELECT status FROM pyq_queue WHERE id='tifr_2021_phd_qB28'").fetchone()["status"] == "recheck"
assert pyq_mcp._status(d)["recheck"] == 1
assert pyq_mcp._status(d)["flagged"] == 1

# a claimed flagged row is not offered again while the lease is live
out = json.loads(pyq_mcp.call_tool(d, "pyq_claim_flagged", {"count": 5, "exam": "tifr"})[0])
assert out["claimed"] == 0, out

# a stale recheck lease is offered to flagged review again (not to the normal pending claim)
with d.conn() as c:
    c.execute("UPDATE pyq_queue SET claimed_at=? WHERE id='tifr_2021_phd_qB28'", (time.time() - 3600,))
out = json.loads(pyq_mcp.call_tool(d, "pyq_claim_flagged", {"count": 5, "exam": "tifr"})[0])
assert out["claimed"] == 1 and out["questions"][0]["id"] == "tifr_2021_phd_qB28", out

# solving it and submitting agree moves the flagged row to agree (and the answer is stored)
ok = {"id": "tifr_2021_phd_qB28", "verdict": "agree", "hints": ["Use H = p^2/2m + V(x)", "Hamilton's equations"],
      "explanation": " ".join(["word"] * 60), "key_equations": [{"latex": "H = p^2/(2m) + V(x)", "name": "Hamiltonian",
      "when": "standard kinetic energy"}], "key_note": "correct after fixing the transcription"}
out = json.loads(pyq_mcp.call_tool(d, "pyq_submit_batch", {"jsonl": json.dumps(ok)})[0])
assert out["ok"] and out["agree"] == 1, out
with d.conn() as c:
    r = c.execute("SELECT status, result FROM pyq_queue WHERE id='tifr_2021_phd_qB28'").fetchone()
    assert r["status"] == "agree" and json.loads(r["result"])["verdict"] == "agree"
assert pyq_mcp._status(d)["agree"] == 1 and pyq_mcp._status(d)["recheck"] == 0

# a home review that still cannot confirm the key stays flagged with the fresh attempt
out = json.loads(pyq_mcp.call_tool(d, "pyq_claim_flagged", {"count": 5})[0])
assert out["claimed"] == 1 and out["questions"][0]["id"] == "gate_2023_q19", out
again = {"id": "gate_2023_q19", "verdict": "unsure", "hints": ["Low-T heat capacity", "Plot C/T vs T^2"],
         "explanation": " ".join(["word"] * 60), "key_equations": [], "key_note": "graph still unreadable"}
out = json.loads(pyq_mcp.call_tool(d, "pyq_submit_batch", {"jsonl": json.dumps(again)})[0])
assert out["ok"] and out["flagged"] == 1, out
with d.conn() as c:
    assert c.execute("SELECT status FROM pyq_queue WHERE id='gate_2023_q19'").fetchone()["status"] == "disputed"  # its dispute case takes over

# --- key tasks (questions without an answer key) ----------------------------------------------------------
opts = [{"label": x, "text_md": x.lower()} for x in "ABCD"]
add(d, "key:gate_2009_q12", "GATE_PH", "pending",
    payload={"id": "key:gate_2009_q12", "task": "key", "exam": "GATE_PH", "qtype": "MCQ", "options": opts, "answer": {}})
add(d, "key:gate_2009_q40", "GATE_PH", "pending",
    payload={"id": "key:gate_2009_q40", "task": "key", "exam": "GATE_PH", "qtype": "NAT", "options": [], "answer": {}})
add(d, "key:gate_2010_q30", "GATE_PH", "pending",
    payload={"id": "key:gate_2010_q30", "exam": "GATE_PH", "qtype": "MSQ", "options": opts, "answer": {}})
add(d, "gate_2009_q13", "GATE_PH", "pending")

out = json.loads(pyq_mcp.call_tool(d, "pyq_claim_batch", {"count": 10, "kind": "key"})[0])
assert out["claimed"] == 3 and all(q["task"] == "key" for q in out["questions"]) and "key_task" in out, out
assert all(q["id"].startswith("key:") for q in out["questions"])
out = json.loads(pyq_mcp.call_tool(d, "pyq_claim_batch", {"count": 10, "kind": "explain"})[0])
assert [q["id"] for q in out["questions"]] == ["gate_2009_q13"] and out["questions"][0]["task"] == "explain", out

why = " ".join(["step"] * 25)
assert pyq_mcp.check_key("C", "MCQ", list("ABCD")) is None
assert pyq_mcp.check_key("E", "MCQ", list("ABCD")) and pyq_mcp.check_key("A,B", "MCQ", list("ABCD"))
assert pyq_mcp.check_key("a, c", "MSQ", list("ABCD")) is None and pyq_mcp.check_key("A,A", "MSQ", list("ABCD"))
assert pyq_mcp.check_key("42", "NAT", []) is None and pyq_mcp.check_key("1.2:1.4", "NAT", []) is None
assert pyq_mcp.check_key("1.4:1.2", "NAT", []) and pyq_mcp.check_key("C", "NAT", [])

bad = [{"id": "key:gate_2009_q12", "key": "E", "why": why, "confidence": 0.9},
       {"id": "key:gate_2009_q40", "key": "12.5", "why": "too short", "confidence": 1.5}]
out = json.loads(pyq_mcp.call_tool(d, "pyq_validate_batch", {"jsonl": "\n".join(json.dumps(x) for x in bad)})[0])
assert not out["valid"] and len(out["errors"]) == 3, out  # bad label, short why, confidence range

good = [{"id": "key:gate_2009_q12", "key": "C", "why": why, "confidence": 0.95},
        {"id": "key:gate_2009_q40", "key": "12.4:12.6", "why": why, "confidence": 0.9},
        {"id": "key:gate_2010_q30", "key": "A,D", "why": why, "confidence": 0.5}]
out = json.loads(pyq_mcp.call_tool(d, "pyq_submit_batch", {"jsonl": "\n".join(json.dumps(x) for x in good)})[0])
assert out["ok"] and out["agree"] == 2 and out["flagged"] == 1, out
with d.conn() as c:
    r = c.execute("SELECT status, result FROM pyq_queue WHERE id='key:gate_2009_q12'").fetchone()
    assert r["status"] == "agree" and json.loads(r["result"])["kind"] == "key"
st = pyq_mcp._status(d)
assert st["key_tasks"] == {"agree": 2, "flagged": 1}, st

# a flagged key task comes back for review with its previous key attached
out = json.loads(pyq_mcp.call_tool(d, "pyq_claim_flagged", {"count": 5, "kind": "key"})[0])
assert out["claimed"] == 1 and out["questions"][0]["previous_attempt"]["key"] == "A,D", out

# export/ack helpers keep working for agree/flagged
print("pyq_queue: all checks passed")


# --- dispute cases, keyless keys, requeue to the front (2026-12-18) -------------------------------------------
d = make_db()
EXPL = ("The circuit integrates when the period is much shorter than RC, so the output is the time integral of "
        "the input scaled by one over RC. A sine wave integrates to a negative cosine, which is shifted by ninety "
        "degrees and strongly attenuated compared with the input amplitude.")
GOOD = {"hints": ["Compare T with RC.", "What does an integrator do to a sine?"], "explanation": EXPL,
        "key_equations": [{"latex": "V_o = \frac{1}{RC}\int V_i\,dt", "name": "integrator", "when": "T << RC"}]}
mcq = {"qtype": "MCQ", "options": [{"label": "A"}, {"label": "B"}, {"label": "C"}, {"label": "D"}]}
add(d, "tifr_x_q1", "TIFR_GS", "claimed", payload={"id": "tifr_x_q1", "exam": "TIFR_GS", **mcq, "answer": {"labels": ["C"]}})
add(d, "tifr_x_q2", "TIFR_GS", "claimed", payload={"id": "tifr_x_q2", "exam": "TIFR_GS", **mcq, "answer": {}})
add(d, "gate_x_q3", "GATE_PH", "pending")

# a flagged explain result opens a dispute case with the flag reason as headstart, near the front
line = {"id": "tifr_x_q1", "verdict": "disagree", "key_note": "key holds only for T >> RC", **GOOD}
out = json.loads(pyq_mcp.call_tool(d, "pyq_submit_batch", {"jsonl": json.dumps(line)})[0])
assert out["ok"] and out["flagged"] == 1 and out["disputes_opened"] == 1, out
out = json.loads(pyq_mcp.call_tool(d, "pyq_claim_batch", {"count": 1})[0])
q = out["questions"][0]
assert q["id"] == "dispute:tifr_x_q1" and q["task"] == "dispute" and "dispute_task" in out, out
assert q["headstart"]["key_note"] == "key holds only for T >> RC", q

# dispute rulings: key_wrong needs a key and 0.9; question_defective needs a fix
bad = {"id": "dispute:tifr_x_q1", "ruling": "key_wrong", "why": "w " * 25, "confidence": 0.95}
out = json.loads(pyq_mcp.call_tool(d, "pyq_validate_batch", {"jsonl": json.dumps(bad)})[0])
assert not out["valid"] and any("needs the correct 'key'" in e for e in out["errors"]), out
ok = {**bad, "key": "B", **GOOD}
out = json.loads(pyq_mcp.call_tool(d, "pyq_submit_batch", {"jsonl": json.dumps(ok)})[0])
assert out["ok"] and out["agree"] == 1, out
low = {**ok, "confidence": 0.85}
assert pyq_mcp._dispute_status(low) == "flagged" and pyq_mcp._dispute_status({**ok, "ruling": "key_correct", "confidence": 0.85}) == "agree"
out = json.loads(pyq_mcp.call_tool(d, "pyq_validate_batch", {"jsonl": json.dumps(
    {"id": "dispute:tifr_x_q1", "ruling": "question_defective", "why": "w " * 25, "confidence": 0.7})})[0])
assert not out["valid"] and any("'fix'" in e for e in out["errors"]), out

# keyless explain: a key needs key_source, and official sources need evidence
kl = {"id": "tifr_x_q2", "verdict": "agree", "key_note": "", "key": "B", **GOOD}
out = json.loads(pyq_mcp.call_tool(d, "pyq_validate_batch", {"jsonl": json.dumps(kl)})[0])
assert not out["valid"] and any("key_source" in e for e in out["errors"]), out
out = json.loads(pyq_mcp.call_tool(d, "pyq_validate_batch", {"jsonl": json.dumps({**kl, "key_source": "official_pdf"})})[0])
assert not out["valid"] and any("key_evidence" in e for e in out["errors"]), out
out = json.loads(pyq_mcp.call_tool(d, "pyq_validate_batch", {"jsonl": json.dumps({**kl, "key": "E", "key_source": "ai"})})[0])
assert not out["valid"], out
out = json.loads(pyq_mcp.call_tool(d, "pyq_submit_batch", {"jsonl": json.dumps({**kl, "key_source": "ai"})})[0])
assert out["ok"] and out["agree"] == 1, out

# requeue to the front: the merged row comes back pending, ahead of older pending work, with its note + attempt
out = json.loads(pyq_mcp.call_tool(d, "pyq_requeue", {"ids": ["tifr_x_q2", "nope"], "note": "recropped f1"})[0])
assert out["requeued"] == ["tifr_x_q2"] and out["missing"] == ["nope"], out
out = json.loads(pyq_mcp.call_tool(d, "pyq_claim_batch", {"count": 1})[0])
q = out["questions"][0]
assert q["id"] == "tifr_x_q2" and q["requeue_note"] == "recropped f1" and q["previous_attempt"]["verdict"] == "agree", q

# backfill opens disputes for old flagged rows exactly once
add(d, "csir_x_q4", "CSIR_NET_PS", "flagged", {"verdict": "unsure", "key_note": "figure missing"})
assert pyq_mcp.open_disputes_for_flagged(d)["opened"] >= 1
assert pyq_mcp.open_disputes_for_flagged(d)["opened"] == 0
assert pyq_mcp._status(d)["dispute_cases"].get("pending", 0) >= 1
print("dispute / keyless / requeue OK")

# --- no flag -> reflag loops ----------------------------------------------------------------------------------
d = make_db()
add(d, "tifr_y_q1", "TIFR_GS", "claimed", payload={"id": "tifr_y_q1", "exam": "TIFR_GS", **mcq, "answer": {"labels": ["A"]}})
line = {"id": "tifr_y_q1", "verdict": "unsure", "key_note": "options garbled", **GOOD}
out = json.loads(pyq_mcp.call_tool(d, "pyq_submit_batch", {"jsonl": json.dumps(line)})[0])
assert out["disputes_opened"] == 1, out
st = pyq_mcp._status(d)
assert st["disputed"] == 1 and st["flagged"] == 0, st          # the explain row is not in the flagged review
assert json.loads(pyq_mcp.call_tool(d, "pyq_claim_flagged", {"count": 5})[0])["claimed"] == 0
# a defective ruling goes straight to a human, never back to the AI
q = json.loads(pyq_mcp.call_tool(d, "pyq_claim_batch", {"count": 1})[0])["questions"][0]
assert q["id"] == "dispute:tifr_y_q1"
bad = {"id": q["id"], "ruling": "question_defective", "why": "w " * 25, "confidence": 0.9, "fix": "restore sqrt"}
out = json.loads(pyq_mcp.call_tool(d, "pyq_submit_batch", {"jsonl": json.dumps(bad)})[0])
assert out["needs_human"] == 1, out
assert json.loads(pyq_mcp.call_tool(d, "pyq_claim_batch", {"count": 5})[0])["claimed"] == 0
assert json.loads(pyq_mcp.call_tool(d, "pyq_claim_flagged", {"count": 5})[0])["claimed"] == 0
nh = json.loads(pyq_mcp.call_tool(d, "pyq_needs_human", {})[0])
assert nh["total"] == 1 and nh["items"][0]["last"]["fix"] == "restore sqrt", nh
# a low-confidence ruling may be flagged once; the second flag ends at needs_human
pyq_mcp.call_tool(d, "pyq_requeue", {"ids": ["dispute:tifr_y_q1"], "note": "sqrt restored"})
low = {"id": "dispute:tifr_y_q1", "ruling": "key_wrong", "key": "B", "why": "w " * 25, "confidence": 0.5}
out = json.loads(pyq_mcp.call_tool(d, "pyq_submit_batch", {"jsonl": json.dumps(low)})[0])
assert out["flagged"] == 1, out
pyq_mcp.call_tool(d, "pyq_claim_flagged", {"count": 1})
out = json.loads(pyq_mcp.call_tool(d, "pyq_submit_batch", {"jsonl": json.dumps(low)})[0])
assert out["needs_human"] == 1 and pyq_mcp._status(d)["needs_human"] == 1, out
print("loop cap OK")

# figures filter: none skips rows with figures or "(figure" placeholders; only claims just those
d = make_db()
add(d, "f_plain", "GATE_PH", "pending", payload={"id": "f_plain", "question_md": "Find x.", "figures": []})
add(d, "f_fig", "GATE_PH", "pending", payload={"id": "f_fig", "question_md": "Graph", "figures": [{"url": "u"}]})
add(d, "f_placeholder", "GATE_PH", "pending",
    payload={"id": "f_placeholder", "options": [{"label": "A", "text_md": "(figure)"}], "figures": []})
add(d, "f_nofield", "GATE_PH", "pending", payload={"id": "f_nofield", "question_md": "No figures key"})
out = json.loads(pyq_mcp.call_tool(d, "pyq_claim_batch", {"count": 10, "figures": "none"})[0])
assert {q["id"] for q in out["questions"]} == {"f_plain", "f_nofield"}, out
out = json.loads(pyq_mcp.call_tool(d, "pyq_claim_batch", {"count": 10, "figures": "only"})[0])
assert {q["id"] for q in out["questions"]} == {"f_fig", "f_placeholder"}, out
print("figures filter OK")

# lease: extend refreshes claimed_at; release hands rows back (claimed -> pending, recheck -> flagged)
add(d, "lease_a", "TIFR", "claimed", claimed_at=time.time() - 1700)
add(d, "lease_b", "TIFR", "recheck", claimed_at=time.time() - 100)
add(d, "lease_c", "TIFR", "pending")
out = json.loads(pyq_mcp.call_tool(d, "pyq_lease", {"ids": ["lease_a", "lease_c"]})[0])
assert out["changed"] == ["lease_a"] and out["skipped_not_claimed"] == ["lease_c"], out
assert d.conn().execute("SELECT claimed_at FROM pyq_queue WHERE id='lease_a'").fetchone()[0] > time.time() - 60
out = json.loads(pyq_mcp.call_tool(d, "pyq_lease", {"ids": ["lease_a", "lease_b"], "action": "release"})[0])
st = {r[0]: r[1] for r in d.conn().execute("SELECT id, status FROM pyq_queue WHERE id IN ('lease_a','lease_b')")}
assert st == {"lease_a": "pending", "lease_b": "flagged"}, st
assert pyq_mcp.call_tool(d, "pyq_lease", {"ids": ["lease_a"], "action": "nope"})[1]
print("lease OK")
