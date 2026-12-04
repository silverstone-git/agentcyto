"""SQLite job store shared by the worker (writes) and the BFF (reads, enqueues, sets cancel flags).

WAL mode, short transactions, one row per job/pod. Table names are prefixed so they can live in agentcyto.db.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS pdf_jobs (
  id TEXT PRIMARY KEY, file_name TEXT NOT NULL, stem TEXT NOT NULL, pdf_path TEXT NOT NULL, pages INTEGER NOT NULL,
  skill TEXT, options TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'queued', stage_detail TEXT,
  pages_done INTEGER NOT NULL DEFAULT 0, est_usd REAL, spent_usd REAL NOT NULL DEFAULT 0, error TEXT,
  cancel_requested INTEGER NOT NULL DEFAULT 0, worker TEXT, heartbeat REAL, result TEXT,
  created_by TEXT, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS pdf_chunks (
  job_id TEXT NOT NULL, start INTEGER NOT NULL, "end" INTEGER NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  seconds REAL, rc INTEGER, PRIMARY KEY (job_id, start));
CREATE TABLE IF NOT EXISTS pdf_pages_flagged (
  job_id TEXT NOT NULL, page INTEGER NOT NULL, kind TEXT NOT NULL, detail TEXT, action TEXT, PRIMARY KEY (job_id, page, kind));
CREATE TABLE IF NOT EXISTS runpod_pods (
  pod_id TEXT PRIMARY KEY, gpu TEXT, cost_per_hr REAL, seqs INTEGER, pps REAL, api TEXT, status TEXT,
  created REAL, ready_at REAL, terminated_at REAL, verified_gone INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS pdf_kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS pdf_events (id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, at REAL, msg TEXT);
"""

TERMINAL = ("ready", "ingested", "error", "cancelled")


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        with self._c() as c:
            c.executescript(SCHEMA)

    def _c(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        return c

    # --- jobs -----------------------------------------------------------------------------------------------
    def add_job(self, *, file_name: str, stem: str, pdf_path: str, pages: int, skill: str | None, options: dict,
                est_usd: float | None, created_by: str | None = None) -> str:
        jid = uuid.uuid4().hex[:12]
        now = time.time()
        with self._c() as c:
            c.execute("INSERT INTO pdf_jobs (id,file_name,stem,pdf_path,pages,skill,options,est_usd,created_by,created,updated)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (jid, file_name, stem, pdf_path, pages, skill, json.dumps(options), est_usd, created_by, now, now))
        return jid

    def job(self, jid: str) -> dict | None:
        with self._c() as c:
            r = c.execute("SELECT * FROM pdf_jobs WHERE id=?", (jid,)).fetchone()
        return _job(r) if r else None

    def jobs(self, limit: int = 100) -> list[dict]:
        with self._c() as c:
            return [_job(r) for r in c.execute("SELECT * FROM pdf_jobs ORDER BY created DESC LIMIT ?", (limit,))]

    def claim(self, worker: str) -> dict | None:
        """Oldest queued job -> claimed (atomic). Jobs claimed by a dead worker (no heartbeat 10 min) are re-queued."""
        now = time.time()
        with self._c() as c:
            c.execute("UPDATE pdf_jobs SET status='queued', worker=NULL WHERE status NOT IN ('queued','ready','ingested',"
                      "'error','cancelled','paused','confirm') AND (heartbeat IS NULL OR heartbeat < ?)", (now - 600,))
            r = c.execute("SELECT id FROM pdf_jobs WHERE status='queued' AND cancel_requested=0 ORDER BY created LIMIT 1").fetchone()
            if not r:
                return None
            n = c.execute("UPDATE pdf_jobs SET status='claimed', worker=?, heartbeat=?, updated=? WHERE id=? AND status='queued'",
                          (worker, now, now, r["id"])).rowcount
        return self.job(r["id"]) if n else None

    def update(self, jid: str, **kw) -> None:
        if "result" in kw and not isinstance(kw["result"], str):
            kw["result"] = json.dumps(kw["result"])
        kw["updated"] = kw["heartbeat"] = time.time()
        cols = ", ".join(f"{k}=?" for k in kw)
        with self._c() as c:
            c.execute(f"UPDATE pdf_jobs SET {cols} WHERE id=?", (*kw.values(), jid))

    def cancel(self, jid: str | None = None) -> int:
        with self._c() as c:
            if jid:
                return c.execute("UPDATE pdf_jobs SET cancel_requested=1 WHERE id=?", (jid,)).rowcount
            return c.execute(f"UPDATE pdf_jobs SET cancel_requested=1 WHERE status NOT IN {TERMINAL}").rowcount

    def cancelled(self, jid: str) -> bool:
        with self._c() as c:
            r = c.execute("SELECT cancel_requested FROM pdf_jobs WHERE id=?", (jid,)).fetchone()
        return bool(r and r[0])

    def retry(self, jid: str) -> None:
        with self._c() as c:
            c.execute("UPDATE pdf_jobs SET status='queued', error=NULL, cancel_requested=0, worker=NULL WHERE id=?", (jid,))

    def pending(self) -> int:
        with self._c() as c:
            return c.execute("SELECT count(*) FROM pdf_jobs WHERE status='queued' AND cancel_requested=0").fetchone()[0]

    def remaining_pages(self) -> int:
        with self._c() as c:
            r = c.execute(f"SELECT coalesce(sum(pages - pages_done),0) FROM pdf_jobs WHERE status NOT IN {TERMINAL} "
                          "AND status != 'paused'").fetchone()
        return int(r[0] or 0)

    # --- chunks / flags / events -----------------------------------------------------------------------------
    def set_chunk(self, jid: str, start: int, end: int, status: str, rc: int | None = None, seconds: float | None = None,
                  attempt: bool = False) -> None:
        with self._c() as c:
            c.execute('INSERT INTO pdf_chunks (job_id,start,"end",status,attempts,rc,seconds) VALUES (?,?,?,?,?,?,?) '
                      'ON CONFLICT(job_id,start) DO UPDATE SET status=excluded.status, rc=coalesce(excluded.rc, rc), '
                      'seconds=coalesce(excluded.seconds, seconds), attempts=attempts+?',
                      (jid, start, end, status, 1 if attempt else 0, rc, seconds, 1 if attempt else 0))

    def chunks(self, jid: str) -> list[dict]:
        with self._c() as c:
            return [dict(r) for r in c.execute("SELECT * FROM pdf_chunks WHERE job_id=? ORDER BY start", (jid,))]

    def flag(self, jid: str, page: int, kind: str, detail: str, action: str | None = None) -> None:
        with self._c() as c:
            c.execute("INSERT INTO pdf_pages_flagged (job_id,page,kind,detail,action) VALUES (?,?,?,?,?) "
                      "ON CONFLICT(job_id,page,kind) DO UPDATE SET detail=excluded.detail, action=coalesce(excluded.action, action)",
                      (jid, page, kind, detail, action))

    def flags(self, jid: str) -> list[dict]:
        with self._c() as c:
            return [dict(r) for r in c.execute("SELECT * FROM pdf_pages_flagged WHERE job_id=? ORDER BY page", (jid,))]

    def event(self, jid: str | None, msg: str) -> None:
        with self._c() as c:
            c.execute("INSERT INTO pdf_events (job_id,at,msg) VALUES (?,?,?)", (jid, time.time(), msg[:500]))

    def events(self, jid: str | None = None, limit: int = 200) -> list[dict]:
        with self._c() as c:
            q = "SELECT * FROM pdf_events " + ("WHERE job_id=? " if jid else "") + "ORDER BY id DESC LIMIT ?"
            return [dict(r) for r in c.execute(q, ((jid, limit) if jid else (limit,)))][::-1]

    # --- pods + kv -------------------------------------------------------------------------------------------
    def put_pod(self, pod, status: str) -> None:
        with self._c() as c:
            c.execute("INSERT INTO runpod_pods (pod_id,gpu,cost_per_hr,seqs,pps,api,status,created,ready_at) VALUES (?,?,?,?,?,?,?,?,?) "
                      "ON CONFLICT(pod_id) DO UPDATE SET api=excluded.api, status=excluded.status, ready_at=excluded.ready_at",
                      (pod.id, pod.gpu, pod.cost_per_hr, pod.seqs, pod.pps, pod.api, status, pod.created, pod.ready_at))

    def pod_gone(self, pod_id: str, verified: bool) -> None:
        with self._c() as c:
            c.execute("UPDATE runpod_pods SET status='terminated', terminated_at=?, verified_gone=? WHERE pod_id=?",
                      (time.time(), 1 if verified else 0, pod_id))

    def pods(self, active_only: bool = False) -> list[dict]:
        with self._c() as c:
            q = "SELECT * FROM runpod_pods" + (" WHERE status != 'terminated' OR verified_gone = 0" if active_only else "")
            return [dict(r) for r in c.execute(q + " ORDER BY created DESC")]

    def kv_get(self, k: str, default=None):
        with self._c() as c:
            r = c.execute("SELECT v FROM pdf_kv WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    def kv_set(self, k: str, v) -> None:
        with self._c() as c:
            c.execute("INSERT INTO pdf_kv (k,v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))


def _job(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["options"] = json.loads(d.get("options") or "{}")
    d["result"] = json.loads(d["result"]) if d.get("result") else None
    return d
