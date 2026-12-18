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
                "kind": {"type": "string", "enum": ["key", "explain"], "description": "Optional: only key tasks (questions without an answer key) or only explanation tasks."},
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

# Key tasks (mcp-content-os.md section 6): questions with no answer key are queued as `key:<question id>` (the
# explain row for the same question keeps the bare id). The model returns {id, key, why, confidence}; the server
# merge writes the key (answer_source=ai_key) and queues the explanation next.
KEY_PREFIX = "key:"
KEY_AGREE_CONFIDENCE = 0.8  # below this a key result is held back as flagged for a second look
_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"


def kind_of(qid: str) -> str:
    return "key" if qid.startswith(KEY_PREFIX) else "explain"


def check_key(key: Any, qtype: str | None, labels: list[str] | None) -> str | None:
    """None if `key` is a valid answer for the question, else the problem. MCQ 'C'; MSQ 'A,C'; NAT '42' or
    '1.2:1.4' (inclusive range)."""
    if not isinstance(key, (str, int, float)) or not str(key).strip():
        return "'key' must be a non-empty string"
    k = str(key).strip().upper().replace(" ", "")
    qt = (qtype or "").upper()
    if qt in ("MCQ", "MSQ"):
        got = [x for x in k.split(",") if x]
        allowed = [str(x).upper() for x in labels or []] or list("ABCD")
        if not got or any(x not in allowed for x in got):
            return f"'key' must use the option labels {allowed} (got {key!r})"
        if len(set(got)) != len(got):
            return "'key' repeats a label"
        if qt == "MCQ" and len(got) != 1:
            return "MCQ 'key' must be exactly one label"
        return None
    if qt == "NAT":
        if re.fullmatch(_NUM, k):
            return None
        m = re.fullmatch(f"({_NUM}):({_NUM})", k)
        if m and float(m.group(1)) <= float(m.group(2)):
            return None
        return f"NAT 'key' must be a number or 'min:max' (got {key!r})"
    return None if qt == "" else f"unknown question type {qtype!r}"


def _payload_of(db: DB | None, qid: str) -> dict[str, Any]:
    if db is None:
        return {}
    row = db.conn().execute("SELECT payload FROM pyq_queue WHERE id = ?", (qid,)).fetchone()
    try:
        p = json.loads(row["payload"]) if row else {}
    except Exception:
        p = {}
    return p if isinstance(p, dict) else {}


def _key_errors(obj: dict[str, Any], idx: int, qid: str, db: DB | None) -> list[str]:
    errs = []
    for req in ("key", "why", "confidence"):
        if req not in obj:
            errs.append(f"Line {idx} ({qid}): missing '{req}'")
    p = _payload_of(db, qid)
    labels = [str(o.get("label")) for o in p.get("options") or [] if isinstance(o, dict) and o.get("label")]
    if "key" in obj and (e := check_key(obj["key"], p.get("qtype"), labels)):
        errs.append(f"Line {idx} ({qid}): {e}")
    why = obj.get("why") or ""
    if not isinstance(why, str) or len(why.split()) < 20:
        errs.append(f"Line {idx} ({qid}): 'why' too short (<20 words): show the working that fixes the key")
    conf = obj.get("confidence")
    if not isinstance(conf, (int, float)) or isinstance(conf, bool) or not 0 <= conf <= 1:
        errs.append(f"Line {idx} ({qid}): 'confidence' must be a number in [0, 1]")
    return errs


def _status(db: DB) -> dict[str, Any]:
    rows = db.conn().execute(
        "SELECT status, COUNT(*) AS n FROM pyq_queue GROUP BY status"
    ).fetchall()
    counts = {"pending": 0, "claimed": 0, "recheck": 0, "agree": 0, "flagged": 0, "merged": 0, "void": 0}
    for r in rows:
        counts[r["status"]] = r["n"]
    counts["total"] = sum(counts.values())
    keys = db.conn().execute(
        f"SELECT status, COUNT(*) AS n FROM pyq_queue WHERE id LIKE '{KEY_PREFIX}%' GROUP BY status"
    ).fetchall()
    counts["key_tasks"] = {r["status"]: r["n"] for r in keys}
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
    kind = (args.get("kind") or "").strip().lower()
    now = time.time()
    stale_before = now - LEASE_SECONDS

    where = "(status = 'pending' OR (status = 'claimed' AND claimed_at < ?))"
    params: list[Any] = [stale_before]
    if exam:
        where += " AND LOWER(COALESCE(exam, '')) LIKE ?"
        params.append(f"%{exam}%")
    where += _kind_where(kind)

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
            q = json.loads(r["payload"])
        except Exception:
            q = {"id": r["id"], "raw": r["payload"]}
        questions.append(_tag(q, r["id"]))
    out: dict[str, Any] = {"claimed": len(questions), "questions": questions}
    if any(kind_of(r["id"]) == "key" for r in rows):
        out["key_task"] = KEY_TASK_NOTE
    return out


KEY_TASK_NOTE = ("Questions with task 'key' have no answer key yet: solve them and return one line each "
                 '{"id", "key", "why", "confidence"}: key = "C" (MCQ), "A,C" (MSQ) or "42" / "1.2:1.4" (NAT), '
                 "using the option labels given; why = the working that fixes the answer (20+ words); confidence = "
                 f"0..1 (results below {KEY_AGREE_CONFIDENCE} are held back for review). The explanation is queued "
                 "separately once the key is merged.")


def _kind_where(kind: str) -> str:
    if kind == "key":
        return f" AND id LIKE '{KEY_PREFIX}%'"
    if kind == "explain":
        return f" AND id NOT LIKE '{KEY_PREFIX}%'"
    return ""


def _tag(q: Any, qid: str) -> Any:
    if isinstance(q, dict):
        q.setdefault("task", kind_of(qid))
    return q


PREVIOUS_KEYS = ("verdict", "key_note", "problem", "hints", "explanation", "key_equations", "at", "served",
                 "key", "why", "confidence")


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
    where += _kind_where((args.get("kind") or "").strip().lower())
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
    questions = [_tag(_review_question(r["payload"], r["result"]), r["id"]) for r in rows]
    return {"claimed": len(questions), "questions": questions}


def _validate_items(jsonl: str, db: DB | None = None) -> tuple[list[dict[str, Any]], list[str]]:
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

        if kind_of(qid.strip()) == "key":
            errors += _key_errors(obj, idx, qid.strip(), db)
            items.append(obj)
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
    items, errors = _validate_items(jsonl, db)
    if errors:
        return {"ok": False, "submitted": 0, "errors": errors}

    now = time.time()
    agree_n = 0
    flagged_n = 0
    with db.conn() as c:
        for obj in items:
            qid = obj["id"].strip()
            if kind_of(qid) == "key":
                obj = {**obj, "kind": "key"}
                status = "agree" if obj["confidence"] >= KEY_AGREE_CONFIDENCE else "flagged"
            else:
                status = "agree" if obj.get("verdict") == "agree" else "flagged"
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
            items, errors = _validate_items(args.get("jsonl") or "", db)
            out = {"valid": len(errors) == 0, "checked": len(items), "errors": errors}
        elif name == "pyq_submit_batch":
            out = _submit_batch(db, args)
        else:
            return json.dumps({"error": f"unknown tool: {name}"}), True
        return json.dumps(out, ensure_ascii=False), False
    except Exception as e:
        return json.dumps({"error": str(e)}), True
