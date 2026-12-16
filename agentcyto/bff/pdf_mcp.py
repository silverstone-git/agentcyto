"""PDF scouting/parsing tools exposed over MCP (/api/tools/mcp): inspect a PDF, extract its text layer with
bounding boxes, and crop a figure to R2.

Sources are either a public `url` or an `r2_key` in the private PDF bucket (see r2.py). Nothing is written to
the box's disk: PDFs are parsed in memory and crops are uploaded straight to R2.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any
from urllib.parse import urlparse

import httpx
import pymupdf

import r2
from websearch import _public_host

MAX_PDF_BYTES = 60 * 1024 * 1024
MAX_PAGES = 60
MAX_TEXT_CHARS = 200_000

TOOL_DEFS: list[dict[str, Any]] = [
    {
        "name": "pdf_inspect",
        "description": "Inspect a PDF (url or r2_key): page count, whether it has a text layer or is scanned, "
                       "per-page character counts, table of contents and metadata.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Public http(s) URL of the PDF."},
                "r2_key": {"type": "string", "description": "Key in the private PDF bucket (prefix optional)."},
            },
        },
    },
    {
        "name": "pdf_extract_text",
        "description": "Deterministic text-layer extraction (pymupdf) with bounding boxes for every block. "
                       "Use pages='1-5' to limit. Scanned pages come back empty: crop them instead.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Public http(s) URL of the PDF."},
                "r2_key": {"type": "string", "description": "Key in the private PDF bucket (prefix optional)."},
                "pages": {"type": "string", "description": "Page spec: '3', '1-5', '2,4,7-9' (default: all, max 60)."},
                "max_chars": {"type": "integer", "description": "Stop after this many characters (default 200000)."},
            },
        },
    },
    {
        "name": "pdf_crop_figure",
        "description": "Render one page region of a PDF at high dpi, crop it, upload the PNG to R2 and return its "
                       "key plus a short-lived download URL. bbox is [x0, y0, x1, y1] in PDF points by default "
                       "(use units='normalized' for 0-1 page fractions).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Public http(s) URL of the PDF."},
                "r2_key": {"type": "string", "description": "Key in the private PDF bucket (prefix optional)."},
                "page": {"type": "integer", "description": "1-based page number."},
                "bbox": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4,
                         "description": "[x0, y0, x1, y1] of the region."},
                "units": {"type": "string", "enum": ["points", "normalized"], "default": "points"},
                "dpi": {"type": "integer", "description": "Render resolution (default 300).", "default": 300},
            },
            "required": ["page", "bbox"],
        },
    },
]

TOOL_NAMES = {t["name"] for t in TOOL_DEFS}


def _bucket_key(r2_key: str) -> str:
    key = r2_key.strip().lstrip("/")
    return key if key.startswith(r2.PREFIX) else r2.PREFIX + key


def _fetch(url: str | None, r2_key: str | None) -> bytes:
    if r2_key:
        key = _bucket_key(r2_key)
        target, headers = r2.signed_headers("GET", key)
        r = httpx.get(target, headers=headers, timeout=120)
        r.raise_for_status()
        data = r.content
    elif url:
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname or not _public_host(u.hostname):
            raise ValueError("url must be a public http(s) address")
        with httpx.stream("GET", url, timeout=120, follow_redirects=True) as r:
            r.raise_for_status()
            if not _public_host(urlparse(str(r.url)).hostname or ""):
                raise ValueError("redirected to a non-public address")
            chunks, total = [], 0
            for chunk in r.iter_bytes():
                total += len(chunk)
                if total > MAX_PDF_BYTES:
                    raise ValueError(f"PDF larger than {MAX_PDF_BYTES // (1024 * 1024)} MB")
                chunks.append(chunk)
        data = b"".join(chunks)
    else:
        raise ValueError("pass url or r2_key")
    if len(data) > MAX_PDF_BYTES:
        raise ValueError(f"PDF larger than {MAX_PDF_BYTES // (1024 * 1024)} MB")
    if not data.lstrip()[:5].startswith(b"%PDF-"):
        raise ValueError("that is not a PDF")
    return data


def _parse_pages(spec: str | None, n: int) -> list[int]:
    if not spec:
        return list(range(1, min(n, MAX_PAGES) + 1))
    out: list[int] = []
    for part in re.split(r"[,\s]+", str(spec)):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise ValueError(f"bad page spec: {part}")
        lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
        out.extend(p for p in range(lo, hi + 1) if 1 <= p <= n)
    return sorted(set(out))[:MAX_PAGES]


def _inspect(doc: pymupdf.Document) -> dict[str, Any]:
    chars = [len(p.get_text().strip()) for p in doc]
    text_pages = sum(1 for c in chars if c > 20)
    kind = "text" if text_pages >= 0.6 * max(1, doc.page_count) else "scan" if text_pages <= 0.2 * max(1, doc.page_count) else "mixed"
    first = doc[0].rect
    return {"pages": doc.page_count, "kind": kind, "text_pages": text_pages, "chars_total": sum(chars),
            "chars_per_page": chars[:MAX_PAGES], "encrypted": bool(doc.needs_pass),
            "page_size_pt": [round(first.width, 1), round(first.height, 1)],
            "toc": [{"level": lv, "title": t, "page": pg} for lv, t, pg in (doc.get_toc() or [])[:200]],
            "metadata": {k: v for k, v in (doc.metadata or {}).items() if v}}


def _extract(doc: pymupdf.Document, pages: list[int], max_chars: int) -> dict[str, Any]:
    out, total, truncated = [], 0, False
    for n in pages:
        page = doc[n - 1]
        blocks = [{"bbox": [round(x, 1) for x in b[:4]], "text": b[4]}
                  for b in page.get_text("blocks") if len(b) > 6 and b[6] == 0 and b[4].strip()]
        text = page.get_text()
        total += len(text)
        if total > max_chars:
            truncated = True
            break
        out.append({"page": n, "text": text, "blocks": blocks})
    return {"pages": out, "truncated": truncated}


def _crop(doc: pymupdf.Document, page_no: int, bbox: list[float], units: str, dpi: int) -> dict[str, Any]:
    if not 1 <= page_no <= doc.page_count:
        raise ValueError(f"page must be 1-{doc.page_count}")
    page = doc[page_no - 1]
    rect = page.rect
    x0, y0, x1, y1 = (float(x) for x in bbox)
    if units == "normalized":
        x0, x1 = x0 * rect.width, x1 * rect.width
        y0, y1 = y0 * rect.height, y1 * rect.height
    clip = pymupdf.Rect(x0, y0, x1, y1) & rect
    if clip.is_empty or clip.width < 4 or clip.height < 4:
        raise ValueError("bbox is empty after clipping to the page")
    pix = page.get_pixmap(clip=clip, dpi=dpi, colorspace=pymupdf.csRGB)
    png = pix.tobytes("png")
    key = f"{r2.PREFIX}figures/{hashlib.sha256(png).hexdigest()[:16]}.png"
    target, headers = r2.signed_headers("PUT", key, body=png, headers={"content-type": "image/png"})
    r = httpx.put(target, headers=headers, content=png, timeout=120)
    r.raise_for_status()
    return {"r2_key": key, "url": r2.presign("GET", key, expires=3600), "bytes": len(png),
            "width": pix.width, "height": pix.height, "dpi": dpi, "clip": [round(x, 1) for x in clip]}


def call_tool(name: str, arguments: dict[str, Any] | None) -> tuple[str, bool]:
    args = arguments or {}
    try:
        data = _fetch(args.get("url"), args.get("r2_key"))
        doc = pymupdf.open(stream=data, filetype="pdf")
        try:
            if doc.needs_pass:
                raise ValueError("PDF is password protected")
            if name == "pdf_inspect":
                out = _inspect(doc)
            elif name == "pdf_extract_text":
                out = _extract(doc, _parse_pages(args.get("pages"), doc.page_count),
                               int(args.get("max_chars") or MAX_TEXT_CHARS))
            elif name == "pdf_crop_figure":
                out = _crop(doc, int(args.get("page") or 0), args.get("bbox") or [0, 0, 0, 0],
                            str(args.get("units") or "points"), int(args.get("dpi") or 300))
            else:
                return json.dumps({"error": f"unknown tool: {name}"}), True
        finally:
            doc.close()
        return json.dumps(out, ensure_ascii=False), False
    except Exception as e:  # noqa: BLE001 - the MCP caller gets the message
        return json.dumps({"error": str(e)}), True
