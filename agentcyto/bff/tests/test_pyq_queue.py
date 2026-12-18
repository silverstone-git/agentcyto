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
    assert c.execute("SELECT status FROM pyq_queue WHERE id='gate_2023_q19'").fetchone()["status"] == "flagged"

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
