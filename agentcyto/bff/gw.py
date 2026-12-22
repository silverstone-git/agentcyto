"""One way to call the LiteLLM gateway (non-streaming), so every caller gets the same truths:

- `served` = the backend that really answered (header x-litellm-model-name). The body's "model" is only the alias
  the client asked for, so pricing/usage keyed on it were wrong after a fallback.
- `group` / `fallbacks` = which alias served and whether the router fell back (x-litellm-model-group,
  x-litellm-attempted-fallbacks).
- an empty reply (no text, no tool call) raises GatewayError with finish_reason and reasoning tokens, instead of
  handing "" to a JSON parser. (The gateway's guard.py already falls back on empty replies; this is the last net.)
- `reasoning_effort`: "none" / "minimal" / "low" turns thinking off on every backend (guard.py maps it to
  Nemotron's enable_thinking=false; Gemini takes it natively). Use it for JSON, titles, summaries, translation.

Logs one line per call on the "agentcyto.gw" logger. Docs: docs/gateway.md ("Calling the gateway").
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field

import httpx

log = logging.getLogger("agentcyto.gw")


# R7 quality floor (2026-12-18): content jobs ask for STRICT_ALIAS (gateway config `heavy-strict`: Sonnet 5.6 via two
# logins, agy Gemini 4 Hydrogen high, OpenCode Gemini 4 Argon, then an error). A reply served by anything else is
# refused (GatewayError, status None). Text only here: agy/OpenCode drop images, so vision callers need Claude.
# Keep in sync with outstagram-server forge/llmio.py and lib/ai.py.
STRICT_ALIAS = "heavy-strict"
STRICT_BACKENDS = frozenset({"cli/claude-alt@claude-sonnet-5-6", "cli/claude@claude-sonnet-5-6",
                             "cli/claude-alt@claude-opus-5-6",  # strict-claude-opus-5.6, on request only "cli/agy@gemini-4-hydrogen-high",
                             "cli/opencode@opencode-go/gemini-4-argon"})


class GatewayError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, served: str | None = None,
                 finish: str | None = None):
        super().__init__(message)
        self.status, self.served, self.finish = status, served, finish

    @property
    def rate_limited(self) -> bool:
        return self.status == 429


@dataclass
class Reply:
    text: str
    asked: str
    served: str
    group: str
    fallbacks: int
    finish: str | None
    usage: dict = field(default_factory=dict)
    seconds: float = 0.0
    tool_calls: list | None = None
    raw: dict = field(default_factory=dict, repr=False)

    @property
    def prompt_tokens(self) -> int:
        return int(self.usage.get("prompt_tokens") or 0)

    @property
    def completion_tokens(self) -> int:
        return int(self.usage.get("completion_tokens") or 0)

    @property
    def reasoning_tokens(self) -> int:
        return int((self.usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)

    def json(self) -> dict | list | None:
        """The reply parsed as JSON (tolerates ```json fences and text around one object)."""
        t = self.text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        try:
            return json.loads(t)
        except ValueError:
            i, j = t.find("{"), t.rfind("}")
            if 0 <= i < j:
                try:
                    return json.loads(t[i:j + 1])
                except ValueError:
                    return None
        return None

    def describe(self) -> str:
        fb = f", fallback from {self.asked}" if self.fallbacks else ""
        return (f"{self.served}{fb}: {self.seconds:.1f} s, {self.prompt_tokens:,} in / {self.completion_tokens:,} out"
                f"{f' ({self.reasoning_tokens:,} reasoning)' if self.reasoning_tokens else ''}, finish={self.finish}")


def headers_info(headers, asked: str) -> tuple[str, str, int]:
    """(served backend, alias that served, fallbacks) from a gateway response's headers."""
    served = headers.get("x-litellm-model-name") or asked
    group = headers.get("x-litellm-model-group") or asked
    try:
        fallbacks = int(headers.get("x-litellm-attempted-fallbacks") or 0)
    except ValueError:
        fallbacks = 0
    return served, group, fallbacks


def _body(model, messages, max_tokens, temperature, json_mode, reasoning_effort, extra) -> dict:
    body: dict = {"model": model, "messages": messages, "stream": False}
    if max_tokens:
        body["max_tokens"] = max_tokens
    if temperature is not None:
        body["temperature"] = temperature
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if reasoning_effort:
        body["reasoning_effort"] = reasoning_effort
    body.update(extra or {})
    return body


def _parse(r: httpx.Response, asked: str, t0: float) -> Reply:
    served, group, fallbacks = headers_info(r.headers, asked)
    if r.status_code >= 400:
        detail = r.text[:300]
        try:
            detail = (r.json().get("error") or {}).get("message", detail)[:300]
        except ValueError:
            pass
        log.warning("gw %s -> HTTP %s in %.1fs: %s", asked, r.status_code, time.monotonic() - t0, detail)
        raise GatewayError(f"gateway {r.status_code} for {asked}: {detail}", status=r.status_code)
    if asked == STRICT_ALIAS and served not in STRICT_BACKENDS:
        log.warning("gw %s answered by %s: refused", asked, served)
        raise GatewayError(f"{asked} answered by {served}, outside the allowed set", served=served)
    data = r.json()
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    text = msg.get("content") or ""
    if isinstance(text, list):
        text = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in text)
    rep = Reply(text=text, asked=asked, served=served, group=group, fallbacks=fallbacks,
                finish=choice.get("finish_reason"), usage=data.get("usage") or {},
                seconds=round(time.monotonic() - t0, 1), tool_calls=msg.get("tool_calls"), raw=data)
    if not text.strip() and not rep.tool_calls:
        log.warning("gw %s -> EMPTY reply: %s", asked, rep.describe())
        raise GatewayError(f"empty reply from {rep.served} (finish_reason={rep.finish}, "
                           f"{rep.completion_tokens} completion tokens, {rep.reasoning_tokens} reasoning)",
                           served=rep.served, finish=rep.finish)
    log.info("gw %s -> %s", asked, rep.describe())
    return rep


async def chat(gateway_url: str, key: str, model: str, messages: list[dict], *, max_tokens: int | None = None,
               temperature: float | None = None, json_mode: bool = False, reasoning_effort: str | None = None,
               timeout: float = 300, headers: dict | None = None, extra: dict | None = None) -> Reply:
    """Non-streaming chat completion through the gateway. Raises GatewayError (HTTP error, empty reply) or
    httpx errors (network)."""
    t0 = time.monotonic()
    h = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", **(headers or {})}
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=15)) as client:
        r = await client.post(f"{gateway_url.rstrip('/')}/v1/chat/completions",
                              json=_body(model, messages, max_tokens, temperature, json_mode, reasoning_effort, extra),
                              headers=h)
    return _parse(r, model, t0)


def chat_sync(gateway_url: str, key: str, model: str, messages: list[dict], *, max_tokens: int | None = None,
              temperature: float | None = None, json_mode: bool = False, reasoning_effort: str | None = None,
              timeout: float = 300, headers: dict | None = None, extra: dict | None = None) -> Reply:
    """Same as chat(), for scripts. headers={"x-gw-job": name} tags the call in the gateway log (gwstats --strict)."""
    t0 = time.monotonic()
    r = httpx.post(f"{gateway_url.rstrip('/')}/v1/chat/completions",
                   json=_body(model, messages, max_tokens, temperature, json_mode, reasoning_effort, extra),
                   headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", **(headers or {})},
                   timeout=httpx.Timeout(timeout, connect=15))
    return _parse(r, model, t0)
