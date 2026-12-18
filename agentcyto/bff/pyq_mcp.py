"""PYQ explanation task queue & validation/submission tools exposed over MCP (/api/tools/mcp)."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from db import DB

LEASE_SECONDS = 1800  # 30 minutes before a claimed item can be reclaimed

_OPTION_LEAK_RE = re.compile(r"\boption\s*\(?[a-d1-4]\)?|\([a-d]\)\s+is\s+(correct|wrong|right)", re.IGNORECASE)

TOOL_DEFS: list[dict[str, Any]] = [
    {
        "name": "pyq_status",
        "description": "Check counts in the PYQ explanation queue (pending, claimed, agree, flagged, total).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "pyq_claim_batch",
        "description": "Claim the next batch of unexplained PYQ questions (default 10, max 20) from the queue. Returns question JSON objects.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "count": {"type": "integer", "description": "Number of questions to claim (1-20, default 10).", "default": 10},
                "exam": {"type": "string", "description": "Optional exam filter (e.g. 'gate', 'tifr', 'csir')."},
            },
        },
    },
    {
        "name": "pyq_claim_flagged",
        "description": "Claim flagged PYQ questions (held back by a previous attempt) for a fresh review. "
                       "Each question carries its previous attempt. If you can solve it and confirm the key, "
                       "submit it with verdict 'agree'; otherwise submit it flagged again.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "count": {"type": "integer", "description": "Number of flagged questions to claim (1-20, default 5).", "default": 5},
                "exam": {"type": "string", "description": "Optional exam filter (e.g. 'gate', 'tifr', 'jest', 'csir')."},
            },
        },
    },
    {
        "name": "pyq_validate_batch",
        "description": "Validate JSONL output for a batch of PYQ explanations (schema, hints, word count, key_equations, no option-label leaks).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "jsonl": {"type": "string", "description": "JSONL string (one JSON object per line)."},
            },
            "required": ["jsonl"],
        },
    },
    {
        "name": "pyq_submit_batch",
        "description": "Validate and atomically submit a JSONL batch of PYQ explanations, merging 'agree' and 'flagged' into the queue DB. Verdict 'agree' also passes a claimed flagged question that you solved and confirmed.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "jsonl": {"type": "string", "description": "JSONL string (one JSON object per line)."},
            },
            "required": ["jsonl"],
        },
    },
]

TOOL_NAMES = {t["name"] for t in TOOL_DEFS}


def _status(db: DB) -> dict[str, Any]:
    rows = db.conn().execute(
        "SELECT status, COUNT(*) AS n FROM pyq_queue GROUP BY status"
    ).fetchall()
    counts = {"pending": 0, "claimed": 0, "recheck": 0, "agree": 0, "flagged": 0, "merged": 0, "void": 0}
    for r in rows:
        counts[r["status"]] = r["n"]
    counts["total"] = sum(counts.values())
    return counts


# Claim order (user, 2026-12-17: TIFR and CSIR students are the primary customers): TIFR GS + CSIR NET, then the
# other PG exams (GATE, JEST, JAM, ...), then school (JEE/NEET/CUET/CBSE), then translation batches; id within.
EXAM_PRIORITY = (
    "CASE WHEN UPPER(COALESCE(exam,'')) LIKE 'TIFR%' OR UPPER(COALESCE(exam,'')) LIKE 'CSIR%' THEN 0 "
    "WHEN UPPER(COALESCE(exam,'')) LIKE '%TRANSL%' OR id LIKE 'tr:%' THEN 3 "
    "WHEN UPPER(COALESCE(exam,'')) GLOB 'JEE*' OR UPPER(COALESCE(exam,'')) GLOB 'NEET*' "
    "OR UPPER(COALESCE(exam,'')) GLOB 'CUET*' OR UPPER(COALESCE(exam,'')) GLOB 'CBSE*' THEN 2 ELSE 1 END"
)


def _claim_batch(db: DB, args: dict[str, Any]) -> dict[str, Any]:
    count = max(1, min(20, int(args.get("count") or 10)))
    exam = (args.get("exam") or "").strip().lower()
    now = time.time()
    stale_before = now - LEASE_SECONDS

    where = "(status = 'pending' OR (status = 'claimed' AND claimed_at < ?))"
    params: list[Any] = [stale_before]
    if exam:
        where += " AND LOWER(COALESCE(exam, '')) LIKE ?"
        params.append(f"%{exam}%")

    with db.conn() as c:
        rows = c.execute(
            f"SELECT id, payload FROM pyq_queue WHERE {where} ORDER BY {EXAM_PRIORITY}, id LIMIT ?",
            (*params, count),
        ).fetchall()
        ids = [r["id"] for r in rows]
        if ids:
            placeholders = ",".join("?" for _ in ids)
            c.execute(
                f"UPDATE pyq_queue SET status = 'claimed', claimed_at = ?, updated_at = ? "
                f"WHERE id IN ({placeholders})",
                (now, now, *ids),
            )

    questions = []
    for r in rows:
        try:
            questions.append(json.loads(r["payload"]))
        except Exception:
            questions.append({"id": r["id"], "raw": r["payload"]})
    return {"claimed": len(questions), "questions": questions}


PREVIOUS_KEYS = ("verdict", "key_note", "problem", "hints", "explanation", "key_equations", "at", "served")


def _review_question(payload: str, result: str | None) -> dict[str, Any]:
    try:
        q = json.loads(payload)
    except Exception:
        q = {"raw": payload}
    if not isinstance(q, dict):
        q = {"raw": q}
    if result:
        try:
            prev = json.loads(result)
        except Exception:
            prev = None
        if isinstance(prev, dict):
            q = {**q, "previous_attempt": {k: prev[k] for k in PREVIOUS_KEYS if k in prev}}
    return q


def _claim_flagged(db: DB, args: dict[str, Any]) -> dict[str, Any]:
    """Claim flagged rows for a fresh review. They move to 'recheck' while out on lease; a stale recheck is
    offered again to flagged review (never mixed into the normal pending claim)."""
    count = max(1, min(20, int(args.get("count") or 5)))
    exam = (args.get("exam") or "").strip().lower()
    now = time.time()
    stale_before = now - LEASE_SECONDS
    where = "(status = 'flagged' OR (status = 'recheck' AND claimed_at < ?))"
    params: list[Any] = [stale_before]
    if exam:
        where += " AND LOWER(COALESCE(exam, '')) LIKE ?"
        params.append(f"%{exam}%")
    with db.conn() as c:
        rows = c.execute(
            f"SELECT id, payload, result FROM pyq_queue WHERE {where} ORDER BY {EXAM_PRIORITY}, id LIMIT ?",
            (*params, count),
        ).fetchall()
        ids = [r["id"] for r in rows]
        if ids:
            placeholders = ",".join("?" for _ in ids)
            c.execute(
                f"UPDATE pyq_queue SET status = 'recheck', claimed_at = ?, updated_at = ? "
                f"WHERE id IN ({placeholders})",
                (now, now, *ids),
            )
    questions = [_review_question(r["payload"], r["result"]) for r in rows]
    return {"claimed": len(questions), "questions": questions}


def _validate_items(jsonl: str) -> tuple[list[dict[str, Any]], list[str]]:
    items: list[dict[str, Any]] = []
    errors: list[str] = []
    lines = [ln.strip() for ln in jsonl.splitlines() if ln.strip()]
    if not lines:
        return [], ["Empty JSONL input."]

    for idx, line in enumerate(lines, 1):
        try:
            obj = json.loads(line)
        except Exception as e:
            errors.append(f"Line {idx}: invalid JSON ({e})")
            continue
        if not isinstance(obj, dict):
            errors.append(f"Line {idx}: expected JSON object")
            continue

        qid = obj.get("id")
        if not isinstance(qid, str) or not qid.strip():
            errors.append(f"Line {idx}: missing/empty 'id'")
            continue

        for req in ("verdict", "hints", "explanation", "key_equations", "key_note"):
            if req not in obj:
                errors.append(f"Line {idx} ({qid}): missing '{req}'")

        verdict = obj.get("verdict")
        if verdict not in ("agree", "disagree", "unsure"):
            errors.append(f"Line {idx} ({qid}): invalid verdict '{verdict}'")

        hints = obj.get("hints")
        if not isinstance(hints, list) or not (2 <= len(hints) <= 3) or not all(isinstance(h, str) and h.strip() for h in hints):
            errors.append(f"Line {idx} ({qid}): 'hints' must be 2 or 3 non-empty strings")

        expl = obj.get("explanation") or ""
        if not isinstance(expl, str) or len(expl.split()) < 40:
            errors.append(f"Line {idx} ({qid}): 'explanation' too short (<40 words)")
        elif _OPTION_LEAK_RE.search(expl):
            errors.append(f"Line {idx} ({qid}): 'explanation' leaks option label (e.g. 'option (b)')")

        keqs = obj.get("key_equations")
        if not isinstance(keqs, list) or len(keqs) > 3:
            errors.append(f"Line {idx} ({qid}): 'key_equations' must be a list of 0-3 objects")
        else:
            for eq in keqs:
                if not isinstance(eq, dict) or not all(k in eq for k in ("latex", "name", "when")):
                    errors.append(f"Line {idx} ({qid}): each key_equation needs 'latex', 'name', 'when'")
                    break
                if "$" in str(eq.get("latex", "")):
                    errors.append(f"Line {idx} ({qid}): key_equation 'latex' must not contain $ delimiters")

        items.append(obj)

    return items, errors


def _submit_batch(db: DB, args: dict[str, Any]) -> dict[str, Any]:
    jsonl = args.get("jsonl") or ""
    items, errors = _validate_items(jsonl)
    if errors:
        return {"ok": False, "submitted": 0, "errors": errors}

    now = time.time()
    agree_n = 0
    flagged_n = 0
    with db.conn() as c:
        for obj in items:
            qid = obj["id"].strip()
            status = "agree" if obj["verdict"] == "agree" else "flagged"
            if status == "agree":
                agree_n += 1
            else:
                flagged_n += 1
            res_json = json.dumps(obj, ensure_ascii=False)
            cur = c.execute(
                "UPDATE pyq_queue SET status = ?, result = ?, updated_at = ? WHERE id = ?",
                (status, res_json, now, qid),
            )
            if cur.rowcount == 0:
                c.execute(
                    "INSERT INTO pyq_queue (id, exam, payload, status, result, updated_at) VALUES (?,?,?,?,?,?)",
                    (qid, "", "{}", status, res_json, now),
                )
    st = _status(db)
    return {"ok": True, "submitted": len(items), "agree": agree_n, "flagged": flagged_n, "queue": st}


def call_tool(db: DB, name: str, arguments: dict[str, Any] | None) -> tuple[str, bool]:
    args = arguments or {}
    try:
        if name == "pyq_status":
            out = _status(db)
        elif name == "pyq_claim_batch":
            out = _claim_batch(db, args)
        elif name == "pyq_claim_flagged":
            out = _claim_flagged(db, args)
        elif name == "pyq_validate_batch":
            items, errors = _validate_items(args.get("jsonl") or "")
            out = {"valid": len(errors) == 0, "checked": len(items), "errors": errors}
        elif name == "pyq_submit_batch":
            out = _submit_batch(db, args)
        else:
            return json.dumps({"error": f"unknown tool: {name}"}), True
        return json.dumps(out, ensure_ascii=False), False
    except Exception as e:
        return json.dumps({"error": str(e)}), True
