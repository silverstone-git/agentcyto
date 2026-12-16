"""Non-AI-assisted progressive KB search tools exposed over MCP (/api/tools/mcp).

Models can list documents, inspect section outlines, run raw FTS5/BM25 searches,
grep directly across the Markdown source files, and read specific line ranges or nodes.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import kb
from db import DB

TOOL_DEFS: list[dict[str, Any]] = [
    {
        "name": "kb_list_docs",
        "description": "List ingested Knowledge Bank documents (id, title, file_name, node_count, equation_count). Optionally filter by skill folder (e.g. 'physics').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill": {"type": "string", "description": "Optional skill folder name, e.g. 'physics'."},
            },
        },
    },
    {
        "name": "kb_outline",
        "description": "Get the heading/section outline (chapter, section, subsection) of a KB document with line_start and line_end.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "doc_id": {"type": "string", "description": "Document ID from kb_list_docs."},
                "max_depth": {"type": "integer", "description": "1=chapter, 2=+section, 3=+subsection (default 3).", "default": 3},
            },
            "required": ["doc_id"],
        },
    },
    {
        "name": "kb_search",
        "description": "Raw SQLite FTS5/BM25 search over KB nodes and equations (no LLM rerank). Returns node_id, document_id, type, title, line_start, line_end, and content snippet.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "FTS5 search query (terms, phrases in quotes, OR/AND)."},
                "skill": {"type": "string", "description": "Optional skill filter."},
                "doc_id": {"type": "string", "description": "Optional document_id filter."},
                "node_type": {"type": "string", "description": "Optional node type filter (e.g. 'equation', 'paragraph', 'theorem', 'section')."},
                "limit": {"type": "integer", "description": "Max results (1-50, default 15).", "default": 15},
            },
            "required": ["query"],
        },
    },
    {
        "name": "kb_grep",
        "description": "Regex/substring grep directly across the raw Markdown files in the Knowledge Bank, returning file, line numbers, and context.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Python regex pattern (case-insensitive)."},
                "skill": {"type": "string", "description": "Optional skill filter."},
                "doc_id": {"type": "string", "description": "Optional document_id filter."},
                "context_lines": {"type": "integer", "description": "Lines of context before/after match (0-5, default 2).", "default": 2},
                "limit": {"type": "integer", "description": "Max matches to return (1-50, default 20).", "default": 20},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "kb_read",
        "description": "Read a line range from a KB document's Markdown file, or read a specific node_id from the index.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "doc_id": {"type": "string", "description": "Document ID (required when reading by line range)."},
                "start_line": {"type": "integer", "description": "1-based start line."},
                "end_line": {"type": "integer", "description": "1-based end line (max 250 lines per call)."},
                "node_id": {"type": "string", "description": "Optional node_id to read directly from kb_nodes."},
            },
        },
    },
]

TOOL_NAMES = {t["name"] for t in TOOL_DEFS}


def _resolve_doc_path(source_path: str) -> Path | None:
    p = Path(source_path)
    if p.is_file():
        return p
    candidate = kb.KB_DIR / source_path
    if candidate.is_file():
        return candidate
    return None


def _list_docs(db: DB, args: dict[str, Any]) -> dict[str, Any]:
    skill = (args.get("skill") or "").strip()
    rows = db.conn().execute(
        "SELECT id, title, file_name, source_path, node_count, equation_count, status "
        "FROM kb_documents WHERE status = 'ingested' ORDER BY id"
    ).fetchall()
    docs = []
    for r in rows:
        sp = r["source_path"]
        doc_skill = kb.skill_of(Path(sp))
        if skill and doc_skill != skill:
            continue
        docs.append({
            "doc_id": r["id"],
            "skill": doc_skill,
            "title": r["title"],
            "file_name": r["file_name"],
            "node_count": r["node_count"],
            "equation_count": r["equation_count"],
        })
    return {"docs": docs, "count": len(docs)}


def _outline(db: DB, args: dict[str, Any]) -> dict[str, Any]:
    doc_id = (args.get("doc_id") or "").strip()
    if not doc_id:
        raise ValueError("doc_id is required")
    max_depth = max(1, min(3, int(args.get("max_depth") or 3)))
    types = ["chapter", "section", "subsection"][:max_depth]
    placeholders = ",".join("?" for _ in types)
    rows = db.conn().execute(
        f"SELECT id, type, title, line_start, line_end FROM kb_nodes "
        f"WHERE document_id = ? AND type IN ({placeholders}) ORDER BY ordinal",
        (doc_id, *types),
    ).fetchall()
    return {
        "doc_id": doc_id,
        "outline": [
            {
                "node_id": r["id"],
                "type": r["type"],
                "title": r["title"],
                "line_start": r["line_start"],
                "line_end": r["line_end"],
            }
            for r in rows
        ],
    }


def _search(db: DB, args: dict[str, Any]) -> dict[str, Any]:
    query = (args.get("query") or "").strip()
    if not query:
        raise ValueError("query is required")
    skill = (args.get("skill") or "").strip()
    doc_id = (args.get("doc_id") or "").strip()
    node_type = (args.get("node_type") or "").strip()
    limit = max(1, min(50, int(args.get("limit") or 15)))

    where = ["kb_node_fts MATCH ?"]
    params: list[Any] = [query]
    if doc_id:
        where.append("n.document_id = ?")
        params.append(doc_id)
    if node_type:
        where.append("n.type = ?")
        params.append(node_type)

    sql = (
        "SELECT n.id, n.document_id, n.type, n.title, n.content, n.latex, n.line_start, n.line_end, "
        "d.source_path, bm25(kb_node_fts) AS rank "
        "FROM kb_node_fts "
        "JOIN kb_nodes n ON n.id = kb_node_fts.node_id "
        "JOIN kb_documents d ON d.id = n.document_id "
        f"WHERE {' AND '.join(where)} "
        "ORDER BY rank LIMIT ?"
    )
    params.append(limit * 2 if skill else limit)
    rows = db.conn().execute(sql, params).fetchall()

    results = []
    for r in rows:
        if skill and kb.skill_of(Path(r["source_path"])) != skill:
            continue
        text = r["content"] or r["latex"] or ""
        results.append({
            "node_id": r["id"],
            "doc_id": r["document_id"],
            "type": r["type"],
            "title": r["title"],
            "line_start": r["line_start"],
            "line_end": r["line_end"],
            "snippet": text[:500] + ("..." if len(text) > 500 else ""),
        })
        if len(results) >= limit:
            break
    return {"query": query, "results": results, "count": len(results)}


def _grep(db: DB, args: dict[str, Any]) -> dict[str, Any]:
    pattern = args.get("pattern") or ""
    if not pattern:
        raise ValueError("pattern is required")
    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except re.error as e:
        raise ValueError(f"invalid regex: {e}") from e

    skill = (args.get("skill") or "").strip()
    doc_id = (args.get("doc_id") or "").strip()
    ctx = max(0, min(5, int(args.get("context_lines") if args.get("context_lines") is not None else 2)))
    limit = max(1, min(50, int(args.get("limit") or 20)))

    if doc_id:
        rows = db.conn().execute(
            "SELECT id, source_path FROM kb_documents WHERE id = ? AND status = 'ingested'",
            (doc_id,),
        ).fetchall()
    else:
        rows = db.conn().execute(
            "SELECT id, source_path FROM kb_documents WHERE status = 'ingested' ORDER BY id"
        ).fetchall()

    matches = []
    for r in rows:
        if skill and kb.skill_of(Path(r["source_path"])) != skill:
            continue
        path = _resolve_doc_path(r["source_path"])
        if not path:
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for idx, line in enumerate(lines):
            if rx.search(line):
                lo = max(0, idx - ctx)
                hi = min(len(lines), idx + ctx + 1)
                matches.append({
                    "doc_id": r["id"],
                    "line": idx + 1,
                    "text": "\n".join(f"{i + 1}: {lines[i]}" for i in range(lo, hi)),
                })
                if len(matches) >= limit:
                    return {"pattern": pattern, "matches": matches, "truncated": True}
    return {"pattern": pattern, "matches": matches, "truncated": False}


def _read(db: DB, args: dict[str, Any]) -> dict[str, Any]:
    node_id = (args.get("node_id") or "").strip()
    if node_id:
        r = db.conn().execute(
            "SELECT id, document_id, type, title, content, latex, line_start, line_end "
            "FROM kb_nodes WHERE id = ?",
            (node_id,),
        ).fetchone()
        if not r:
            raise ValueError(f"node_id not found: {node_id}")
        return {
            "node_id": r["id"],
            "doc_id": r["document_id"],
            "type": r["type"],
            "title": r["title"],
            "line_start": r["line_start"],
            "line_end": r["line_end"],
            "content": r["content"],
            "latex": r["latex"],
        }

    doc_id = (args.get("doc_id") or "").strip()
    if not doc_id:
        raise ValueError("doc_id or node_id is required")
    row = db.conn().execute("SELECT source_path FROM kb_documents WHERE id = ?", (doc_id,)).fetchone()
    if not row:
        raise ValueError(f"doc_id not found: {doc_id}")
    path = _resolve_doc_path(row["source_path"])
    if not path:
        raise ValueError(f"source file not found for {doc_id}")

    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(1, int(args.get("start_line") or 1))
    end = int(args.get("end_line") or (start + 120))
    end = min(len(lines), max(start, min(end, start + 249)))
    text = "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))
    return {
        "doc_id": doc_id,
        "start_line": start,
        "end_line": end,
        "total_lines": len(lines),
        "text": text,
    }


def call_tool(db: DB, name: str, arguments: dict[str, Any] | None) -> tuple[str, bool]:
    """Execute a KB MCP tool synchronously. Returns (text_output, is_error)."""
    args = arguments or {}
    try:
        if name == "kb_list_docs":
            out = _list_docs(db, args)
        elif name == "kb_outline":
            out = _outline(db, args)
        elif name == "kb_search":
            out = _search(db, args)
        elif name == "kb_grep":
            out = _grep(db, args)
        elif name == "kb_read":
            out = _read(db, args)
        else:
            return json.dumps({"error": f"unknown tool: {name}"}), True
        return json.dumps(out, ensure_ascii=False), False
    except Exception as e:
        return json.dumps({"error": str(e)}), True
