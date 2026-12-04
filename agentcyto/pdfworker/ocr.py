"""OCR one PDF against a vLLM/Chandra endpoint: chunks -> audit -> repair -> merge -> KB-clean.

Ports of boylestad_work/{chandra_run,audit_chunks,audit_loops,repair_pages,merge_books}.py and
ncert/stage_for_kb.py, with the rules that cost money before:
- CHUNK is part of the output identity (<out>/pSSSS-EEEE/<stem>/<stem>.md); never change it for a started job.
- chandra's --page-range is 1-indexed; we keep 0-indexed pages everywhere else.
- a chunk gets a wall-clock cap (600 + 12 s/page) and its whole process tree is killed on timeout (the OpenAI
  client can sit 600 s on a half-open socket with no server-side trace).
- rc=0 is not success: every chunk is audited (markers, tiny/huge pages, repeated lines, sentence loops).
- --paginate-output writes `N----` at the END of page N (1-based in the chunk) and none after the last page; the
  merge renumbers to absolute 0-based pages and adds the missing final marker.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

CHUNK = 116
TINY, HUGE = 40, 12000
MARK = re.compile(r"^(\d+)-{10,}\s*$", re.M)
MARK_SPLIT = re.compile(r"^(\d+-{10,})\s*$", re.M)
TAG = re.compile(r"<[^>]+>")
IMG = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
SENT = re.compile(r"(?<=[.!?।])\s+")
ENTRY = Path(__file__).with_name("chandra_entry.py")


def chunk_ranges(pages: int, chunk: int = CHUNK) -> list[tuple[int, int]]:
    return [(s, min(s + chunk - 1, pages - 1)) for s in range(0, pages, chunk)]


def chunk_md(out: Path, stem: str, s: int, e: int) -> Path:
    return out / f"p{s:04d}-{e:04d}" / stem / f"{stem}.md"


def page_count(pdf: Path) -> int:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(pdf))
    try:
        return len(doc)
    finally:
        doc.close()


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.call(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run_chandra(pdf: Path, outdir: Path, api: str, first: int, last: int, *, batch: int, workers: int,
                retries: int = 6, max_tokens: int | None = None, antiloop: bool = False, images: bool = True,
                timeout: float | None = None, should_stop=lambda: False) -> int:
    """Run the chandra CLI for 0-based pages first..last. Returns rc (3 = watchdog kill, 4 = cancelled)."""
    cmd = [sys.executable, str(ENTRY), str(pdf), str(outdir), "--method", "vllm", "--vllm-api-base", api,
           "--page-range", f"{first + 1}-{last + 1}",            # 1-indexed, despite --help
           "--batch-size", str(batch), "--max-workers", str(workers), "--max-retries", str(retries),
           "--paginate-output"]
    if max_tokens:
        cmd += ["--max-output-tokens", str(max_tokens)]
    if not images:
        cmd += ["--no-images"]
    env = dict(os.environ, ANTILOOP="1" if antiloop else "0", PYTHONIOENCODING="utf-8")
    n = last - first + 1
    cap = timeout or (600 + 12 * n)
    kw = {"start_new_session": True} if os.name != "nt" else {}
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    t0 = time.time()
    while True:
        try:
            return proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        if should_stop():
            _kill_tree(proc)
            proc.wait()
            return 4
        if time.time() - t0 > cap:
            _kill_tree(proc)
            proc.wait()
            return 3


# --- audit ------------------------------------------------------------------------------------------------

@dataclass
class Issue:
    kind: str          # MISSING | MARKERS | TINY | HUGE | REPEAT | LOOP
    chunk: str
    page: int | None   # absolute 0-based pdf page
    detail: str


def split_pages(text: str) -> list[str]:
    return MARK.split(text)[0::2]


def loop_of(page_text: str) -> tuple[int, str]:
    flat = re.sub(r"\s+", " ", TAG.sub(" ", page_text))
    sents = [x.strip() for x in SENT.split(flat) if len(x.strip()) >= 25]
    if len(sents) < 8:
        return 0, ""
    s, c = Counter(sents).most_common(1)[0]
    return c, s


def audit_chunk(md: Path, s: int, e: int) -> list[Issue]:
    tag = f"p{s:04d}-{e:04d}"
    if not md.exists():
        return [Issue("MISSING", tag, None, "no output")]
    text = md.read_text(encoding="utf-8", errors="replace")
    n = e - s + 1
    out = []
    absent = sorted(set(range(1, n)) - {int(m) for m in MARK.findall(text)})
    if absent:
        out.append(Issue("MARKERS", tag, None, f"{len(absent)} page markers missing, e.g. {absent[:6]}"))
    for i, p in enumerate(split_pages(text)):
        st, pg = p.strip(), s + i
        if len(st) < TINY:
            out.append(Issue("TINY", tag, pg, f"{len(st)} chars: {st[:40]!r}"))
        elif len(st) > HUGE:
            out.append(Issue("HUGE", tag, pg, f"{len(st):,} chars"))
        lines = [ln.strip() for ln in st.splitlines() if len(ln.strip()) > 8]
        if len(lines) >= 20:
            line, c = Counter(lines).most_common(1)[0]
            if c >= 15 and c / len(lines) > 0.4:
                out.append(Issue("REPEAT", tag, pg, f"{c}x {line[:50]!r}"))
        c, sent = loop_of(p)
        if c >= 6:
            out.append(Issue("LOOP", tag, pg, f"{c}x {sent[:60]!r}"))
    return out


def page_ok(text: str) -> tuple[bool, str]:
    st = text.strip()
    if len(st) < TINY:
        return False, f"too short ({len(st)} chars)"
    if len(st) > 15000:
        return False, f"too long ({len(st):,} chars)"
    c, sent = loop_of(st)
    if c >= 6:
        return False, f"loop: {c}x {sent[:50]!r}"
    return True, f"{len(st):,} chars"


# --- repair -------------------------------------------------------------------------------------------------

def repair_page(pdf: Path, out: Path, work: Path, api: str, page: int, *, chunk: int = CHUNK,
                pages: int, max_tokens: int = 8000) -> tuple[str, str]:
    """Re-OCR one page alone (then with anti-loop sampling if needed), validate, splice in (keeps .bak).
    Returns (status, detail) with status OK | REJECT | FAIL."""
    stem = pdf.stem
    cs = page // chunk * chunk
    ce = min(cs + chunk - 1, pages - 1)
    md = chunk_md(out, stem, cs, ce)
    new_text, new_dir = None, None
    why = "no attempt"
    for antiloop in (False, True):
        wd = work / f"p{page:04d}{'_antiloop' if antiloop else ''}"
        new_md = wd / stem / f"{stem}.md"
        if not new_md.exists():
            rc = run_chandra(pdf, wd, api, page, page, batch=1, workers=1, max_tokens=max_tokens, antiloop=antiloop,
                             timeout=600 + 120)
            if rc != 0 or not new_md.exists():
                why = f"chandra rc={rc}"
                continue
        txt = new_md.read_text(encoding="utf-8", errors="replace")
        ok, why = page_ok(txt)
        if ok:
            new_text, new_dir = txt, new_md.parent
            break
    if new_text is None:
        return ("REJECT" if why != "no attempt" else "FAIL"), why
    parts = MARK_SPLIT.split(md.read_text(encoding="utf-8", errors="replace"))   # [page, marker, page, ...]
    idx = 2 * (page - cs)
    if idx >= len(parts):
        return "FAIL", "page index outside chunk text"
    parts[idx] = "\n\n" + new_text.strip() + "\n\n"
    bak = md.with_suffix(".md.bak")
    if not bak.exists():
        shutil.copy2(md, bak)
    md.write_text("".join(parts), encoding="utf-8")
    for _, ref in IMG.findall(new_text):
        src = new_dir / ref
        if src.exists():
            shutil.copy2(src, md.parent / ref)
    return "OK", why


# --- merge + clean --------------------------------------------------------------------------------------------

def merge(out: Path, stem: str, pages: int, chunk: int = CHUNK) -> dict:
    """Stitch chunks into <out>/merged/<stem>/<stem>.md with one absolute 0-based marker per page."""
    parts, warnings = [], []
    dest = out / "merged" / stem
    dest.mkdir(parents=True, exist_ok=True)
    covered = 0
    for s, e in chunk_ranges(pages, chunk):
        md = chunk_md(out, stem, s, e)
        if not md.exists():
            warnings.append(f"missing chunk p{s:04d}-{e:04d}")
            continue
        n = e - s + 1
        text = md.read_text(encoding="utf-8", errors="replace")
        nums = [int(x) for x in MARK.findall(text)]
        if any(not 1 <= x <= n for x in nums) or any(b <= a for a, b in zip(nums, nums[1:])):
            warnings.append(f"p{s:04d}-{e:04d}: odd separator numbers")
        text = MARK.sub(lambda m: f"{s + int(m.group(1)) - 1}----------------", text)
        if not nums or s + nums[-1] - 1 != e:
            text = text.rstrip("\n") + f"\n\n{e}----------------"
        parts.append(text.rstrip("\n"))
        covered += n
        for f in md.parent.iterdir():
            if f.is_file() and f.suffix.lower() in (".webp", ".png", ".jpg", ".jpeg") and not (dest / f.name).exists():
                shutil.copy2(f, dest / f.name)
    merged = "\n\n".join(parts) + "\n"
    (dest / f"{stem}.md").write_text(merged, encoding="utf-8")
    markers = len(MARK.findall(merged))
    return {"path": str(dest / f"{stem}.md"), "pages": covered, "expected": pages, "markers": markers,
            "chars": len(merged), "warnings": warnings}


def clean_for_kb(text: str) -> str:
    """Generic cleaner (ncert/stage_for_kb.py): drop page markers, figures -> "[Figure: alt]" text."""
    out = []
    for line in text.splitlines():
        if MARK.match(line):
            continue
        rest = IMG.sub("", line)
        if rest != line and not rest.strip():
            alts = [a.strip() for a, _ in IMG.findall(line) if a.strip()]
            rest = " ".join(f"[Figure: {a}]" for a in alts)
        out.append(rest)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip() + "\n"


_HEAD = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_SECNUM = re.compile(r"^\**\s*(\d{1,2})\.(\d{1,2})\s*\**\s+(.+?)\**$")
_CHAP = re.compile(r"^\**\s*(?:chapter|unit|lesson)?\s*(\d{1,2})\s*[:.\-]?\s*\**\s+(\S.*?)\**$", re.I)
_NOT_TITLE = re.compile(r"^(\d+(\.\d+)*\b|box\b|test your|let'?s|learning objectives|objectives|exercises?\b|questions?\b|"
                        r"summary|key (terms|points)|answers?\b|activity|illustration|example|problems?\b|solutions?\b|"
                        r"terms (introduced|used)|do it yourself|contents)", re.I)
_SMALL = {"a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to", "vs", "with"}


def _title_case(t: str) -> str:
    """ALL-CAPS headings -> Title Case; anything already mixed-case is left alone."""
    letters = [c for c in t if c.isalpha()]
    if not letters or not all(c.isupper() for c in letters):
        return t
    words = t.lower().split()
    return " ".join(w if (i and w in _SMALL) else w[:1].upper() + w[1:] for i, w in enumerate(words))


def clean_textbook(text: str) -> str:
    """Textbook cleaner (generic port of boylestad_work/chandra_to_kb.py, no per-book chapter list):
    `# N Title` chapters, `## N.M Title` sections (a repeated N.M later in the chapter is an end-of-chapter
    problem block -> `### Problems: N.M ...`), every other heading `###`, `Solution:` headings -> bold text,
    figures -> "[Figure: alt]", page markers dropped, ALL-CAPS headings title-cased."""
    out: list[str] = []
    chapter, seen = 0, set()
    h3: list[int] = []          # indexes of ### headings since the last section/chapter heading
    for line in text.splitlines():
        if MARK.match(line):
            continue
        rest = IMG.sub("", line)
        if rest != line and not rest.strip():
            alts = [a.strip() for a, _ in IMG.findall(line) if a.strip()]
            out.append(" ".join(f"[Figure: {a}]" for a in alts))
            continue
        line = rest
        m = _HEAD.match(line)
        body = (m.group(2) if m else line).strip().strip("*").strip()
        if not m:
            sm = _SECNUM.match(line.strip())
            # a bold/short "N.M Title" line in the current chapter is a section heading chandra missed
            if sm and len(line) < 90 and not line.rstrip().endswith(".") \
                    and (chapter == 0 or int(sm.group(1)) == chapter) and (sm.group(1), sm.group(2)) not in seen \
                    and line.lstrip().startswith("**"):
                seen.add((sm.group(1), sm.group(2)))
                out.append(f"## {sm.group(1)}.{sm.group(2)} {_title_case(sm.group(3).strip('* '))}")
            else:
                out.append(line)
            continue
        if not body:
            continue
        if re.fullmatch(r"solutions?\s*:?", body, re.I):
            out.append("**Solution:**")
            continue
        sm = _SECNUM.match(body)
        if sm and int(sm.group(1)) > chapter and sm.group(2) in ("1", "01"):
            # first section of an unnumbered chapter ("# Introduction to Accounting" ... "## 1.1 ..."): the first
            # plain heading since the previous section is the chapter title
            chapter, seen = int(sm.group(1)), set()
            cands = [i for i in h3 if not _NOT_TITLE.match(out[i][4:])]
            if cands:   # the last real heading before "N.1" (boilerplate like "Learning Objectives" skipped)
                out[cands[-1]] = f"# {chapter} {out[cands[-1]][4:]}"
        if sm and (chapter == 0 or int(sm.group(1)) == chapter):
            h3.clear()
            key = (sm.group(1), sm.group(2))
            title = _title_case(sm.group(3).strip("* "))
            if key in seen:
                out.append(f"### Problems: {key[0]}.{key[1]} {title}")
            else:
                seen.add(key)
                out.append(f"## {key[0]}.{key[1]} {title}")
            continue
        cm = None if sm else _CHAP.match(body)
        if cm and int(cm.group(1)) == chapter + 1:
            chapter, seen = int(cm.group(1)), set()
            h3.clear()
            out.append(f"# {chapter} {_title_case(cm.group(2).strip('* '))}")
            continue
        h3.append(len(out))
        out.append(f"### {_title_case(body)}")
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip() + "\n"


CLEANERS = {"generic": clean_for_kb, "textbook": clean_textbook}


def stats(raw: str) -> dict:
    """Preview counts on the raw merged Markdown (page markers still present)."""
    display = raw.count("$$") // 2 + raw.count(r"\[")
    inline = len(re.findall(r"(?<![$\\])\$[^$\n]{1,200}\$(?!\$)", raw.replace("$$", ""))) + raw.count(r"\(")
    return {"pages": len(MARK.findall(raw)), "equations": display + inline, "display_equations": display,
            "figures": len(IMG.findall(raw)) + raw.count("[Figure:"), "chars": len(raw)}


def outline(text: str, limit: int = 400) -> list[dict]:
    """Heading outline of cleaned Markdown (for the admin preview)."""
    res = []
    for m in re.finditer(r"^(#{1,3})\s+(.+?)\s*$", text, re.M):
        res.append({"level": len(m.group(1)), "title": m.group(2)[:120]})
        if len(res) >= limit:
            break
    return res


@dataclass
class ChunkResult:
    start: int
    end: int
    rc: int
    seconds: float
    ok: bool
    issues: list[Issue] = field(default_factory=list)
