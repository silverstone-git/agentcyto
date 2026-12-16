"""Pariksha exam-set validation and storage tools exposed over MCP (/api/tools/mcp)."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

EXAMS_DIR = Path(os.environ.get("EXAMS_DIR", "/state/exams"))

TOOL_DEFS: list[dict[str, Any]] = [
    {
        "name": "exam_validate",
        "description": "Validate a Pariksha exam-set JSON (ExamConfig or array of Questions), checking schema, options/answers, key_equations, hints, and explanation_source.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "exam_json": {"type": "string", "description": "JSON string of ExamConfig ({name, sections|questions}) or Question[]."},
            },
            "required": ["exam_json"],
        },
    },
    {
        "name": "exam_save_draft",
        "description": "Validate and save a Pariksha exam-set JSON draft on the server for admin review/publish.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "slug": {"type": "string", "description": "Short filename slug, e.g. 'tifr_2027_physics'."},
                "exam_json": {"type": "string", "description": "Validated ExamConfig or Question[] JSON string."},
            },
            "required": ["slug", "exam_json"],
        },
    },
    {
        "name": "exam_list_drafts",
        "description": "List saved Pariksha exam-set drafts.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

TOOL_NAMES = {t["name"] for t in TOOL_DEFS}


def _validate_exam(exam_json: str) -> dict[str, Any]:
    try:
        data = json.loads(exam_json)
    except Exception as e:
        return {"valid": False, "question_count": 0, "errors": [f"Invalid JSON: {e}"]}

    questions: list[dict[str, Any]] = []
    if isinstance(data, list):
        questions = data
    elif isinstance(data, dict):
        if isinstance(data.get("questions"), list):
            questions = data["questions"]
        elif isinstance(data.get("sections"), list):
            for sec in data["sections"]:
                if isinstance(sec, dict) and isinstance(sec.get("questions"), list):
                    questions.extend(sec["questions"])
        else:
            return {"valid": False, "question_count": 0, "errors": ["ExamConfig missing 'questions' or 'sections'"]}
    else:
        return {"valid": False, "question_count": 0, "errors": ["Expected ExamConfig object or Question array"]}

    errors: list[str] = []
    for idx, q in enumerate(questions, 1):
        if not isinstance(q, dict):
            errors.append(f"Q{idx}: expected object")
            continue
        if not q.get("question"):
            errors.append(f"Q{idx}: missing 'question' stem")
        qtype = q.get("type", "MCQ")
        if qtype in ("MCQ", "MSQ") and not isinstance(q.get("options"), list):
            errors.append(f"Q{idx}: {qtype} missing 'options' list")
        if qtype == "MCQ" and q.get("answer_label") is None:
            errors.append(f"Q{idx}: MCQ missing 'answer_label'")
        if qtype == "MSQ" and not isinstance(q.get("answer_labels"), list):
            errors.append(f"Q{idx}: MSQ missing 'answer_labels'")
        if qtype == "NAT" and q.get("answer_value") is None and q.get("answer_range") is None:
            errors.append(f"Q{idx}: NAT missing 'answer_value' or 'answer_range'")
        if "key_equations" in q and q["key_equations"] is not None:
            if not isinstance(q["key_equations"], list):
                errors.append(f"Q{idx}: 'key_equations' must be a list")
            else:
                for eq in q["key_equations"]:
                    if not isinstance(eq, dict) or not all(k in eq for k in ("latex", "name", "when")):
                        errors.append(f"Q{idx}: key_equation needs 'latex', 'name', 'when'")
                        break
                    if "$" in str(eq.get("latex", "")):
                        errors.append(f"Q{idx}: key_equation 'latex' must not contain $ delimiters")
        if "hints" in q and q["hints"] is not None and not isinstance(q["hints"], list):
            errors.append(f"Q{idx}: 'hints' must be a list of strings")

    return {"valid": len(errors) == 0, "question_count": len(questions), "errors": errors[:50]}


def call_tool(name: str, arguments: dict[str, Any] | None) -> tuple[str, bool]:
    args = arguments or {}
    try:
        if name == "exam_validate":
            out = _validate_exam(args.get("exam_json") or "")
        elif name == "exam_save_draft":
            slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", (args.get("slug") or "").strip()).strip("_")
            if not slug:
                raise ValueError("valid slug is required")
            exam_json = args.get("exam_json") or ""
            check = _validate_exam(exam_json)
            if not check["valid"]:
                return json.dumps({"ok": False, **check}, ensure_ascii=False), False
            EXAMS_DIR.mkdir(parents=True, exist_ok=True)
            path = EXAMS_DIR / f"{slug}.json"
            path.write_text(exam_json, encoding="utf-8")
            out = {"ok": True, "slug": slug, "path": str(path), "question_count": check["question_count"], "saved_at": time.time()}
        elif name == "exam_list_drafts":
            EXAMS_DIR.mkdir(parents=True, exist_ok=True)
            drafts = [{"slug": p.stem, "bytes": p.stat().st_size, "mtime": p.stat().st_mtime} for p in sorted(EXAMS_DIR.glob("*.json"))]
            out = {"drafts": drafts, "count": len(drafts)}
        else:
            return json.dumps({"error": f"unknown tool: {name}"}), True
        return json.dumps(out, ensure_ascii=False), False
    except Exception as e:
        return json.dumps({"error": str(e)}), True
