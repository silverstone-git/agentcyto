"""Run: python tests/test_attachments.py (from agentcyto/bff)."""
import asyncio, base64, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["AGENTCYTO_UPLOADS"] = tempfile.mkdtemp()
import attachments as a
import byok

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 20
url = "data:image/png;base64," + base64.b64encode(PNG).decode()
S = "ab" * 16

meta = a.save(S, [url, url])
assert meta[0]["type"] == "image/png" and meta[0]["name"].endswith(".png") and a.path_of(S, meta[0]["name"])
for bad, why in [("data:image/png;base64,aGVsbG8=", "only PNG"), ("http://x/y.png", "data: URLs")]:
    try:
        a.save(S, [bad]); raise AssertionError("accepted " + bad)
    except a.AttachmentError as e:
        assert why in str(e), e
try:
    a.save(S, [url] * 5); raise AssertionError("5 images accepted")
except a.AttachmentError:
    pass
assert a.path_of(S, "../app.py") is None

hist = [{"role": "user", "content": "q1", "images": meta[:1]}, {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "q2", "images": meta[:1]}, {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "q3", "images": meta}]
out = a.to_parts(S, hist)
assert all("images" not in m for m in out)
assert "attached earlier" in out[0]["content"]
assert isinstance(out[2]["content"], list) and isinstance(out[4]["content"], list)
assert [p["type"] for p in out[4]["content"]] == ["text", "image_url", "image_url"]
assert a.has_images(out) and a.text_of(out[4]["content"]) == "q3"

# BYOK conversions
turns = byok._merge([{"role": "user", "content": "a"}, out[4]])
assert len(turns) == 1 and isinstance(turns[0]["content"], list)
ant = byok._anthropic_content(out[4]["content"])
assert ant[1]["type"] == "image" and ant[1]["source"]["media_type"] == "image/png"
gem = byok._gemini_parts(out[4]["content"])
assert gem[0] == {"text": "q3"} and gem[1]["inline_data"]["mime_type"] == "image/png"
assert byok._merge([{"role": "user", "content": "x"}, {"role": "user", "content": "y"}])[0]["content"] == "x\n\ny"

a.remove_session(S)
assert a.path_of(S, meta[0]["name"]) is None
print("attachments: all checks passed")
