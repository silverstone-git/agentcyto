"""A fake vLLM server for Chandra that replays already-parsed pages, so the whole pipeline runs for $0.

It recognises each page by hashing the exact PNG chandra sends (chandra's own renderer + scale_to_fit +
PNG encode, so the hashes match), and answers with that page's raw layout output rebuilt from a previous run's
`<stem>_chunks.json` (bbox back to the 0-1000 scale, `src` dropped from figures, as the model emits them).

  python -m pdfworker.fakes.fake_vllm --pdf test.pdf --chunks-json parsed/..._chunks.json [--offset 0]
      [--port 8011] [--seqs 8] [--secs-per-page 0.4] [--loop-pages 3,7] [--empty-pages 5] [--hang-pages 9]

Fault injection (all per page, 0-based in --pdf):
  --loop-pages   reply with one sentence x80 unless the request carries repetition_penalty (anti-loop works)
  --empty-pages  reply with an empty string every time (audit flags TINY; repair is rejected -> accepted/blank)
  --hang-pages   hold the first request for that page open forever (the client-hang watchdog must fire)
POST /_control {"down": true|false, "secs_per_page": x, "seqs": n} changes behaviour at runtime;
GET /_state returns counters. /metrics speaks vLLM's Prometheus names.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {"prompt_tokens": 0, "gen_tokens": 0, "success": 0, "running": 0, "waiting": 0, "down": False,
         "requests": 0, "unknown": 0, "hung": set(), "by_page": {}}
LOCK = threading.Lock()
SEM: threading.Semaphore
CFG: argparse.Namespace
PAGES: dict[str, int] = {}         # sha1(b64 png) -> page
RAW: dict[int, str] = {}           # page -> raw layout html


def build(pdf: str, chunks_json: list[str], offset: int) -> None:
    from chandra.input import load_pdf_images
    from chandra.model.util import scale_to_fit
    from chandra.model.vllm import image_to_base64

    pages = []
    for f in chunks_json:
        pages += json.load(open(f, encoding="utf-8"))
    images = load_pdf_images(pdf)
    for i, img in enumerate(images):
        b64 = image_to_base64(scale_to_fit(img))
        PAGES[hashlib.sha1(b64.encode()).hexdigest()] = i
        src = i + offset
        if src >= len(pages):
            RAW[i] = '<div data-bbox="50 50 950 120" data-label="Text"><p>(no replay data for this page)</p></div>'
            continue
        w, h = img.size
        blocks = []
        for b in pages[src].get("chunks") or []:
            x0, y0, x1, y1 = (b.get("bbox") or [0, 0, w, h])[:4]
            bb = f"{round(x0 / w * 1000)} {round(y0 / h * 1000)} {round(x1 / w * 1000)} {round(y1 / h * 1000)}"
            content = re.sub(r'\ssrc="[^"]*"', "", b.get("content") or "")
            blocks.append(f'<div data-bbox="{bb}" data-label="{html.escape(b.get("label") or "Text")}">{content}</div>')
        RAW[i] = "".join(blocks) or '<div data-bbox="0 0 1000 1000" data-label="Blank-Page"></div>'
    print(f"fake vllm: {len(PAGES)} pages hashed from {pdf}", flush=True)


def ints(s: str) -> set[int]:
    return {int(x) for x in s.split(",") if x.strip()} if s else set()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code: int, obj, ctype="application/json"):
        body = obj if isinstance(obj, bytes) else (json.dumps(obj).encode() if ctype == "application/json" else obj.encode())
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _down(self) -> bool:
        if STATE["down"]:
            self.close_connection = True
            try:
                self.connection.shutdown(2)
            except OSError:
                pass
            return True
        return False

    def do_GET(self):
        if self.path.startswith("/_state"):
            with LOCK:
                s = {k: (sorted(v) if isinstance(v, set) else v) for k, v in STATE.items()}
            return self._send(200, s)
        if self._down():
            return
        if self.path.rstrip("/").endswith("/v1/models"):
            return self._send(200, {"object": "list", "data": [{"id": "chandra", "object": "model"}]})
        if self.path.startswith("/metrics"):
            with LOCK:
                t = (f"vllm:prompt_tokens_total{{model_name=\"chandra\"}} {STATE['prompt_tokens']}\n"
                     f"vllm:generation_tokens_total{{model_name=\"chandra\"}} {STATE['gen_tokens']}\n"
                     f"vllm:request_success_total{{finished_reason=\"stop\",model_name=\"chandra\"}} {STATE['success']}\n"
                     f"vllm:num_requests_running{{model_name=\"chandra\"}} {STATE['running']}\n"
                     f"vllm:num_requests_waiting{{model_name=\"chandra\"}} {STATE['waiting']}\n")
            return self._send(200, t, "text/plain")
        self._send(404, {"error": "not found"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path.startswith("/_control"):
            with LOCK:
                for k in ("down",):
                    if k in body:
                        STATE[k] = bool(body[k])
            for k in ("secs_per_page",):
                if k in body:
                    setattr(CFG, k, float(body[k]))
            return self._send(200, {"ok": True})
        if self._down():
            return
        if not self.path.rstrip("/").endswith("/chat/completions"):
            return self._send(404, {"error": "not found"})
        b64 = ""
        for part in body["messages"][0]["content"]:
            if part.get("type") == "image_url":
                b64 = part["image_url"]["url"].split(",", 1)[1]
        page = PAGES.get(hashlib.sha1(b64.encode()).hexdigest())
        with LOCK:
            STATE["requests"] += 1
            STATE["waiting"] += 1
            if page is None:
                STATE["unknown"] += 1
            else:
                STATE["by_page"][str(page)] = STATE["by_page"].get(str(page), 0) + 1
        if page in ints(CFG.hang_pages) and page not in STATE["hung"]:
            with LOCK:
                STATE["hung"].add(page)
                STATE["waiting"] -= 1
            while True:           # a half-open socket: the client waits, the server never sees work
                time.sleep(3600)
        with SEM:
            with LOCK:
                STATE["waiting"] -= 1
                STATE["running"] += 1
                STATE["prompt_tokens"] += 8000
            time.sleep(CFG.secs_per_page)
            if page is None:
                raw = '<div data-bbox="50 50 950 120" data-label="Text"><p>(unknown page)</p></div>'
            elif page in ints(CFG.empty_pages):
                raw = ""
            elif page in ints(CFG.loop_pages) and "repetition_penalty" not in body:
                s = "The same sentence keeps coming back because the decoder is stuck in a loop here. "
                raw = f'<div data-bbox="50 50 950 950" data-label="Text"><p>{s * 80}</p></div>'
            else:
                raw = RAW.get(page, "")
            toks = max(1, len(raw) // 4)
            with LOCK:
                STATE["running"] -= 1
                STATE["success"] += 1
                STATE["gen_tokens"] += toks
        self._send(200, {"id": "fake", "object": "chat.completion", "model": "chandra",
                         "choices": [{"index": 0, "message": {"role": "assistant", "content": raw},
                                      "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 8000, "completion_tokens": toks, "total_tokens": 8000 + toks}})


def main():
    global SEM, CFG
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--chunks-json", nargs="+", required=True)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8011)
    ap.add_argument("--seqs", type=int, default=8)
    ap.add_argument("--secs-per-page", type=float, default=0.3)
    ap.add_argument("--loop-pages", default="")
    ap.add_argument("--empty-pages", default="")
    ap.add_argument("--hang-pages", default="")
    CFG = ap.parse_args()
    SEM = threading.Semaphore(CFG.seqs)
    build(CFG.pdf, CFG.chunks_json, CFG.offset)
    srv = ThreadingHTTPServer((CFG.host, CFG.port), H)
    srv.daemon_threads = True
    print(f"fake vllm listening on http://{CFG.host}:{CFG.port}/v1", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
