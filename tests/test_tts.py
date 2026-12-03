import base64
import json

import pytest

from videogen.config import Settings
from videogen.models import TTSError, VolcTTS


class R:
    status_code = 200

    def __init__(self, lines): self.lines = lines
    def iter_lines(self): return iter(self.lines)


class S:
    def __init__(self, lines): self.lines, self.calls = lines, []
    def post(self, url, **kw):
        self.calls.append((url, kw)); return R(self.lines)


def tts(lines, **kw):
    s = Settings(tts_appid="app", tts_token="tok", tts_api="v3", **kw)
    sess = S(lines)
    return VolcTTS(s, session=sess), sess


def test_v3_concatenates_chunks_and_headers():
    ln = [json.dumps({"code": 0, "data": base64.b64encode(b"ab").decode()}).encode(),
          b"", json.dumps({"code": 0, "data": base64.b64encode(b"cd").decode()}).encode(),
          json.dumps({"code": 20000000, "message": "OK", "data": None}).encode()]
    t, sess = tts(ln)
    assert t.synthesize("你好") == b"abcd"
    url, kw = sess.calls[0]
    assert url.endswith("/api/v3/tts/unidirectional")
    assert kw["headers"]["X-Api-Resource-Id"] == "seed-tts-2.0" and kw["headers"]["X-Api-Access-Key"] == "tok"
    assert kw["json"]["req_params"]["speaker"]


def test_v3_error_and_empty():
    t, _ = tts([json.dumps({"code": 45000000, "message": "bad grant"}).encode()])
    with pytest.raises(TTSError, match="bad grant"):
        t.synthesize("x")
    t, _ = tts([json.dumps({"code": 20000000}).encode()])
    with pytest.raises(TTSError, match="没有返回音频"):
        t.synthesize("x")


def test_compose_falls_back_when_tts_fails(tmp_path):
    from test_pipeline import make_pipeline, settings

    class BadTTS:
        def synthesize(self, text, voice=None, speed=1.0):
            raise TTSError("TTS 失败：code=3001 load grant: requested grant not found")

    pipe, _, logs = make_pipeline(tmp_path, settings())
    pipe.tts = BadTTS()
    pipe.run_script(); pipe.run_images(); pipe.select(auto=True); pipe.run_videos()
    out = pipe.run_compose(None, tts=True, voice="v1")
    assert out.exists()
    meta = pipe.p.state["final_meta"]
    assert meta["tts"] is False and "3001" in meta["tts_error"]
