"""用户自己的图：logo 叠加、镜头上传首帧、补传/删除参考图。"""
import subprocess
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from test_pipeline import make_pipeline, settings
from test_web import factory, web_settings
from videogen.compose import LogoSpec
from web.app import create_app


def make_png(path: Path, color="red", size="200x120"):
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c={color}:s={size}", "-frames:v", "1", str(path)],
                   check=True, capture_output=True)
    return path


def pixel(video: Path, x: int, y: int, t: float):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(video), "-map", "0:v:0", "-an", "-sn", "-frames:v", "1",
                          "-vf", f"format=rgb24,crop=1:1:{x}:{y}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    return tuple(raw[:3])


def build(tmp_path):
    pipe, _, _ = make_pipeline(tmp_path, settings())
    pipe.run_script(); pipe.run_images(); pipe.select(auto=True); pipe.run_videos()
    return pipe


def dims(video: Path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height",
                          "-of", "csv=p=0", str(video)], capture_output=True, text=True).stdout.strip()
    w, h = out.split(",")
    return int(w), int(h)


def is_red(px):
    return px[0] > 200 and px[1] < 60 and px[2] < 60


@pytest.mark.parametrize("pos", ["tl", "br"])
def test_logo_overlay_position(tmp_path, pos):
    pipe = build(tmp_path)
    spec = LogoSpec(make_png(tmp_path / "logo.png", "red"), pos=pos, size=20, opacity=1.0, mode="all")
    out = pipe.run_compose(None, logo=spec)
    w, h = dims(out)
    inside = (int(w * 0.03) + 10, int(w * 0.03) + 10) if pos == "tl" else (w - int(w * 0.03) - 10, h - int(w * 0.03) - 10)
    far = (w // 2, h // 2)
    assert is_red(pixel(out, *inside, 0.5)) and not is_red(pixel(out, *far, 0.5))
    assert pipe.p.state["final_meta"]["logo"] is True


def test_logo_end_mode_only_at_end(tmp_path):
    pipe = build(tmp_path)
    spec = LogoSpec(make_png(tmp_path / "logo.png", "red"), pos="center", size=40, mode="end", secs=1.0)
    out = pipe.run_compose(None, logo=spec)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                               capture_output=True, text=True).stdout)
    w, h = dims(out)
    assert not is_red(pixel(out, w // 2, h // 2, 0.2))
    assert is_red(pixel(out, w // 2, h // 2, max(0, dur - 0.4)))


def test_add_uploaded_image_selects_and_fits(tmp_path):
    pipe = build(tmp_path)
    img = make_png(tmp_path / "mine.png", "blue", "300x300")  # 与 9:16 画幅不同
    n_before = len(pipe.p.shot_state(pipe.p.script["shots"][0]["id"])["candidates"])
    pipe.add_uploaded_image(1, str(img))
    st = pipe.p.shot_state(pipe.p.script["shots"][0]["id"])
    assert len(st["candidates"]) == n_before + 1 and st["selected"] == n_before + 1
    assert st["video"] is None and st["uploaded"][st["candidates"][-1]]
    dims = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0",
                           str(pipe.p.root / st["candidates"][-1])], capture_output=True, text=True).stdout.strip()
    assert dims == "1440,2560"


def test_api_flow(tmp_path):
    png = make_png(tmp_path / "a.png", "green").read_bytes()
    app = create_app(web_settings(), data_dir=tmp_path / "d", factory=factory, workers=1, password="")
    with TestClient(app) as c:
        pid = c.post("/api/projects", data={"description": "社区咖啡店的清晨开门", "duration": "15"}).json()["id"]
        for _ in range(100):
            d = c.get(f"/api/projects/{pid}").json()
            if d["script"]:
                break
            time.sleep(0.1)
        # 补传 / 删除参考图（最多 4 张）
        for i in range(4):
            r = c.post(f"/api/projects/{pid}/refs", files={"image": (f"r{i}.png", png, "image/png")})
            assert r.status_code == 200, r.text
        assert len(r.json()["brief"]["refs"]) == 4
        assert c.post(f"/api/projects/{pid}/refs", files={"image": ("x.png", png, "image/png")}).status_code == 400
        r = c.delete(f"/api/projects/{pid}/refs/2")
        assert len(r.json()["brief"]["refs"]) == 3
        # 非图片被拒
        assert c.post(f"/api/projects/{pid}/refs", files={"image": ("x.png", b"not an image", "image/png")}).status_code == 400
        # 镜头上传
        r = c.post(f"/api/projects/{pid}/shots/1/upload", files={"image": ("mine.png", png, "image/png")})
        assert r.status_code == 200, r.text
        sh = r.json()["shots"][0]["state"]
        assert sh["uploaded"][-1] is True and sh["selected"] == len(sh["candidates"])
        assert c.post(f"/api/projects/{pid}/shots/99/upload", files={"image": ("m.png", png, "image/png")}).status_code == 400
        # logo：未上传时合成被拒；上传后可设置并返回 url；非法参数被拒
        assert c.post(f"/api/projects/{pid}/jobs", json={"kind": "compose", "logo": {"pos": "br"}}).status_code == 400
        r = c.post(f"/api/projects/{pid}/logo", files={"logo": ("l.png", png, "image/png")})
        assert r.status_code == 200 and r.json()["logo"].endswith("logo.png")
        bad = c.post(f"/api/projects/{pid}/jobs", json={"kind": "compose", "logo": {"pos": "nowhere"}})
        assert bad.status_code == 400
        bad = c.post(f"/api/projects/{pid}/jobs", json={"kind": "compose", "logo": {"size": 99}})
        assert bad.status_code == 400
        assert c.delete(f"/api/projects/{pid}/logo").json()["logo"] is None


def test_logo_with_burned_subs_and_bgm(tmp_path):
    """字幕烧录 + BGM + logo 同时开：输入下标要对上。"""
    pipe = build(tmp_path)
    bgm = tmp_path / "b.mp3"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=0.5", str(bgm)], check=True, capture_output=True)
    spec = LogoSpec(make_png(tmp_path / "logo.png", "red"), pos="tr", size=15)
    out = pipe.run_compose(str(bgm), burn_subs=True, logo=spec)
    w, h = dims(out)
    assert is_red(pixel(out, w - int(w * 0.03) - 10, int(w * 0.03) + 10, 0.5))
    streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(out)],
                             capture_output=True, text=True).stdout.split()
    assert "audio" in streams and "video" in streams
