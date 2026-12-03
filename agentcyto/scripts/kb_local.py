"""Local KB build + retrieval, using the BFF's own kb.py / retrieval.py (no server, no Docker).

  python agentcyto/scripts/kb_local.py build                  # ingest repo/<skill>/*.md (hash-skips unchanged)
  python agentcyto/scripts/kb_local.py ask "hydrogen energy levels" [--skills physics] [--docs id,id] [--json]

Index: agentcyto/state/agentcyto.db (git-ignored). Lexical retrieval only (llm=False, web=False),
i.e. the same path the BFF takes with llm_search off: probe + FTS5 bm25 + RRF + passage expansion.
"""
import argparse, asyncio, json, os, sys, time, uuid, warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # .../agentcyto (repo root)
os.environ.setdefault("KB_SOURCE_DIR", str(ROOT / "repo"))
os.environ.setdefault("AGENCYTO_DB", str(ROOT / "agentcyto" / "state" / "agentcyto.db"))
sys.path.insert(0, str(ROOT / "agentcyto" / "bff"))
warnings.filterwarnings("ignore", category=SyntaxWarning)

from db import DB          # noqa: E402
import kb as kbmod         # noqa: E402


class Capture:
    """Stands in for DB inside Retriever: keeps trace events, ignores usage."""
    def __init__(self, db): self.db, self.events = db, []
    def add_event(self, job_id, typ, data): self.events.append({"type": typ, "data": data}); return 0
    def record_usage(self, *a, **k): pass
    def __getattr__(self, name): return getattr(self.db, name)


def build(kb, force):
    t = time.time()
    print(kb.ingest_all(str(uuid.uuid4()), force=force))
    if kb.fts_outdated():
        print("migrate", kb.migrate_index())
    print(f"done in {time.time() - t:.0f}s")


def ask(db, kb, a):
    from retrieval import Retriever
    known = [d["id"] for d in db.kb_list_documents()]
    if a.skills:
        allowed = set(db.kb_doc_ids_for_skills(a.skills.split(",")))
        known = [d for d in known if d in allowed]
    docs = [d for d in a.docs.split(",") if d in known] if a.docs else known
    cap = Capture(db)
    r = Retriever(db=cap, kb=kb, job_id="local", session_id="local", gateway_url="", master_key="",
                  cfg={}, llm=False, web=False, price=lambda m, u: 0.0)
    ctx, info = asyncio.run(r.run(docs, [{"role": "user", "content": a.query}]))
    if a.json:
        print(json.dumps({"context": ctx, **(info or {})}, ensure_ascii=False, indent=1))
    else:
        print(ctx or "(no passages)")


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build"); b.add_argument("--force", action="store_true")
    q = sub.add_parser("ask"); q.add_argument("query")
    q.add_argument("--skills"); q.add_argument("--docs"); q.add_argument("--json", action="store_true")
    sub.add_parser("docs")
    a = p.parse_args()
    db = DB(os.environ["AGENCYTO_DB"]); kb = kbmod.KB(db)
    if a.cmd == "build": build(kb, a.force)
    elif a.cmd == "docs":
        for d in db.kb_list_documents(): print(d["id"], "|", d.get("skill"), "|", d.get("title"), "|", d.get("node_count"))
    else: ask(db, kb, a)


if __name__ == "__main__":
    main()
