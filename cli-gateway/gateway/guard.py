"""Gateway guard: one LiteLLM callback that makes every model call predictable and visible, for every client.

Why (2026-12-09, measured in docs/gateway.md "Thinking and silent failures"):
- NVIDIA Nemotron models ignore `reasoning_effort` (LiteLLM drops it) and only stop thinking with
  `chat_template_kwargs: {enable_thinking: false}`. Thinking costs 0.2k-4.8k tokens per reply, so a caller's small
  `max_tokens` can be spent entirely on reasoning: HTTP 200, empty content, finish_reason "length".
- Fallbacks are silent: a client asking for `gemini-flash` (20 requests/day free tier) was really served by a
  reasoning model for hours, and nothing said so.

What this does:
1. pre-call (once per request): remembers the model the client asked for, so logs can show fallbacks.
2. pre-call per deployment (also for every fallback):
   - `reasoning_effort` none|minimal|low -> `enable_thinking: false` on NVIDIA thinking models (the only knob
     they honour). Gemini gets `reasoning_effort` natively.
   - thinking left on and `max_tokens` set -> adds REASONING_HEADROOM tokens on thinking models, so reasoning
     can't eat the whole budget (the caller's cap is about the answer, not the reasoning).
3. post-call per deployment: an empty reply (no text, no tool call) is raised as an error, so the router falls
   back to the next model instead of returning an empty 200 (non-streaming calls; streams are logged).
4. one `GW {...}` JSON line per call and per failure on stdout (docker logs): asked/served model, fallback,
   latency, tokens, reasoning tokens, finish reason, what the guard changed. scripts/gwstats.py summarises them.
Turn the guard off with GW_GUARD=0 (logging stays).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

import litellm
from litellm.integrations.custom_guardrail import CustomGuardrail

REASONING_HEADROOM = int(os.environ.get("GW_REASONING_HEADROOM", "8000"))
GUARD_ON = os.environ.get("GW_GUARD", "1") != "0"
NO_THINK_EFFORTS = {"none", "minimal", "low"}

# Backends (litellm model strings) that think before answering, and how to turn it off.
NVIDIA_THINKERS = ("nemotron-3.5-super", "nemotron-3-ultra", "nemotron-3.5-lightning")
GEMINI_THINKERS = ("gemini/gemini-flash-latest", "gemini/gemini-pro")   # flash-lite: no visible thinking
# OpenRouter models whose reasoning can't be disabled (reasoning off / effort "none" -> HTTP 400 "Reasoning is
# mandatory"); "minimal" works (~50 reasoning tokens). Measured 2026-12-15.
MANDATORY_THINKERS = ("openrouter/meta/muse-ember",)


def _backend(kwargs: dict) -> str:
    lp = kwargs.get("litellm_params") or {}
    return str(kwargs.get("model") or lp.get("model") or "")


def _thinker(model: str) -> str | None:
    if any(t in model for t in NVIDIA_THINKERS):
        return "nvidia"
    if model.startswith(GEMINI_THINKERS):
        return "gemini"
    if model.startswith(MANDATORY_THINKERS):
        return "mandatory"
    return None


def _thinking_off(kwargs: dict) -> bool:
    ctk = kwargs.get("chat_template_kwargs")
    if isinstance(ctk, dict) and ctk.get("enable_thinking") is False:
        return True
    return str(kwargs.get("reasoning_effort") or "").lower() in NO_THINK_EFFORTS


def _meta(kwargs: dict) -> dict:
    for k in ("metadata", "litellm_metadata"):
        m = kwargs.get(k)
        if isinstance(m, dict):
            return m
    lp = kwargs.get("litellm_params") or {}
    m = lp.get("metadata")
    return m if isinstance(m, dict) else {}


def _job(data: dict, meta: dict) -> str | None:
    """Which job made the call: header x-gw-job, else the User-Agent without its version
    ("outstagram-pyq-explain/1.0" -> "outstagram-pyq-explain"). Used by gwstats.py --strict (R7)."""
    for h in ((data.get("proxy_server_request") or {}).get("headers"), meta.get("headers")):
        if isinstance(h, dict):
            low = {str(k).lower(): v for k, v in h.items()}
            v = low.get("x-gw-job") or low.get("user-agent")
            if v:
                return str(v).split("/")[0].split(" ")[0][:60]
    return None


def _emit(rec: dict) -> None:
    print("GW " + json.dumps(rec, default=str, separators=(",", ":")), file=sys.stdout, flush=True)


def _redact(s: str) -> str:
    return re.sub(r"(AIza[\w-]{10,}|sk-[\w-]{10,}|nvapi-[\w-]{10,}|key=[\w-]+)", "<redacted>", s)


def _usage_bits(resp) -> dict:
    out: dict = {}
    u = getattr(resp, "usage", None) or (resp.get("usage") if isinstance(resp, dict) else None)
    if u is not None:
        g = (lambda k: getattr(u, k, None)) if not isinstance(u, dict) else u.get
        out["in"], out["out"] = g("prompt_tokens"), g("completion_tokens")
        d = g("completion_tokens_details")
        if d is not None:
            out["reason"] = getattr(d, "reasoning_tokens", None) if not isinstance(d, dict) else d.get("reasoning_tokens")
    return out


def _first_choice(resp):
    ch = getattr(resp, "choices", None)
    if ch is None and isinstance(resp, dict):
        ch = resp.get("choices")
    return ch[0] if ch else None


def _text_and_tools(choice) -> tuple[str, bool, str | None]:
    if choice is None:
        return "", False, None
    msg = getattr(choice, "message", None) or (choice.get("message") if isinstance(choice, dict) else None)
    fin = getattr(choice, "finish_reason", None) or (choice.get("finish_reason") if isinstance(choice, dict) else None)
    if msg is None:
        return "", False, fin
    g = (lambda k: getattr(msg, k, None)) if not isinstance(msg, dict) else msg.get
    content = g("content") or ""
    if isinstance(content, list):  # content parts
        content = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return str(content), bool(g("tool_calls") or g("function_call")), fin


class Guard(CustomGuardrail):
    """A CustomGuardrail (not a plain CustomLogger) only because LiteLLM swallows exceptions from other callbacks'
    post-deployment hooks; default_on=False, so no guardrail machinery runs."""

    def __init__(self):
        super().__init__(guardrail_name="gw-guard", default_on=False)

    # ---- 1. once per request, before routing -------------------------------------------------------------------
    async def async_pre_call_hook(self, user_api_key_dict, cache, data: dict, call_type):
        try:
            m = data.get("metadata")
            if not isinstance(m, dict):
                m = data["metadata"] = {}
            m.setdefault("gw_asked", data.get("model"))
            m.setdefault("gw_job", _job(data, m))
            m.setdefault("gw_t0", time.time())
        except Exception:  # noqa: BLE001 - never block a request because of bookkeeping
            pass
        return data

    # ---- 2. per deployment, fallbacks included -----------------------------------------------------------------
    async def async_pre_call_deployment_hook(self, kwargs: dict, call_type):
        if not GUARD_ON:
            return None
        try:
            model = _backend(kwargs)
            kind = _thinker(model)
            meta = _meta(kwargs)
            meta.pop("gw_guard", None)  # notes describe the deployment being called now, not earlier attempts
            if kind is None:
                return None
            notes = []
            if kind == "mandatory":
                # can't turn thinking off: ask for the least, and always leave room for it
                if _thinking_off(kwargs):
                    kwargs.pop("chat_template_kwargs", None)
                    kwargs["reasoning_effort"] = "minimal"
                    notes.append("effort_minimal")
                if kwargs.get("max_tokens"):
                    kwargs["max_tokens"] = int(kwargs["max_tokens"]) + REASONING_HEADROOM
                    notes.append(f"headroom+{REASONING_HEADROOM}")
            elif _thinking_off(kwargs):
                if kind == "nvidia":
                    ctk = dict(kwargs.get("chat_template_kwargs") or {})
                    if ctk.get("enable_thinking") is not False:
                        ctk["enable_thinking"] = False
                        kwargs["chat_template_kwargs"] = ctk
                        notes.append("thinking_off")
            elif kwargs.get("max_tokens"):
                kwargs["max_tokens"] = int(kwargs["max_tokens"]) + REASONING_HEADROOM
                notes.append(f"headroom+{REASONING_HEADROOM}")
            if notes:
                meta["gw_guard"] = notes
            return kwargs
        except Exception:  # noqa: BLE001
            return None

    # ---- 3. per deployment, after a reply ----------------------------------------------------------------------
    async def async_post_call_success_deployment_hook(self, request_data: dict, response, call_type):
        if not GUARD_ON or request_data.get("stream"):
            return response
        try:
            text, tools, fin = _text_and_tools(_first_choice(response))
        except Exception:  # noqa: BLE001
            return response
        if text.strip() or tools:
            return response
        if _first_choice(response) is None:
            return response  # not a chat completion (embeddings etc.)
        u = _usage_bits(response)
        model = _backend(request_data)
        # A LiteLLM error type the router counts as a failed deployment, so the fallback chain runs.
        raise litellm.InternalServerError(
            message=f"gw-guard: empty reply from {model} (finish_reason={fin}, completion_tokens={u.get('out')}, "
                    f"reasoning_tokens={u.get('reason')}); falling back",
            llm_provider=model.split("/")[0] if "/" in model else "", model=model)

    # ---- 4. logging --------------------------------------------------------------------------------------------
    def _rec(self, kwargs: dict, ok: bool, start_time, end_time) -> dict:
        slo = kwargs.get("standard_logging_object") or {}
        meta = _meta(kwargs)
        asked = meta.get("gw_asked") or slo.get("model_group")
        group = slo.get("model_group") or meta.get("model_group")
        try:
            secs = round((end_time - start_time).total_seconds(), 1)
        except Exception:  # noqa: BLE001
            secs = None
        rec = {"ok": ok, "asked": asked, "group": group, "served": _backend(kwargs) or slo.get("model"),
               "fallback": bool(asked and group and asked != group), "s": secs,
               "stream": bool(kwargs.get("stream")), "max_tokens": kwargs.get("max_tokens")}
        if meta.get("gw_job"):
            rec["job"] = meta["gw_job"]
        if meta.get("gw_guard"):
            rec["guard"] = meta["gw_guard"]
        return rec

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        try:
            rec = self._rec(kwargs, True, start_time, end_time)
            rec.update(_usage_bits(response_obj))
            text, tools, fin = _text_and_tools(_first_choice(response_obj))
            rec["finish"], rec["chars"] = fin, len(text)
            if tools:
                rec["tools"] = True
            if not text.strip() and not tools:
                rec["empty"] = True
            _emit(rec)
        except Exception as exc:  # noqa: BLE001
            _emit({"ok": True, "log_error": str(exc)[:200]})

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
        try:
            rec = self._rec(kwargs, False, start_time, end_time)
            exc = kwargs.get("exception") or response_obj
            rec["error"] = type(exc).__name__ if exc is not None else None
            msg = _redact(str(exc or ""))
            quota = re.search(r"quotaId\W+(\w+)", msg)
            if quota:
                rec["quota"] = quota.group(1)
            rec["msg"] = re.sub(r"\s+", " ", msg)[:240]
            _emit(rec)
        except Exception as exc:  # noqa: BLE001
            _emit({"ok": False, "log_error": str(exc)[:200]})


handler = Guard()
