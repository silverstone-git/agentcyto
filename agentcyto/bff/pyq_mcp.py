"""PYQ explanation task queue & validation/submission tools exposed over MCP (/api/tools/mcp)."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from db import DB

LEASE_SECONDS = 1800  # 30 minutes before a claimed item can be reclaimed
FIGURES_ARG_DOC = ("Optional: none = skip questions with figures (use this if your client cannot show MCP images), "
                   "only = just figure questions, any = default.")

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
                "kind": {"type": "string", "enum": ["key", "explain", "dispute"], "description": "Optional: only key tasks (questions without an answer key), only explanation tasks, or only dispute cases (a flagged question re-examined from the flag reason)."},
                "figures": {"type": "string", "enum": ["any", "none", "only"], "default": "any", "description": FIGURES_ARG_DOC},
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
                "figures": {"type": "string", "enum": ["any", "none", "only"], "default": "any", "description": FIGURES_ARG_DOC},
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

TOOL_DEFS.append({
    "name": "pyq_requeue",
    "description": "Put questions back in the queue as pending (flagged, agree, merged, void...), by default at the "
                   "FRONT so the next claim picks them up first. The previous attempt is kept and served with the "
                   "question. Use after fixing a question (recrop, text, key).",
    "inputSchema": {
        "type": "object",
        "properties": {
            "ids": {"type": "array", "items": {"type": "string"}, "description": "Queue ids (question id, key:<id> or dispute:<id>)."},
            "front": {"type": "boolean", "default": True},
            "note": {"type": "string", "description": "What was fixed; shown to the next solver."},
        },
        "required": ["ids"],
    },
})

TOOL_DEFS.append({
    "name": "pyq_needs_human",
    "description": "List queue rows held for a human (flagged twice, or ruled question_defective / unresolvable), "
                   "with the last attempt's reason. AI claims never serve them; fix the question, then pyq_requeue.",
    "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "default": 10},
                                                     "offset": {"type": "integer", "default": 0}}},
})

TOOL_DEFS.append({
    "name": "pyq_lease",
    "description": "Extend or release your claim on queue rows. extend = a fresh 30-minute lease (long figure "
                   "batches); release = hand them back untouched (claimed -> pending, recheck -> flagged), keeping "
                   "their place, e.g. when you cannot solve them now. Only rows still out on a claim are changed.",
    "inputSchema": {"type": "object", "properties": {
        "ids": {"type": "array", "items": {"type": "string"}, "maxItems": 50},
        "action": {"type": "string", "enum": ["extend", "release"], "default": "extend"}},
        "required": ["ids"]},
})

TOOL_NAMES = {t["name"] for t in TOOL_DEFS}

# Key tasks (mcp-content-os.md section 6): questions with no answer key are queued as `key:<question id>` (the
# explain row for the same question keeps the bare id). The model returns {id, key, why, confidence}; the server
# merge writes the key (answer_source=ai_key) and queues the explanation next.
KEY_PREFIX = "key:"
KEY_AGREE_CONFIDENCE = 0.8  # below this a key result is held back as flagged for a second look
# Dispute cases (user, 2026-12-18): a flagged explain result opens `dispute:<question id>`, served with the flag
# reason as a headstart instead of a blind re-solve. Result {id, ruling, why, confidence, key?, fix?, + optional
# explanation/hints/key_equations}; key_correct / key_wrong with enough confidence become agree (merged by outsie),
# question_defective / unresolvable stay flagged for a human with the suggested fix.
DISPUTE_PREFIX = "dispute:"
DISPUTE_RULINGS = ("key_correct", "key_wrong", "question_defective", "unresolvable")
DISPUTE_AGREE_CONFIDENCE = {"key_correct": 0.8, "key_wrong": 0.9}
KEY_SOURCES = ("official_pdf", "official_web", "ai")
FRONT_PRIORITY = 100
# No flag -> reflag loops (user, 2026-12-18): every flagged submission counts an attempt. At MAX_FLAGS, or on a
# question_defective / unresolvable ruling, the row goes to 'needs_human' and no AI claim serves it again; a
# human fixes the question and pyq_requeue resets the count. A flagged explain row whose dispute case exists
# becomes 'disputed' (the dispute is the one place it is worked, never the flagged review as well).
MAX_FLAGS = 2
HUMAN_RULINGS = ("question_defective", "unresolvable")
_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"


def kind_of(qid: str) -> str:
    if qid.startswith(KEY_PREFIX):
        return "key"
    if qid.startswith(DISPUTE_PREFIX):
        return "dispute"
    return "explain"


def base_id(qid: str) -> str:
    for p in (KEY_PREFIX, DISPUTE_PREFIX):
        if qid.startswith(p):
            return qid[len(p):]
    return qid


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


def _explain_errors(obj: dict[str, Any], idx: int, qid: str) -> list[str]:
    """hints / explanation / key_equations checks, shared by explain items and dispute rulings that carry them."""
    errors = []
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
    return errors


def _explain_key_errors(obj: dict[str, Any], idx: int, qid: str, db: DB | None) -> list[str]:
    """Keyless explain tasks may carry the key they established: key + key_source (+ key_evidence if official)."""
    if "key" not in obj:
        return []
    errs = []
    p = _payload_of(db, qid)
    labels = [str(o.get("label")) for o in p.get("options") or [] if isinstance(o, dict) and o.get("label")]
    if e := check_key(obj["key"], p.get("qtype"), labels):
        errs.append(f"Line {idx} ({qid}): {e}")
    src = obj.get("key_source")
    if src not in KEY_SOURCES:
        errs.append(f"Line {idx} ({qid}): 'key_source' must be one of {list(KEY_SOURCES)} when 'key' is given")
    elif src != "ai" and len(str(obj.get("key_evidence") or "").split()) < 5:
        errs.append(f"Line {idx} ({qid}): 'key_evidence' must say where the official key was found (file/page or URL)")
    return errs


def _dispute_errors(obj: dict[str, Any], idx: int, qid: str, db: DB | None) -> list[str]:
    errs = []
    ruling = obj.get("ruling")
    if ruling not in DISPUTE_RULINGS:
        errs.append(f"Line {idx} ({qid}): 'ruling' must be one of {list(DISPUTE_RULINGS)}")
    why = obj.get("why") or ""
    if not isinstance(why, str) or len(why.split()) < 20:
        errs.append(f"Line {idx} ({qid}): 'why' too short (<20 words)")
    conf = obj.get("confidence")
    if not isinstance(conf, (int, float)) or isinstance(conf, bool) or not 0 <= conf <= 1:
        errs.append(f"Line {idx} ({qid}): 'confidence' must be a number in [0, 1]")
    if ruling == "key_wrong":
        p = _payload_of(db, qid)
        labels = [str(o.get("label")) for o in p.get("options") or [] if isinstance(o, dict) and o.get("label")]
        if "key" not in obj:
            errs.append(f"Line {idx} ({qid}): ruling key_wrong needs the correct 'key'")
        elif e := check_key(obj["key"], p.get("qtype"), labels):
            errs.append(f"Line {idx} ({qid}): {e}")
    if ruling == "question_defective" and not str(obj.get("fix") or "").strip():
        errs.append(f"Line {idx} ({qid}): ruling question_defective needs 'fix' (what to correct)")
    if ruling in ("key_correct", "key_wrong") and any(k in obj for k in ("explanation", "hints", "key_equations")):
        errs += _explain_errors(obj, idx, qid)
    return errs


def _dispute_status(obj: dict[str, Any]) -> str:
    need = DISPUTE_AGREE_CONFIDENCE.get(obj.get("ruling"))
    return "agree" if need is not None and obj.get("confidence", 0) >= need else "flagged"


def _open_dispute(c: Any, qid: str, obj: dict[str, Any], now: float) -> bool:
    """A flagged explain result opens a dispute case seeded with the flag reason (not for re-flagged disputes)."""
    row = c.execute("SELECT exam, payload FROM pyq_queue WHERE id = ?", (qid,)).fetchone()
    try:
        p = json.loads(row["payload"]) if row else {}
    except Exception:
        p = {}
    if not isinstance(p, dict):
        p = {}
    p = {k: v for k, v in p.items() if k not in ("previous_attempt", "requeue_note")}
    p.update(id=DISPUTE_PREFIX + qid, task="dispute",
             headstart={k: obj[k] for k in ("verdict", "key_note", "problem", "key", "key_source") if k in obj})
    cur = c.execute(
        "INSERT OR IGNORE INTO pyq_queue (id, exam, payload, status, updated_at, priority) VALUES (?,?,?,'pending',?,?)",
        (DISPUTE_PREFIX + qid, row["exam"] if row else "", json.dumps(p, ensure_ascii=False), now, FRONT_PRIORITY // 2),
    )
    return cur.rowcount > 0


def open_disputes_for_flagged(db: DB) -> dict[str, Any]:
    """Backfill: every flagged explain row with a result gets its dispute case (idempotent)."""
    now = time.time()
    opened = 0
    with db.conn() as c:
        rows = c.execute(f"SELECT id, result FROM pyq_queue WHERE status = 'flagged' AND id NOT LIKE '{KEY_PREFIX}%' "
                         f"AND id NOT LIKE '{DISPUTE_PREFIX}%' AND result IS NOT NULL").fetchall()
        for r in rows:
            try:
                obj = json.loads(r["result"])
            except Exception:
                continue
            if isinstance(obj, dict) and _open_dispute(c, r["id"], obj, now):
                opened += 1
            c.execute("UPDATE pyq_queue SET status = 'disputed', updated_at = ? WHERE id = ? AND status = 'flagged' "
                      "AND EXISTS (SELECT 1 FROM pyq_queue d WHERE d.id = ?)", (now, r["id"], DISPUTE_PREFIX + r["id"]))
    return {"opened": opened, "flagged_seen": len(rows), "queue": _status(db)}


def _needs_human(db: DB, args: dict[str, Any]) -> dict[str, Any]:
    """Rows the AI may not claim again: the question needs a human fix (text, key, figure), then pyq_requeue."""
    limit = max(1, min(50, int(args.get("limit") or 10)))
    offset = max(0, int(args.get("offset") or 0))
    rows = db.conn().execute(
        f"SELECT id, exam, result, attempts FROM pyq_queue WHERE status = 'needs_human' "
        f"ORDER BY {EXAM_PRIORITY}, id LIMIT ? OFFSET ?", (limit, offset)).fetchall()
    out = []
    for r in rows:
        try:
            res = json.loads(r["result"]) if r["result"] else {}
        except Exception:
            res = {}
        out.append({"id": r["id"], "exam": r["exam"], "attempts": r["attempts"],
                    "last": {k: res[k] for k in ("ruling", "verdict", "key_note", "problem", "why", "fix", "key",
                                                 "confidence") if k in res}})
    total = db.conn().execute("SELECT COUNT(*) AS n FROM pyq_queue WHERE status = 'needs_human'").fetchone()["n"]
    return {"total": total, "items": out}


def _requeue(db: DB, args: dict[str, Any]) -> dict[str, Any]:
    ids = [str(x).strip() for x in (args.get("ids") or []) if str(x).strip()][:200]
    if not ids:
        raise ValueError("ids required")
    front = args.get("front", True) is not False
    note = str(args.get("note") or "").strip()[:1000]
    now = time.time()
    done, missing = [], []
    with db.conn() as c:
        top = c.execute("SELECT COALESCE(MAX(priority), 0) AS m FROM pyq_queue").fetchone()["m"]
        prio = max(top + 1, FRONT_PRIORITY) if front else 0
        for qid in ids:
            row = c.execute("SELECT payload FROM pyq_queue WHERE id = ?", (qid,)).fetchone()
            if row is None:
                missing.append(qid)
                continue
            try:
                p = json.loads(row["payload"])
            except Exception:
                p = {}
            if isinstance(p, dict) and note:
                p["requeue_note"] = note
            c.execute("UPDATE pyq_queue SET status = 'pending', claimed_at = NULL, priority = ?, payload = ?, "
                      "attempts = 0, updated_at = ? WHERE id = ?", (prio, json.dumps(p, ensure_ascii=False), now, qid))
            done.append(qid)
    return {"requeued": done, "missing": missing, "front": front, "queue": _status(db)}


def _lease(db: DB, args: dict[str, Any]) -> dict[str, Any]:
    ids = [str(x).strip() for x in (args.get("ids") or []) if str(x).strip()][:50]
    if not ids:
        raise ValueError("ids required")
    action = str(args.get("action") or "extend").lower()
    if action not in ("extend", "release"):
        raise ValueError("action must be extend or release")
    now = time.time()
    changed, skipped = [], []
    with db.conn() as c:
        for qid in ids:
            row = c.execute("SELECT status FROM pyq_queue WHERE id = ?", (qid,)).fetchone()
            if row is None or row["status"] not in ("claimed", "recheck"):
                skipped.append(qid)
                continue
            if action == "extend":
                c.execute("UPDATE pyq_queue SET claimed_at = ?, updated_at = ? WHERE id = ?", (now, now, qid))
            else:
                back = "pending" if row["status"] == "claimed" else "flagged"
                c.execute("UPDATE pyq_queue SET status = ?, claimed_at = NULL, updated_at = ? WHERE id = ?",
                          (back, now, qid))
            changed.append(qid)
    out: dict[str, Any] = {"action": action, "changed": changed, "skipped_not_claimed": skipped}
    if action == "extend":
        out["lease_until"] = now + LEASE_SECONDS
    return out


def _status(db: DB) -> dict[str, Any]:
    rows = db.conn().execute(
        "SELECT status, COUNT(*) AS n FROM pyq_queue GROUP BY status"
    ).fetchall()
    counts = {"pending": 0, "claimed": 0, "recheck": 0, "agree": 0, "flagged": 0, "disputed": 0, "needs_human": 0,
              "merged": 0, "void": 0}
    for r in rows:
        counts[r["status"]] = r["n"]
    counts["total"] = sum(counts.values())
    keys = db.conn().execute(
        f"SELECT status, COUNT(*) AS n FROM pyq_queue WHERE id LIKE '{KEY_PREFIX}%' GROUP BY status"
    ).fetchall()
    counts["key_tasks"] = {r["status"]: r["n"] for r in keys}
    disp = db.conn().execute(
        f"SELECT status, COUNT(*) AS n FROM pyq_queue WHERE id LIKE '{DISPUTE_PREFIX}%' GROUP BY status"
    ).fetchall()
    counts["dispute_cases"] = {r["status"]: r["n"] for r in disp}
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
    where += _kind_where(kind) + _figures_where(args.get("figures"))

    with db.conn() as c:
        rows = c.execute(
            f"SELECT id, payload, result FROM pyq_queue WHERE {where} ORDER BY priority DESC, {EXAM_PRIORITY}, id LIMIT ?",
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

    questions = [_tag(_review_question(r["payload"], r["result"]), r["id"]) for r in rows]
    out: dict[str, Any] = {"claimed": len(questions), "questions": questions}
    kinds = {kind_of(r["id"]) for r in rows}
    if "key" in kinds:
        out["key_task"] = KEY_TASK_NOTE
    if "dispute" in kinds:
        out["dispute_task"] = DISPUTE_TASK_NOTE
    return out


KEY_TASK_NOTE = ("Questions with task 'key' have no answer key yet: solve them and return one line each "
                 '{"id", "key", "why", "confidence"}: key = "C" (MCQ), "A,C" (MSQ) or "42" / "1.2:1.4" (NAT), '
                 "using the option labels given; why = the working that fixes the answer (20+ words); confidence = "
                 f"0..1 (results below {KEY_AGREE_CONFIDENCE} are held back for review). The explanation is queued "
                 "separately once the key is merged.")


DISPUTE_TASK_NOTE = ("Questions with task 'dispute' were flagged by an earlier solver; 'headstart' says why "
                     "(verdict, key_note, problem). Start from that reason instead of a blind re-solve: check the "
                     "claim (re-derive, look at the figure view_url, the source PDF on outdev, official answer keys "
                     "online) and return one line each {\"id\", \"ruling\", \"why\", \"confidence\", \"key\"?, "
                     "\"fix\"?, \"explanation\"?, \"hints\"?, \"key_equations\"?}. ruling = key_correct (the stored "
                     "key stands; add the full explanation/hints/key_equations so it can be published), key_wrong "
                     "(give the correct 'key' + full explanation; needs confidence >= 0.9), question_defective "
                     "(text/options/figure are broken: say what to fix in 'fix') or unresolvable. why = 20+ words.")


# A row "has figures" when its payload carries any figure, or its text points at a picture that is missing
# ("(figure)" placeholders). figures=none is for clients that cannot see images (e.g. Gemini drops MCP image blocks).
_HAS_FIG = ("(COALESCE(json_array_length(json_extract(payload, '$.figures')), 0) > 0 "
            "OR payload LIKE '%(figure%')")


def _figures_where(figures: Any) -> str:
    f = str(figures or "any").strip().lower()
    if f == "none":
        return f" AND NOT {_HAS_FIG}"
    if f == "only":
        return f" AND {_HAS_FIG}"
    return ""


def _kind_where(kind: str) -> str:
    if kind == "key":
        return f" AND id LIKE '{KEY_PREFIX}%'"
    if kind == "dispute":
        return f" AND id LIKE '{DISPUTE_PREFIX}%'"
    if kind == "explain":
        return f" AND id NOT LIKE '{KEY_PREFIX}%' AND id NOT LIKE '{DISPUTE_PREFIX}%'"
    return ""


def _tag(q: Any, qid: str) -> Any:
    if isinstance(q, dict):
        q.setdefault("task", kind_of(qid))
    return q


PREVIOUS_KEYS = ("verdict", "key_note", "problem", "hints", "explanation", "key_equations", "at", "served",
                 "key", "why", "confidence", "ruling", "fix", "key_source", "key_evidence")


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
    where += _kind_where((args.get("kind") or "").strip().lower()) + _figures_where(args.get("figures"))
    with db.conn() as c:
        rows = c.execute(
            f"SELECT id, payload, result FROM pyq_queue WHERE {where} ORDER BY priority DESC, {EXAM_PRIORITY}, id LIMIT ?",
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
        if kind_of(qid.strip()) == "dispute":
            errors += _dispute_errors(obj, idx, qid.strip(), db)
            items.append(obj)
            continue
        errors += _explain_key_errors(obj, idx, qid.strip(), db)

        for req in ("verdict", "hints", "explanation", "key_equations", "key_note"):
            if req not in obj:
                errors.append(f"Line {idx} ({qid}): missing '{req}'")

        verdict = obj.get("verdict")
        if verdict not in ("agree", "disagree", "unsure"):
            errors.append(f"Line {idx} ({qid}): invalid verdict '{verdict}'")

        errors += _explain_errors(obj, idx, qid)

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
    human_n = 0
    disputes = 0
    with db.conn() as c:
        for obj in items:
            qid = obj["id"].strip()
            kind = kind_of(qid)
            row = c.execute("SELECT attempts FROM pyq_queue WHERE id = ?", (qid,)).fetchone()
            attempts = int(row["attempts"] or 0) if row else 0
            if kind == "key":
                obj = {**obj, "kind": "key"}
                status = "agree" if obj["confidence"] >= KEY_AGREE_CONFIDENCE else "flagged"
            elif kind == "dispute":
                obj = {**obj, "kind": "dispute"}
                status = _dispute_status(obj)
                if status == "flagged" and obj.get("ruling") in HUMAN_RULINGS:
                    status = "needs_human"
            else:
                status = "agree" if obj.get("verdict") == "agree" else "flagged"
                if status == "flagged":
                    if _open_dispute(c, qid, obj, now):
                        disputes += 1
                    if c.execute("SELECT 1 FROM pyq_queue WHERE id = ?", (DISPUTE_PREFIX + qid,)).fetchone():
                        status = "disputed"
                elif status == "agree":  # solved after all: an open dispute case for it is moot
                    c.execute("UPDATE pyq_queue SET status = 'void', updated_at = ? WHERE id = ? "
                              "AND status IN ('pending','claimed')", (now, DISPUTE_PREFIX + qid))
            if status == "flagged":
                attempts += 1
                if attempts >= MAX_FLAGS:
                    status = "needs_human"
            if status == "agree":
                agree_n += 1
            elif status == "needs_human":
                human_n += 1
            else:
                flagged_n += 1
            res_json = json.dumps(obj, ensure_ascii=False)
            cur = c.execute(
                "UPDATE pyq_queue SET status = ?, result = ?, attempts = ?, updated_at = ? WHERE id = ?",
                (status, res_json, attempts, now, qid),
            )
            if cur.rowcount == 0:
                c.execute(
                    "INSERT INTO pyq_queue (id, exam, payload, status, result, updated_at) VALUES (?,?,?,?,?,?)",
                    (qid, "", "{}", status, res_json, now),
                )
    st = _status(db)
    return {"ok": True, "submitted": len(items), "agree": agree_n, "flagged": flagged_n,
            "needs_human": human_n, "disputes_opened": disputes, "queue": st}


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
        elif name == "pyq_needs_human":
            out = _needs_human(db, args)
        elif name == "pyq_requeue":
            out = _requeue(db, args)
        elif name == "pyq_lease":
            out = _lease(db, args)
        else:
            return json.dumps({"error": f"unknown tool: {name}"}), True
        return json.dumps(out, ensure_ascii=False), False
    except Exception as e:
        return json.dumps({"error": str(e)}), True
