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

# export/ack helpers keep working for agree/flagged
print("pyq_queue: all checks passed")
