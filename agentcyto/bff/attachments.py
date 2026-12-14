"""Image attachments on chat messages.

The browser sends images as data URLs (`ChatRequest.images`). They are checked (type by magic bytes,
size), saved under UPLOAD_DIR/<session>/<sha>.<ext> on the state volume, and recorded in the user
message's meta as {"images": [{"name", "type"}]}. When a job runs, the newest image turns are sent
upstream as OpenAI-style `image_url` parts (data URLs); the gateway turns them into whatever each
backend needs (LiteLLM for API models, `claude -p --input-format stream-json` for the Claude CLI).
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil

UPLOAD_DIR = os.environ.get("AGENTCYTO_UPLOADS", "/state/uploads")
MAX_IMAGES = 4                 # per message
MAX_BYTES = 5 * 1024 * 1024    # per image (Anthropic's limit)
SEND_TURNS = 2                 # user turns whose images go upstream (older ones become a note)

_DATA_URL = re.compile(r"^data:(image/[\w.+-]+);base64,(.+)$", re.S)
NAME_RE = re.compile(r"^[0-9a-f]{24}\.(png|jpg|gif|webp)$")
_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
_MIME = {v: k for k, v in _EXT.items()}


class AttachmentError(ValueError):
    pass


def sniff(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def decode(url: str) -> tuple[str, bytes]:
    """data URL -> (mime, bytes); raises AttachmentError for anything that is not a small PNG/JPEG/GIF/WebP."""
    m = _DATA_URL.match(url or "")
    if not m:
        raise AttachmentError("images must be data: URLs")
    try:
        data = base64.b64decode("".join(m[2].split()), validate=True)
    except ValueError:
        raise AttachmentError("image is not valid base64")
    if len(data) > MAX_BYTES:
        raise AttachmentError(f"image is over {MAX_BYTES // (1024 * 1024)} MB; send a smaller one")
    mime = sniff(data)
    if not mime:
        raise AttachmentError("only PNG, JPEG, GIF and WebP images are supported")
    return mime, data


def session_dir(session_id: str) -> str:
    return os.path.join(UPLOAD_DIR, session_id)


def save(session_id: str, urls: list[str]) -> list[dict]:
    """Validate every image first, then write them. Returns meta entries [{"name", "type"}]."""
    if len(urls) > MAX_IMAGES:
        raise AttachmentError(f"at most {MAX_IMAGES} images per message")
    decoded = [decode(u) for u in urls]
    os.makedirs(session_dir(session_id), exist_ok=True)
    out = []
    for mime, data in decoded:
        name = f"{hashlib.sha256(data).hexdigest()[:24]}.{_EXT[mime]}"
        path = os.path.join(session_dir(session_id), name)
        if not os.path.exists(path):
            with open(path + ".tmp", "wb") as f:
                f.write(data)
            os.replace(path + ".tmp", path)
        out.append({"name": name, "type": mime})
    return out


def path_of(session_id: str, name: str) -> str | None:
    if not NAME_RE.fullmatch(name or ""):
        return None
    p = os.path.join(session_dir(session_id), name)
    return p if os.path.isfile(p) else None


def data_url(session_id: str, name: str) -> str | None:
    p = path_of(session_id, name)
    if not p:
        return None
    with open(p, "rb") as f:
        return f"data:{_MIME[name.rsplit('.', 1)[1]]};base64,{base64.b64encode(f.read()).decode()}"


def remove_session(session_id: str) -> None:
    shutil.rmtree(session_dir(session_id), ignore_errors=True)


def to_parts(session_id: str, history: list[dict], send_turns: int = SEND_TURNS) -> list[dict]:
    """Turn history rows carrying "images" into upstream messages.

    The newest `send_turns` user turns with images get `image_url` parts; older ones keep a short
    note so the model knows something was shown. The "images" key never goes upstream.
    """
    with_imgs = [i for i, m in enumerate(history) if m.get("images")]
    live = set(with_imgs[-send_turns:]) if send_turns > 0 else set()
    out = []
    for i, m in enumerate(history):
        imgs = m.get("images") or []
        msg = {k: v for k, v in m.items() if k != "images"}
        if imgs and i in live:
            urls = [u for u in (data_url(session_id, x.get("name", "")) for x in imgs) if u]
            if urls:
                msg["content"] = [{"type": "text", "text": m["content"]}] + [
                    {"type": "image_url", "image_url": {"url": u}} for u in urls]
        elif imgs:
            n = len(imgs)
            msg["content"] = f"{m['content']}\n\n[{n} image{'s' if n > 1 else ''} attached earlier, no longer shown]"
        out.append(msg)
    return out


def has_images(messages: list[dict]) -> bool:
    return any(isinstance(m.get("content"), list) and any(
        isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"]) for m in messages)


def text_of(content) -> str:
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return content or ""
