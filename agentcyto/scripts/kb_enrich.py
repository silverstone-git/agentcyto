"""Section enrichment for KB retrieval (table kb_section_enrich, used by retrieval.py).

For every heading's own text, a fast model writes a summary, search keywords/synonyms, named results and
likely student questions. Retrieval matches questions against this index and pulls the matching sections'
passages into the fused ranking (+5 points hit@1, +9 hit@3 on the 142-question textbook eval).

  # generate for documents that have no enrichment yet (resumable; run inside the bff container or locally)
  python agentcyto/scripts/kb_enrich.py run [--docs id,id | --skills physics] [--model heavy-strict] [--conc 3] [--dry]
  # NCERT books (doc id contains 'ncert') get a school-student prompt; the rest a GATE/NET one
  # import rows produced elsewhere (same schema, or retrieval_lab's enrich.db `sec` table)
  python agentcyto/scripts/kb_enrich.py import path/to/enrich.db [--map old_doc_id=new_doc_id ...]
  python agentcyto/scripts/kb_enrich.py status

Env: AGENCYTO_DB (default agentcyto/state/agentcyto.db), GATEWAY_URL + LITELLM_MASTER_KEY for `run`.
Rows are keyed by heading node id + ordinal; after a document is re-ingested with different content its old
rows stop matching (ignored at query time) and `run` regenerates them.
"""
import argparse, json, os, sqlite3, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]          # repo: .../agentcyto/agentcyto ; container: /app
os.environ.setdefault("AGENCYTO_DB", str(HERE / "state" / "agentcyto.db"))
sys.path[:0] = [str(HERE / "bff"), str(HERE)]       # db.py lives in bff/ (repo) or /app (container)

from db import DB  # noqa: E402

PROMPT = """You index a textbook section for a search engine used by {audience}.
Read the section and return JSON:
{{"summary": "2 sentences: what this section establishes",
 "keywords": ["12-20 search terms: technical terms, standard names of laws/equations/effects, common synonyms and
               abbreviations students use, symbols spelled out (e.g. 'hbar', 'Rydberg constant')"],
 "results": ["named results or key formulas stated or derived here, in words (e.g. 'Bohr energy levels E_n = -13.6 eV/n^2')"],
 "questions": ["4 short questions a student might ask that this section answers"],
 "kind": "derivation|concept|worked-example|problems|front-matter|other"}}

Section: {crumb}
Text:
{text}"""

AUDIENCE_PG = "students (GATE / CSIR NET / TIFR / JEST)"
AUDIENCE_SCHOOL = "school students (CBSE boards, JEE, NEET, CUET); keywords should include the words a Class 6-12 student would type"


def audience(doc_id: str) -> str:
    return AUDIENCE_SCHOOL if "ncert" in doc_id else AUDIENCE_PG


HEADS = ("chapter", "section", "subsection", "subsubsection")
LEVEL = {"chapter": 1, "section": 2, "subsection": 3, "subsubsection": 4}


def fts_body(crumb: str, data: dict) -> str:
    flat = lambda k: " ; ".join(str(x) for x in (data.get(k) or []) if x)  # noqa: E731
    return "\n".join([crumb, str(data.get("summary") or ""), flat("keywords"), flat("results"), flat("questions")])


def units(db: DB, doc_id: str) -> list[dict]:
    """Each heading's own span (up to the next heading of any level); tiny spans are skipped."""
    with db.conn() as c:
        title = (c.execute("SELECT title FROM kb_documents WHERE id=?", (doc_id,)).fetchone() or [doc_id])[0]
        hs = [dict(r) for r in c.execute(
            f"SELECT id, type, title, ordinal FROM kb_nodes WHERE document_id=? AND type IN ({','.join('?' * 4)}) "
            "ORDER BY ordinal", (doc_id, *HEADS)).fetchall()]
        last = c.execute("SELECT MAX(ordinal) FROM kb_nodes WHERE document_id=?", (doc_id,)).fetchone()[0] or 0
    out, stack = [], []
    for i, h in enumerate(hs):
        lvl = LEVEL[h["type"]]
        stack = [s for s in stack if s[0] < lvl] + [(lvl, (h["title"] or "").strip("# ").strip())]
        own_end = hs[i + 1]["ordinal"] if i + 1 < len(hs) else last + 1
        with db.conn() as c:
            rows = c.execute("SELECT type, content, latex FROM kb_nodes WHERE document_id=? AND ordinal>? AND ordinal<? "
                             "AND type IN ('paragraph','equation') ORDER BY ordinal", (doc_id, h["ordinal"], own_end)).fetchall()
        text = "\n".join(f"$${r['latex']}$$" if r["type"] == "equation" and r["latex"] else (r["content"] or "")
                         for r in rows)
        if len(text) < 400:
            continue
        out.append({"id": h["id"], "document_id": doc_id, "ordinal": h["ordinal"], "own_end": own_end, "level": lvl,
                    "crumb": " › ".join([title] + [t for _, t in stack]), "text": text[:7000]})
    return out


def chat(prompt: str, model: str) -> dict | None:
    import gw  # bff/gw.py: served model from headers, empty replies raise with finish_reason
    url = os.environ.get("GATEWAY_URL", "http://gateway:4000")
    key = os.environ.get("LITELLM_MASTER_KEY") or os.environ.get("MASTER_KEY", "")
    for attempt in range(3):
        try:
            # Thinking off: the JSON fields don't need it, and Nemotron reasoning once ate the whole max_tokens.
            rep = gw.chat_sync(url, key, model, [{"role": "user", "content": prompt}], max_tokens=4000,
                               temperature=0, json_mode=True, reasoning_effort="none", timeout=300,
                               headers={"x-gw-job": "agentcyto-kb-enrich"})
            out = rep.json()
            if isinstance(out, list) and out and isinstance(out[0], dict):
                out = out[0]
            if isinstance(out, dict):
                out["_served"] = rep.served  # R7: the backend that wrote it, kept with the row
                return out
            print(f"  no JSON object from {rep.served} (attempt {attempt + 1})", file=sys.stderr, flush=True)
        except gw.GatewayError as exc:
            print(f"  gateway: {str(exc)[:200]} (attempt {attempt + 1})", file=sys.stderr, flush=True)
            # heavy-strict exhausted (every allowed backend failed) or refused: back off; a re-run retries the rest
            time.sleep(60 if exc.rate_limited else (120 * (attempt + 1) if model == gw.STRICT_ALIAS else 3 + 5 * attempt))
        except Exception as exc:  # noqa: BLE001
            print(f"  {type(exc).__name__}: {str(exc)[:200]} (attempt {attempt + 1})", file=sys.stderr, flush=True)
            time.sleep(3 + 5 * attempt)
    return None


def run(db: DB, docs: list[str], model: str, conc: int, dry: bool = False) -> None:
    with db.conn() as c:
        done = {r[0] for r in c.execute("SELECT s.id FROM kb_section_enrich s JOIN kb_nodes n "
                                        "ON n.id=s.id AND n.ordinal=s.ordinal")}
    todo = [u for d in docs for u in units(db, d) if u["id"] not in done]
    print(len(todo), "sections to enrich", flush=True)
    if dry:
        return
    lock, n, failed = threading.Lock(), [0], [0]

    def one(u):
        out = chat(PROMPT.format(audience=audience(u["document_id"]), crumb=u["crumb"], text=u["text"]), model)
        with lock:
            if not out:
                failed[0] += 1
                return
            db.kb_enrich_upsert({**u, "kind": str(out.get("kind") or ""), "data": json.dumps(out, ensure_ascii=False)},
                                fts_body(u["crumb"], out))
            n[0] += 1
            if n[0] % 50 == 0:
                print(n[0], "done", flush=True)

    with ThreadPoolExecutor(conc) as ex:
        list(ex.map(one, todo))
    print(f"finished: {n[0]} enriched, {failed[0]} failed (re-run to retry)")


def import_db(db: DB, path: str, doc_map: dict[str, str] | None = None) -> None:
    src = sqlite3.connect(path)
    src.row_factory = sqlite3.Row
    tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "kb_section_enrich" in tables:
        rows = [dict(r) for r in src.execute("SELECT * FROM kb_section_enrich")]
    else:  # retrieval_lab/enrich.db
        rows = [{"id": r["id"], "document_id": r["doc"], "ordinal": r["ordinal"], "own_end": r["own_end"],
                 "level": r["level"], "crumb": r["crumb"], "kind": r["kind"], "data": r["data"]}
                for r in src.execute("SELECT * FROM sec")]
    for r in rows:  # same file ingested under another document id (e.g. another skill folder or file name)
        new = (doc_map or {}).get(r["document_id"])
        if new:
            r["id"] = new + r["id"][len(r["document_id"]):]
            r["document_id"] = new
    with db.conn() as c:
        live = {(r[0], r[1]) for r in c.execute("SELECT id, ordinal FROM kb_nodes WHERE type IN ('chapter','section',"
                                                "'subsection','subsubsection')")}
    ok = 0
    for r in rows:
        if (r["id"], int(r["ordinal"])) not in live:
            continue
        db.kb_enrich_upsert(r, fts_body(r["crumb"], json.loads(r["data"])))
        ok += 1
    print(f"imported {ok} of {len(rows)} rows ({len(rows) - ok} did not match a live heading)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "import", "status"])
    ap.add_argument("path", nargs="?")
    ap.add_argument("--docs", default="")
    ap.add_argument("--skills", default="")
    ap.add_argument("--model", default="heavy-strict")  # R7 quality floor (was gemini-flash-lite)
    ap.add_argument("--conc", type=int, default=3)
    ap.add_argument("--dry", action="store_true", help="run: only count the sections to enrich")
    ap.add_argument("--map", action="append", default=[], help="import: old_doc_id=new_doc_id (repeatable)")
    a = ap.parse_args()
    db = DB(os.environ["AGENCYTO_DB"])
    if a.cmd == "import":
        import_db(db, a.path, dict(m.split("=", 1) for m in a.map))
    elif a.cmd == "status":
        counts = db.kb_enrich_counts()
        for d in db.kb_list_documents():
            print(f"{counts.get(d['id'], 0):6d}  {d['id']}")
    else:
        docs = [x for x in a.docs.split(",") if x] or (
            db.kb_doc_ids_for_skills(a.skills.split(",")) if a.skills else [d["id"] for d in db.kb_list_documents()])
        run(db, docs, a.model, a.conc, a.dry)


if __name__ == "__main__":
    main()
