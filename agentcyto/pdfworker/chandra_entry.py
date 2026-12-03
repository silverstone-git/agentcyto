"""`chandra` CLI entry point, optionally with anti-loop sampling (env ANTILOOP=1).

Some pages make Chandra loop deterministically at temperature 0; re-running identically loops identically. With
ANTILOOP=1 every request carries vLLM's repetition_penalty (ANTILOOP_PENALTY, 1.1) and a little temperature
(ANTILOOP_TEMP, 0.3). Same arguments as `chandra`.
"""
import os

if os.environ.get("ANTILOOP") == "1":
    from openai.resources.chat import completions as _c

    _PEN = float(os.environ.get("ANTILOOP_PENALTY", "1.1"))
    _TEMP = float(os.environ.get("ANTILOOP_TEMP", "0.3"))
    _orig = _c.Completions.create

    def _create(self, *args, **kw):
        kw["temperature"] = max(kw.get("temperature") or 0.0, _TEMP)
        kw["top_p"] = max(kw.get("top_p") or 0.0, 0.9)
        extra = dict(kw.get("extra_body") or {})
        extra.setdefault("repetition_penalty", _PEN)
        kw["extra_body"] = extra
        return _orig(self, *args, **kw)

    _c.Completions.create = _create

from chandra.scripts.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
