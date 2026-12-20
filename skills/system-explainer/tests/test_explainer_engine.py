"""End-to-end explainer engine tests with standalone local canvas episodes."""

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import numpy as np
    import pytest
    from PIL import Image
    import qa_gate as qa
    import render_explainer as renderer
except ImportError:
    if __name__ != "__main__" or os.getenv("EXPLAINER_BOOTSTRAPPED"):
        raise
    os.execvpe(
        "uv",
        [
            "uv",
            "run",
            "--with",
            "pytest",
            "--with",
            "playwright",
            "--with",
            "pillow",
            "--with",
            "numpy",
            "python3",
            *sys.argv,
        ],
        dict(os.environ, EXPLAINER_BOOTSTRAPPED="1"),
    )


HTML = """<!doctype html><style>*{margin:0}canvas{display:block}</style>
<canvas></canvas><script>
const query = new URLSearchParams(location.search);
const calm = query.get("calm") === "1";
const canvas = document.querySelector("canvas");
const ctx = canvas.getContext("2d");
const mode = MODE;
window.EXPLAINER_META = {duration: DURATION, audioEvents:[{t:0.3,type:"click",pan:-0.5}]};
let state;
if (mode !== "legacy") window.__qaState = () => state;

function rng(seed) {
  return () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 4294967296;
  };
}

// Replay from the same initial conditions even when a shard seeks directly to t.
function burst(t, w, h) {
  const random = rng(47);
  let x = 0, vx = 0;
  const particles = [];
  for (let step = -480; step <= Math.round(t*240); ++step) {
    const target = w*(0.5 + 0.3*Math.sin(step/80));
    vx += ((target-x)*72 - vx*9)/240;
    x += vx/240;
    if (step === 96) {
      for (let i=0; i<36; ++i) {
        particles.push({x, y:h/2, dx:(random()-.5)*300, dy:-random()*200});
      }
    }
    for (const p of particles) {
      p.x += p.dx/240;
      p.dy += 380/240;
      p.y += p.dy/240;
    }
  }
  ctx.fillStyle = "#f2c200";
  ctx.fillRect(Math.round(x),h/2,60,50);
  ctx.fillStyle = "#e6e4dc";
  for (const p of particles) ctx.fillRect(Math.round(p.x), Math.round(p.y), 5, 5);
}

window.renderFrame = (t,w,h) => {
  if (+query.get("w") !== w || +query.get("h") !== h ||
      query.get("headless") !== "1" ||
      query.get("aspect") !== (w > h ? "16:9" : "9:16")) throw Error("bad query");
  canvas.width = w;
  canvas.height = h;
  ctx.fillStyle = "#07080a";
  ctx.fillRect(0,0,w,h);
  const zoom = calm ? 1 : 1 + 0.4*t/EXPLAINER_META.duration;
  if (mode === "burst") {
    burst(t,w,h);
  } else {
    const freeze = mode === "static" || mode === "grain";
    ctx.fillStyle = "#6ddbf1";
    ctx.fillRect(w*(freeze ? .25 : .1+.6*t/EXPLAINER_META.duration),h*.45,w*.13,h*.3);
    if (mode === "grain") {
      const r = rng(Math.round(t*6000)+1);
      const img = ctx.getImageData(0,0,w,h);
      for (let i=0; i<img.data.length; i+=4) {
        const noise = Math.floor(32*r())-16;
        img.data[i]+=noise; img.data[i+1]+=noise; img.data[i+2]+=noise;
      }
      ctx.putImageData(img,0,0);
    }
  }
  const boxes = [];
  function label(text,x,y) {
    ctx.font = "bold 24px monospace";
    ctx.fillStyle = mode === "low" ? "#26292e" : "#e6e4dc";
    ctx.fillText(text,x+6,y+30);
    boxes.push({text,x,y,w:220,h:44,role:"callout",fontPx:24,
                checkCollision:true,contrastTier:"primary",fg:"#ffffff"});
  }
  if (["overlap","low","pass"].includes(mode)) label("ONE SHIP",120,120);
  if (mode === "overlap") label("TWO SHIPS",230,136);
  if (mode === "zoom") {
    ctx.fillStyle = zoom === 1 ? "#ffffff" : "#ff0000";
    ctx.fillRect(0,0,60,60);
  }
  state = {t,w,h,calm,inHold:false,camera:{zoom},boxes,calloutCount:boxes.length,
           wordCount:2*boxes.length};
};
</script>"""


def episode(tmp_path, mode, duration=2):
    path = tmp_path / "fixture page.html"
    path.write_text(
        HTML.replace("MODE", json.dumps(mode)).replace("DURATION", str(duration)), encoding="ascii"
    )
    return path


def frame(path, index, w, h):
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-vf",
            f"select=eq(n\\,{index})",
            "-frames:v",
            "1",
            "-an",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
    )
    return np.frombuffer(raw, np.uint8).reshape(h, w, 3)


def preview(tmp_path, html, *options):
    raw = subprocess.check_output(
        [
            sys.executable,
            str(SCRIPTS / "render_explainer.py"),
            str(html),
            "--out",
            str(tmp_path),
            "--preview",
            "--shards",
            "2",
            *options,
        ]
    )
    result = json.loads(raw)
    assert result["qa_status"] == "skipped_preview"
    assert result["fps"] == 15 and result["shards"] == 2
    assert Path(result["contact_sheet"]).is_file()
    path = Path(result["mp4"])
    assert path.is_file()
    probe = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_streams",
                "-of",
                "json",
                str(path),
            ]
        )
    )
    assert result["audio_streams"] == 0
    assert [s["codec_type"] for s in probe["streams"]] == ["video"]
    stream = probe["streams"][0]
    assert stream["codec_name"] == "h264" and stream["pix_fmt"] == "yuv420p"
    return path, stream


def test_shard_boundary_determinism_parity(tmp_path):
    html = episode(tmp_path, "burst")
    frames = []
    for start, end in [(0, 21), (20, 40)]:
        path = tmp_path / f"{start}.mp4"
        renderer.render_shard_frames(html, "16x9", 640, 360, 30, start, end, path)
        frames.append(frame(path, 20 - start, 640, 360))
    assert frames[0].max() > 200
    assert renderer.compute_ssim(*frames) >= 0.995
    assert renderer.compute_ssim(frames[0], np.roll(frames[1], 50, axis=1)) < 0.995


def test_structural_edge_diff():
    rng = np.random.default_rng(42)
    base = np.full((1080, 1920, 3), 32, dtype=np.uint8)
    base[100:144, 100:204] = 222
    assert qa.structural_edge_diff(base, base) == 0

    def grain():
        noise = rng.integers(-30, 31, (*base.shape[:2], 1), dtype=np.int16)
        return (base + noise).astype(np.uint8)

    assert qa.structural_edge_diff(grain(), grain()) < qa.STALL_THRESHOLD
    assert qa.structural_edge_diff(base, np.roll(base, 8, axis=1)) > qa.HOOK_THRESHOLD


def test_qa_gate_rejects_static_frame(tmp_path):
    result = qa.run_qa_gate(episode(tmp_path, "static", 4), tmp_path)
    assert result["passed"] is False
    assert not result["gates"]["frame0_hook"]["passed"]
    assert not result["gates"]["motion_stall"]["passed"]
    assert json.loads(Path(result["report_json"]).read_text()) == result
    with Image.open(result["contact_sheet"]) as sheet:
        assert sheet.format == "JPEG" and sheet.width >= 1920


def test_qa_gate_rejects_grain_only_motion(tmp_path):
    result = qa.run_qa_gate(episode(tmp_path, "grain"), tmp_path, emit_contact=False)
    assert not result["passed"]
    assert not result["gates"]["motion_stall"]["passed"]


def test_qa_gate_rejects_overlapping_labels(tmp_path):
    result = qa.run_qa_gate(episode(tmp_path, "overlap"), tmp_path, emit_contact=False)
    gate = result["gates"]["label_collision"]
    assert not result["passed"] and not gate["passed"]
    failure = gate["details"][0]
    assert failure["t"] == 0 and failure["iou"] > 0
    assert failure["a"]["text"] == "ONE SHIP" and failure["b"]["x"] == 230


def test_qa_gate_rejects_low_contrast_apca(tmp_path):
    result = qa.run_qa_gate(episode(tmp_path, "low"), tmp_path, emit_contact=False)
    gate = result["gates"]["apca_contrast"]
    assert not result["passed"] and not gate["passed"]
    assert gate["details"][0]["lc"] < 15


def test_qa_gate_accepts_calm_portrait(tmp_path):
    result = qa.run_qa_gate(episode(tmp_path, "pass"), tmp_path, "9x16", calm=True)
    assert result["passed"], result["gates"]
    assert result["aspect"] == "9:16"
    assert result["gates"]["motion_stall"]["windows_checked"] > 0
    assert result["gates"]["word_budget"]["max_words"] == 2
    assert Path(result["contact_sheet"]).name == "qa_contact_9x16.jpg"


def test_qa_missing_state_is_clean_failure(tmp_path):
    result = qa.run_qa_gate(episode(tmp_path, "legacy", 0.5), tmp_path, emit_contact=False)
    assert not result["passed"]
    assert "__qaState" in result["gates"]["qa_state"]["details"][0]["error"]


def test_safe_area_words_and_holds():
    gates = {
        name: dict(passed=True, details=[])
        for name in ("safe_area", "word_budget", "apca_contrast", "frame0_hook", "motion_stall")
    }
    gates["word_budget"].update(max_callouts=0, max_words=0)
    box = dict(role="callout", x=0, y=90, w=200, h=20, fontPx=12, text="ONE TWO THREE")
    state = dict(boxes=[box], calloutCount=2)
    meta = dict(maxSimultaneousCallouts=1, maxWordsPerCallout=2)
    qa._layout(gates, 0.5, state, np.zeros((640, 360, 3), np.uint8), meta)
    assert len(gates["word_budget"]["details"]) == 2
    assert not gates["safe_area"]["passed"]
    assert gates["safe_area"]["details"][0]["min_font_px"] == 13
    edges = {t: np.zeros((8, 8)) for t in (0, 0.2, 1.5, 3)}
    qa._motion(gates, edges, 0.2, [(0, 1.5), (1.5, 3)], {2}, [[0.5, 0.8]])
    assert gates["motion_stall"]["windows_checked"] == 0
    assert gates["motion_stall"]["passed"] and not gates["frame0_hook"]["passed"]


def test_apca_polarity_and_inset():
    black, white = qa.srgb_to_y([[0, 0, 0], [255, 255, 255]])
    assert float(qa.apca_lc(black, white)) == pytest.approx(106.04, abs=0.02)
    assert float(qa.apca_lc(white, black)) == pytest.approx(-107.88, abs=0.02)
    rgb = np.full((24, 100, 3), 255, dtype=np.uint8)
    rgb[1:-1, 1:-1] = [11, 13, 17]
    box = dict(x=0, y=0, w=100, h=24)
    assert qa.box_contrast(rgb, box) == 0
    rgb[5:18, 5:90:6] = [242, 194, 0]
    assert qa.box_contrast(rgb, box) > 70


def test_silent_default_contract(tmp_path):
    _, stream = preview(tmp_path, episode(tmp_path, "moving"), "--aspect", "16x9")
    assert (stream["width"], stream["height"]) == (960, 540)
    assert int(stream["nb_frames"]) == 30


def test_audio_and_uneven_shards(tmp_path):
    html = episode(tmp_path, "moving")
    result = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                str(SCRIPTS / "render_explainer.py"),
                str(html),
                "--out",
                str(tmp_path),
                "--preview",
                "--audio",
                "--shards",
                "4",
                "--capture-format",
                "jpeg",
            ]
        )
    )
    assert result["audio_streams"] == 1
    assert result["duration_s"] == pytest.approx(2, abs=0.0001)
    assert result["frames"] == 30
    stats = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-i",
            result["mp4"],
            "-map",
            "0:a",
            "-af",
            "loudnorm=print_format=json",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stderr
    loudness = json.loads(stats[stats.rfind("{") : stats.rfind("}") + 1])
    assert float(loudness["input_i"]) == pytest.approx(-16, abs=1)


def test_preflight_stops_failed_render(tmp_path):
    html = episode(tmp_path, "static", 0.5)
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "render_explainer.py"),
            str(html),
            "--out",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert json.loads(result.stdout)["qa_status"] == "failed"
    assert not list(tmp_path.glob("*.mp4"))


def test_calm_mode_locks_zoom(tmp_path):
    html = episode(tmp_path, "zoom")
    for calm, expected in [(False, 1.2), (True, 1.0)]:
        with qa.episode_page(html, "9:16", 540, 960, calm) as (page, _):
            qa.draw_frame(page, 1, 540, 960)
            assert page.evaluate("window.__qaState().camera.zoom") == expected
    path, _ = preview(tmp_path, html, "--calm", "--aspect", "9x16")
    assert frame(path, 15, 540, 960)[20, 20].min() > 240


def test_splice_after_combines_clips(tmp_path):
    clip = tmp_path / "color.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=320x240:r=24:d=1",
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(clip),
        ],
        check=True,
    )
    path, stream = preview(tmp_path, episode(tmp_path, "moving"), "--skip-qa", "--splice-after", str(clip))
    assert float(stream["duration"]) == pytest.approx(2 + 1 - 0.35, abs=0.15)
    tail = frame(path, int(stream["nb_frames"]) - 1, 960, 540)
    assert tail[270, 480, 0] > 240 and tail[270, 10].max() < 20


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, *sys.argv[1:]]))
