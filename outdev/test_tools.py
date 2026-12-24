"""Checks for the outdev tools that need no network: bash, edit_files, gh_merge (GitHub faked), paper (Pariksha faked), closed env/.
In a throwaway container of the image (README, Tests). Uses its own temporary workspace."""
import asyncio
import base64
import json
import os
import sys
import tempfile
from pathlib import Path

W = Path(tempfile.mkdtemp())
os.chmod(W, 0o777)
os.environ["OUTDEV_WORKSPACE"] = str(W)
sys.path.insert(0, "/app")
REAL = Path("/root/env-test")
REAL.mkdir(exist_ok=True)
(REAL / "env.x.txt").write_text("LIVE_KEY=verysecretvalue\n")
os.environ["OUTDEV_ENV_REAL"] = str(REAL)
import server as s  # noqa: E402

(W / "env").mkdir()
(W / ".home").mkdir()
(W / "repo").mkdir()
os.chmod(W / "repo", 0o777)
(W / "repo" / "a.txt").write_bytes(b"one\r\ntwo\r\ntwo\r\n")
(W / "repo" / "p.pdf").write_bytes(b"%PDF-1.4 x")
n = [0, 0]


def check(name, ok, extra=""):
    n[not ok] += 1
    print(("PASS " if ok else "FAIL ") + name, "" if ok else str(extra)[:500])


def call(tool, **a):
    try:
        return asyncio.run(s.call_tool("t", tool, a)), None
    except Exception as e:  # noqa: BLE001
        return s._error("t", a, e), e


o, e = call("bash", command="id -u; echo a | tr a b; pwd", cwd="/repo")
check("bash runs as the runner, in cwd", e is None and o.startswith("exit=0\n1500\nb\n") and o.strip().endswith("/repo"), o)
o, e = call("bash", command="false | true")
check("bash: a failing pipe is a failure", "exit=1" in o, o)
o, e = call("bash", command="sleep 5", timeout_s=1)
check("bash: timeout is said", "timed out" in o, o)
o, e = call("bash", command=f"cat {REAL}/env.x.txt; cat /secrets/*; env")
check("bash sees no keys", "verysecret" not in o and "OUTDEV_GITHUB_TOKEN" not in o and "Permission denied" in o, o)
for t, a in (("show_file_content", {"path": "/env/env.x.txt"}), ("ls", {"path": "/env"}), ("write_file", {"path": "env/x", "content": ""}),
             ("ls", {"path": "/repo/../env"})):
    o, e = call(t, **a)
    check(f"{t} refuses {a['path']}", e is not None and "closed" in o, o)
o, e = call("env_keys", path="/env")
check("env_keys: names, never values", "LIVE_KEY" in o and "verysecret" not in o, o)
(REAL / "env.y.txt").write_text("OTHER=1\n")
o, e = call("env_keys", path="/env/env.x.txt")
check("env_keys: one file", "LIVE_KEY" in o and "OTHER" not in o, o)
o, e = call("env_keys", path="/env/../../etc")
check("env_keys: no way out", e is not None, o)

ed = lambda *x: [{"path": "a.txt", "old_str": p, "new_str": q} for p, q in x]  # noqa: E731
o, e = call("edit_files", cwd="/repo", edits=ed(("one", "1"), ("nope", "x")))
check("edit_files: all or nothing", e is not None and "edit 2" in o and (W / "repo/a.txt").read_bytes().startswith(b"one"), o)
o, e = call("edit_files", cwd="/repo", edits=ed(("two", "2")))
check("edit_files: ambiguous text refused", e is not None and "2 times" in o, o)
o, e = call("edit_files", cwd="/repo", edits=ed(("one", "1"), ("1\r\n", "uno\r\n")) + [{"path": "a.txt", "old_str": "two", "new_str": "2", "replace_all": True}])
check("edit_files: in order, line ends kept", (W / "repo/a.txt").read_bytes() == b"uno\r\n2\r\n2\r\n", o)

s._gh_repo = lambda cwd: (W / "repo", "o/r", "b")
PR = {"state": "open", "base": {"ref": "main"}, "head": {"sha": "abc", "repo": {"full_name": "o/r"}}, "draft": True, "node_id": "N", "mergeable": True}
state = {"runs": [{"name": "ci", "conclusion": None, "status": "in_progress"}], "calls": []}


async def gh(method, path, body=None, raw=False):
    state["calls"].append((method, path))
    if "check-runs" in path:
        return {"check_runs": state["runs"]}
    if path == "/graphql":
        return {"data": {}}
    return {"merged": True, "sha": "f" * 40} if method == "PUT" else PR
s._github = gh
o, e = call("gh_merge", number=5)
check("gh_merge needs confirm", e is not None and "confirm" in o, o)
for runs, why in ((state["runs"], "running"), ([], "none"), ([{"name": "ci", "conclusion": "failure", "status": "completed"}], "failed")):
    state["runs"] = runs
    o, e = call("gh_merge", number=5, confirm=True)
    check(f"gh_merge refuses checks {why}", e is not None and "not merged" in o and not any(m == "PUT" for m, _ in state["calls"]), o)
state["runs"] = [{"name": "ci", "conclusion": "success", "status": "completed"}]
PR["mergeable"] = False
o, e = call("gh_merge", number=5, confirm=True)
check("gh_merge refuses a conflict", e is not None and "conflicts" in o, o)
PR["mergeable"] = True
o, e = call("gh_merge", number=5, confirm=True)
check("gh_merge merges a green draft", e is None and json.loads(o)["merged"] and state["calls"][-2] == ("POST", "/graphql"), o)

sent = []
JOBS = [{"id": "pij_1", "status": "review"}]


async def pk(a, cwd, cap=1):
    sent.append(a)
    if a["tool"] == "pyq_import_list":
        return json.dumps(JOBS)
    if a["tool"] == "pyq_paper_page":
        return [{"type": "image", "data": base64.b64encode(b"\x89PNG").decode(), "mimeType": "image/png"}, {"type": "text", "text": "{}"}]
    return "{}"
s._pariksha_tool = pk
o, e = call("paper", action="help")
check("paper help names every action", all(x in o for x in s._PAPER_TOOL), o)
for a, why in (({"action": "fly"}, "unknown action"), ({"action": "check"}, "job_id"), ({"action": "publish", "job_id": "pij_1"}, "confirm"),
               ({"action": "upload", "job_id": "pij_1"}, "file"), ({"action": "status", "job_id": "pij_9"}, "no job")):
    o, e = call("paper", **a)
    check(f"paper {a} refused", e is not None and why in o, o)
o, e = call("paper", action="status", job_id="pij_1")
check("paper status", json.loads(o)["status"] == "review", o)
o, e = call("paper", action="upload", job_id="pij_1", file="repo/p.pdf", args={"name": "paper"})
check("paper upload sends the file", sent[-1] == {"tool": "pyq_import_upload", "args": {"name": "paper", "job_id": "pij_1"}, "file_args": {"content_base64": "repo/p.pdf"}}, sent[-1])
o, e = call("paper", action="page", job_id="pij_1", args={"page": 1}, save_as="repo/x.png")
check("paper page: picture back, and saved", o[0]["type"] == "image" and (W / "repo/x.png").read_bytes() == b"\x89PNG", o)
o, e = call("paper", action="publish", job_id="pij_1", confirm=True)
check("paper publish passes confirm on", sent[-1]["args"].get("confirm") is True, sent[-1])
print(f"{n[0]} passed, {n[1]} failed")
sys.exit(bool(n[1]))
