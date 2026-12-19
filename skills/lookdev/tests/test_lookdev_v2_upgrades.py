"""Offline end-to-end checks for acquisition, modular pre-gates, rubrics, and context grids."""

import base64
import hashlib
import io
import json
import os
import secrets
import struct
import subprocess
import sys
import urllib.error
from email.message import Message
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import acquire_oracle  # noqa: E402
import compose_grid  # noqa: E402
from lookdev_common import RUBRICS, compute_weighted_score  # noqa: E402

PROVIDERS = [
    ("video", "fal-seedance2", "fal-ai/bytedance/seedance-2.0/reference-to-video", 0.90),
    ("video", "fal-veo31", "fal-ai/veo3.1/fast", 0.75),
    ("video", "fal-kling3", "fal-ai/kling-video/v3/pro/image-to-video", 0.70),
    ("image", "fal-imagen4", "fal-ai/imagen4", 0.04),
    ("macro", "fal-flux", "fal-ai/flux-pro/v1.1-ultra", 0.06),
    ("4view", "openrouter-nano-banana", "google/gemini-nano-banana-3", 0.04),
]
CREDENTIALS = ("FAL_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY")


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in CREDENTIALS:
        monkeypatch.setenv(name, secrets.token_hex(24))


def cli(script, *args, success=True):
    proc = subprocess.run(
        [sys.executable, SCRIPT_DIR / f"{script}.py", *map(str, args)],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if any(os.environ[name] in proc.stdout + proc.stderr for name in CREDENTIALS):
        pytest.fail("A credential appeared in command output")
    assert (proc.returncode == 0) == success, (proc.stdout, proc.stderr)
    assert "Traceback" not in proc.stderr
    return proc


def request_args(kind="image", *extra):
    return [
        "--target",
        "../test part",
        "--kind",
        kind,
        "--prompt",
        "Copper petals",
        "--out-dir",
        "ref_oracles/run",
        "--budget-usd",
        "2",
        *extra,
    ]


def dry_run(kind="image", *extra):
    proc = cli("acquire_oracle", *request_args(kind, *extra), "--dry-run")
    assert not Path("ref_oracles").exists()
    return json.loads(proc.stdout)


@pytest.mark.parametrize(
    "regime,terms",
    [
        (
            "earth",
            [
                "photoreal",
                "1g",
                "atmospheric scattering",
                "gravity settling",
                "air drag",
                "sky fill",
            ],
        ),
        (
            "hard-vacuum",
            [
                "zero-g",
                "zero-atmosphere",
                "0.53 deg",
                "razor-hard shadows",
                "black void",
                "ballistic straight-line ejecta",
                "symmetric radial expansion",
                "blackbody",
            ],
        ),
        ("stylized", ["artistic silhouette", "value grouping", "deliberate palette"]),
    ],
)
def test_regime(regime, terms):
    plan = dry_run("image", "--regime", regime)
    assert plan["dry_run"] and plan["regime"] == regime
    assert plan["kind"] == "image" and plan["target"] == "../test part"
    assert plan["budget_usd"] == 2 and plan["output_files"] == [] and plan["ref_inputs"] == []
    assert plan["provenance_path"] == "ref_oracles/run/oracle_provenance.json"
    assert (
        plan["regime_anchor"] in plan["effective_prompt"]
        and "Copper petals" in plan["effective_prompt"]
    )
    assert all(term in plan["regime_anchor"].lower() for term in terms)
    if regime == "hard-vacuum":
        for term in (
            "rising flames",
            "teardrop flame",
            "billowing smoke",
            "air drag",
            "aerodynamic banking",
            "blue nebula fill",
        ):
            assert term in plan["negative_prompt"] and term in plan["effective_prompt"]
    else:
        assert not plan["negative_prompt"]


def references(provider):
    args = []
    if provider == "fal-seedance2":
        Path("ref.mp4").write_bytes(b"movie")
        args.extend(["--ref-video", "ref.mp4"])
    if provider in ("fal-seedance2", "fal-kling3"):
        Path("ref.png").write_bytes(b"picture")
        args.extend(["--ref-image", "ref.png"])
    return args


@pytest.mark.parametrize("kind,provider,endpoint,cost", PROVIDERS)
def test_routes_and_prices(kind, provider, endpoint, cost):
    refs = references(provider)
    plan = dry_run(kind, *refs)
    assert plan == dry_run(kind, *refs, "--provider", provider)
    assert plan["regime"] == "earth" and plan["provider"] == provider
    assert plan["endpoint"] == endpoint and plan["estimated_cost_usd"] == cost
    assert plan["audio_enabled"] is False and plan["duration_s"] == 5
    assert len(plan["ref_inputs"]) == len(refs) // 2
    for item in plan["ref_inputs"]:
        assert item["sha256"] == hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest()
    if kind == "video":
        audio = dry_run(kind, *refs, "--audio")
        assert audio["audio_enabled"] and audio["estimated_cost_usd"] == cost * 2
        assert dry_run(kind, *refs, "--duration-s", 4)["estimated_cost_usd"] == round(cost * 0.8, 4)
    if kind == "4view":
        assert all(
            term in plan["effective_prompt"]
            for term in (
                "Orthographic",
                "front",
                "side",
                "rear",
                "top/three-quarter",
                "consistent scale",
            )
        )
    if kind == "macro":
        assert "macro surface detail" in plan["effective_prompt"]


@pytest.mark.parametrize(
    "kind,extra,error",
    [
        ("image", ["--provider", "fal-veo31"], "incompatible"),
        ("video", ["--provider", "fal-flux"], "incompatible"),
        ("image", ["--budget-usd", "0.0399"], "exceeds budget"),
        ("video", ["--audio", "--budget-usd", "1"], "exceeds budget"),
        ("video", ["--duration-s", "inf"], "duration"),
        ("image", ["--budget-usd", "nan"], "budget"),
        ("image", ["--budget-usd", "-1"], "budget"),
        ("image", ["--prompt", "  "], "prompt"),
        ("image", ["--out-dir", "assets"], "ref_oracles"),
        ("video", ["--out-dir", "ref_oracles/../assets"], "ref_oracles"),
        ("video", ["--ref-video", "absent.mp4"], "missing"),
        ("image", ["--ref-image", "absent.png"], "missing"),
    ],
)
def test_refusal(kind, extra, error):
    proc = cli("acquire_oracle", *request_args(kind, *extra), "--dry-run", success=False)
    assert error in proc.stderr.lower()
    assert not list(Path.cwd().iterdir())


def test_path_escape_and_live_budget(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Network access or credential lookup before validation")

    monkeypatch.setattr(acquire_oracle.urllib.request, "urlopen", unexpected)
    monkeypatch.setattr(acquire_oracle.os, "environ", {})
    Path("assets").mkdir()
    Path("ref_oracles").symlink_to("assets", target_is_directory=True)
    monkeypatch.setattr(sys, "argv", ["acquire", *request_args()])
    with pytest.raises(ValueError, match="ref_oracles"):
        acquire_oracle.acquire(acquire_oracle.arguments())
    assert not list(Path("assets").iterdir())
    Path("ref_oracles").unlink()
    monkeypatch.setattr(sys, "argv", ["acquire", *request_args(), "--budget-usd", "0"])
    with pytest.raises(ValueError, match="budget"):
        acquire_oracle.acquire(acquire_oracle.arguments())
    assert not Path("ref_oracles").exists()


def test_dry_run_reads_no_credentials(monkeypatch):
    class NoCredentials(dict):
        def get(self, name, default=None):
            assert name not in CREDENTIALS
            return super().get(name, default)

    monkeypatch.setattr(sys, "argv", ["acquire", *request_args(), "--dry-run"])
    monkeypatch.setattr(acquire_oracle.os, "environ", NoCredentials())
    monkeypatch.setattr(
        acquire_oracle.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("network")
    )
    assert acquire_oracle.acquire(acquire_oracle.arguments())["dry_run"]


@pytest.mark.parametrize("kind,provider,endpoint,cost", PROVIDERS)
def test_offline_live_acquisition(monkeypatch, kind, provider, endpoint, cost):
    media = b"generated bytes"
    media_url = "https://cdn.example.invalid/output"
    job = "https://queue.fal.run/model/requests/42"
    network = []
    statuses = iter(["IN_QUEUE", "IN_PROGRESS", "COMPLETED"])

    def response(data, mime="application/json"):
        stream = io.BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())
        stream.headers = Message()
        stream.headers["Content-Type"] = mime
        return stream

    def send(req, timeout):
        url = req.full_url
        network.append(url)
        assert timeout > 0
        if url == media_url:
            assert not req.has_header("Authorization")
            return response(media, "video/mp4" if kind == "video" else "image/jpeg")
        assert req.has_header("Authorization")
        assert "Authorization" not in req.headers
        if url == job + "/status":
            return response({"status": next(statuses)})
        if url == job:
            return response({"video": {"url": media_url}})
        body = json.loads(req.data)
        assert req.get_method() == "POST"
        if kind == "video":
            assert url == "https://queue.fal.run/" + endpoint
            assert body["generate_audio"] is (provider == "fal-seedance2")
            assert body["duration"] == ("4s" if provider == "fal-veo31" else "4")
            if provider == "fal-seedance2":
                assert body["video_urls"][0].startswith("data:video/")
                assert body["image_urls"][0].startswith("data:image/")
            if provider == "fal-kling3":
                assert body["start_image_url"].startswith("data:image/")
            return response({"status_url": job + "/status", "response_url": job})
        if provider == "openrouter-nano-banana":
            assert url == "https://openrouter.ai/api/v1/chat/completions"
            assert body["model"] == endpoint and body["modalities"] == ["image", "text"]
            uri = "data:image/png;base64," + base64.b64encode(media).decode()
            return response({"choices": [{"message": {"images": [{"image_url": {"url": uri}}]}}]})
        assert url == "https://fal.run/" + endpoint
        assert body["prompt"] and body["num_images"] == 1
        return response({"images": [{"url": media_url}]})

    extra = references(provider) + ["--duration-s", "4"]
    if provider == "fal-seedance2":
        extra.append("--audio")
    monkeypatch.setattr(sys, "argv", ["acquire", *request_args(kind, *extra)])
    monkeypatch.setattr(acquire_oracle.urllib.request, "urlopen", send)
    monkeypatch.setattr(acquire_oracle.time, "sleep", lambda _: None)
    receipt = acquire_oracle.acquire(acquire_oracle.arguments())
    assert not receipt["dry_run"] and receipt["provider"] == provider
    saved = Path(receipt["provenance_path"]).read_text()
    if any(os.environ[name] in saved for name in CREDENTIALS):
        pytest.fail("Credential in provenance")
    assert json.loads(saved) == receipt
    (output,) = receipt["output_files"]
    path = Path(output["path"])
    assert path.parent == Path("ref_oracles/run") and path.stem == f"test_part_{kind}"
    assert path.read_bytes() == media and output["sha256"] == hashlib.sha256(media).hexdigest()
    if kind == "video":
        assert network.count(job + "/status") == 3


def test_untrusted_queue_and_empty_media(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected network request")

    monkeypatch.setattr(acquire_oracle.urllib.request, "urlopen", unexpected)
    with pytest.raises(ValueError, match="Untrusted"):
        acquire_oracle.api("https://queue.fal.run.example.invalid/model/status")
    monkeypatch.setattr(sys, "argv", ["acquire", *request_args()])
    monkeypatch.setattr(acquire_oracle, "media_url", lambda *_: "data:image/png;base64,")
    with pytest.raises(ValueError, match="empty"):
        acquire_oracle.acquire(acquire_oracle.arguments())
    assert not Path("ref_oracles").exists()


def test_http_error_redacted(monkeypatch):
    def fail(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, secrets.token_hex(), {}, None)

    monkeypatch.setattr(acquire_oracle.urllib.request, "urlopen", fail)
    monkeypatch.setattr(sys, "argv", ["acquire", *request_args()])
    with pytest.raises(
        RuntimeError, match=r"^Provider HTTP 401\. Check credentials and request parameters\.$"
    ):
        acquire_oracle.acquire(acquire_oracle.arguments())
    assert not Path("ref_oracles").exists()


def chunk(tag, data, pad):
    data += pad * (-len(data) % 4)
    return struct.pack("<I4s", len(data), tag) + data


def glb(
    name="base.glb",
    tris=1000,
    low=(-1, 0, -1),
    high=(1, 1, 1),
    materials=("steel",),
    sockets=(),
    *,
    edit=None,
    bounds=True,
):
    """Build an indexed triangle list with interleaved float positions and embedded indices."""
    vertices = [low, high, (low[0], high[1], low[2])]
    points = b"head" + b"".join(struct.pack("<I3f", 0, *v) for v in vertices)
    indices = struct.pack("<3H", 0, 1, 2) * tris
    binary = points + indices
    position = {"type": "VEC3", "componentType": 5126, "count": 3, "bufferView": 0, "byteOffset": 4}
    if bounds:
        position.update(min=low, max=high)
    nodes = [{"mesh": 0}] + [{"name": key, "translation": xyz} for key, xyz in sockets]
    doc = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(nodes)))}],
        "nodes": nodes,
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 4, "byteLength": len(points) - 4, "byteStride": 16},
            {"buffer": 0, "byteOffset": len(points), "byteLength": len(indices)},
        ],
        "accessors": [
            position,
            {"type": "SCALAR", "componentType": 5123, "count": tris * 3, "bufferView": 1},
        ],
        "materials": [{"name": n} for n in materials],
    }
    if edit:
        edit(doc)
    chunks = chunk(b"JSON", json.dumps(doc).encode(), b" ")
    if "buffers" in doc:
        chunks += chunk(b"BIN\0", binary, b"\0")
    path = Path(name)
    path.write_bytes(struct.pack("<4sII", b"glTF", 2, 12 + len(chunks)) + chunks)
    return path


def gate(path, *args, mode="module", error=None):
    proc = cli("check_modular_asset", "--mode", mode, "--glb", path, *args, success=error is None)
    report = json.loads(proc.stdout)
    assert {
        "pass",
        "mode",
        "violations",
        "warnings",
        "checks",
        "lods",
        "sockets",
        "performance",
    } <= report.keys()
    assert report["mode"] == mode and report["pass"] == (error is None)
    assert proc.returncode == (0 if error is None else 1)
    if error is not None:
        assert report["violations"] and error.lower() in str(report["violations"]).lower()
    else:
        assert not report["violations"]
    return report


def json_file(name, data):
    path = Path(name)
    path.write_text(json.dumps(data))
    return path


SOCKETS = [("socket_left", [-1, 0, 0]), ("socket_right", [1, 0, 0])]
NAMES = [name for name, _ in SOCKETS]
OBJECTS = [{"name": name} for name in NAMES]


@pytest.mark.parametrize(
    "spec",
    [
        NAMES,
        OBJECTS,
        {"sockets": NAMES},
        {"sockets": OBJECTS},
        {"required_sockets": OBJECTS},
        {"required_sockets": NAMES},
    ],
)
def test_chassis_socket_formats(spec):
    path = glb(sockets=SOCKETS)
    config = json_file("sockets.json", spec)
    report = gate(path, "--sockets-spec", config, "--out", "work/result.json", mode="chassis")
    assert report["sockets"] == dict(SOCKETS)
    assert json.loads(Path("work/result.json").read_text()) == report
    gate(glb(sockets=SOCKETS[:1]), "--sockets-spec", config, mode="chassis", error="missing socket")


def test_chassis_auto_spacing_and_budget():
    path = glb(sockets=SOCKETS)
    assert gate(path, mode="chassis")["sockets"] == dict(SOCKETS)
    for mode in ("chassis", "module"):
        gate(path, "--max-lod0-tris", 999, mode=mode, error="budget")
    for sep in (0, 0.005):
        path = glb(sockets=[("socket_a", [0, 0, 0]), ("socket_b", [sep, 0, 0])])
        gate(path, mode="chassis", error="separation")
    gate(path, "--min-socket-sep", 0.005, mode="chassis")


@pytest.mark.parametrize(
    "low,high",
    [
        ((-1, 0, -1), (1, 1, 1)),
        ((-1, -0.5, -1), (1, 0.5, 1)),
        ((0, -0.5, -1), (2, 0.5, 1)),
    ],
)
def test_module_mounts_and_envelope(low, high):
    path = glb(low=low, high=high, bounds=False)
    report = gate(path, "--envelope", "2x1x2m")
    assert report["checks"]["pivot_distance_m"] == 0
    assert report["lods"]["lod0"]["size"] == [2, 1, 2]
    gate(path, "--envelope", "2x0.999x2", error="envelope")


def test_module_distance_and_bad_envelope():
    path = glb(low=(0.04, 0.04, 0))
    gate(path, error="pivot")
    gate(path, "--pivot-tol", "0.06")
    for value in ("2x0x2", "1x2", "1xnanx1", "infx1x1"):
        gate(path, "--envelope", value, error="envelope")


def test_nested_trs_matrix_instances_and_primitive_modes():
    def edit(doc):
        doc["nodes"] = [
            {
                "children": [1, 2],
                "translation": [10, 0, 0],
                "rotation": [0, 0, 1, 1],
                "scale": [2, 3, 1],
            },
            {
                "name": "socket_A",
                "mesh": 0,
                "matrix": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 1, 0, 0, 1],
            },
            {"name": "socket_B", "mesh": 0, "translation": [-1, 0, 0]},
            {"name": "socket_unused", "mesh": 0},
        ]
        primitives = doc["meshes"][0]["primitives"]
        primitives.extend([{"attributes": {"POSITION": 0}, "mode": mode} for mode in (4, 5)])
        primitives.append({"attributes": {"POSITION": 0}, "mode": 6, "indices": 1})

    report = gate(glb(tris=3, edit=edit, bounds=False), mode="chassis")
    assert report["sockets"]["socket_A"] == pytest.approx([10, 2, 0])
    assert report["sockets"]["socket_B"] == pytest.approx([10, -2, 0])
    assert "socket_unused" not in report["sockets"]
    base = report["lods"]["lod0"]
    assert base["triangles"] == 2 * (3 + 1 + 1 + 7)
    assert base["min"] == pytest.approx([7, -4, -1])
    assert base["max"] == pytest.approx([10, 4, 1])


def test_metadata_only_glb():
    def edit(doc):
        del doc["buffers"], doc["bufferViews"]
        for accessor in doc["accessors"]:
            del accessor["bufferView"]

    assert gate(glb(edit=edit))["lods"]["lod0"]["triangles"] == 1000


@pytest.mark.parametrize(
    "edit",
    [
        lambda d: d["nodes"][0].update(children=[0]),
        lambda d: d["nodes"][0].update(translation=[0, float("nan"), 0]),
        lambda d: d["nodes"][0].update(matrix=[float("inf")] * 16),
        lambda d: d["nodes"][0].pop("mesh"),
        lambda d: d["nodes"][0].update(mesh=-1),
        lambda d: d["accessors"][0].update(max=[float("inf"), 1, 1]),
        lambda d: d["accessors"][0].update(bufferView=37),
        lambda d: d["accessors"][1].update(count=30000),
    ],
)
def test_invalid_scene(edit):
    gate(glb(edit=edit), error="invalid input")


@pytest.mark.parametrize(
    "offset,data",
    [
        (0, b"test"),
        (4, struct.pack("<I", 1)),
        (8, b"\0" * 4),
        (12, b"\xff" * 4),
        (16, b"JUNK"),
    ],
)
def test_corrupt_glb(offset, data):
    path = glb()
    raw = bytearray(path.read_bytes())
    raw[offset : offset + 4] = data
    path.write_bytes(raw)
    gate(path, error="glb")
    path.write_bytes(raw[:10])
    gate(path, error="truncated")


def test_lod_chain_and_parity():
    base, mid, far = glb(), glb("mid.glb", 250), glb("far.glb", 60)
    chain = ["--lod1", mid, "--lod2", far]
    report = gate(base, *chain)
    assert [lod["triangles"] for lod in report["lods"].values()] == [1000, 250, 60]
    gate(base, "--lod2", far)
    gate(base, "--lod2", glb("over.glb", 81), error="lod2 triangle ratio")
    gate(base, "--lod1", glb("over.glb", 301), error="lod1 triangle ratio")
    gate(base, "--lod1", glb("equal.glb", 60), "--lod2", far, error="previous")
    gate(base, "--lod1", glb("large.glb", 250, high=(1, 1.06, 1)), error="drift")
    gate(base, "--lod2", glb("shift.glb", 60, low=(0, 0, -1), high=(2, 1, 1)), error="drift")


def test_lod_inclusive_drift_limit():
    base = glb()
    gate(base, "--lod1", glb("mid.glb", 300, high=(1, 1.05, 1)))
    gate(base, "--lod2", glb("far.glb", 80, high=(1, 1.05001, 1)), error="drift")


def test_material_budget_and_duplicates():
    base = glb(materials=["metal", "metal"])
    report = gate(base)
    assert "duplicate material" in str(report["warnings"]) and "metal" in str(report["warnings"])
    gate(base, "--max-materials", 1, error="material")
    gate(base, "--lod1", glb("mid.glb", 200, materials=["a", "b", "c"]), error="lod1 material")


@pytest.mark.parametrize(
    "metrics,error",
    [
        ({"gpu_avg_ms": 7.8}, None),
        ({"gpu_avg_ms": 9.5}, "gpu_avg_ms"),
        ({"fps_avg": 125}, None),
        ({"fps_avg": 90}, "fps_avg"),
        ({"gpu_avg_ms": 0, "fps_avg": 120}, None),
        ({"gpu_avg_ms": 7.8, "fps_avg": 90}, "fps_avg"),
        ({"gpu_avg_ms": -1}, "gpu_avg_ms"),
        ({"fps_avg": 0}, "fps_avg"),
        ({"gpu_avg_ms": float("nan")}, "finite"),
        ({"fps_avg": float("inf")}, "finite"),
        ({"gpu_avg_ms": True}, "finite"),
        ({}, "metrics"),
    ],
)
def test_performance(metrics, error):
    path = json_file("metrics.json", metrics)
    report = gate(glb(), "--metrics-json", path, "--fps-target", 120, error=error)
    assert report["performance"]["frame_budget_ms"] == pytest.approx(1000 / 120)
    json.dumps(report, allow_nan=False)


def test_report_guard():
    path = glb()
    before = path.read_bytes()
    gate(path, "--out", "ref_oracles/report.json", error="ref_oracles")
    assert not Path("ref_oracles").exists()
    gate(path, "--out", path, error="overwrite")
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "asset,keys",
    [
        (
            "hard_vacuum_vfx",
            [
                "vacuum_kinematics_timing",
                "optical_spectrum_blackbody",
                "zero_g_morphology_detail",
                "in_engine_readability",
            ],
        ),
        (
            "modular_component",
            [
                "socket_collar_fit",
                "mounted_scale_coherence",
                "material_swatch_match",
                "lod_silhouette_readability",
            ],
        ),
    ],
)
def test_rubric_scoring_and_dry_runs(asset, keys):
    assert [axis["key"] for axis in RUBRICS[asset]["axes"]] == keys
    assert compute_weighted_score(asset, dict(zip(keys, [10, 8, 6, 5]))) == 7.5
    spec = json_file(
        "spec.json",
        {
            "asset_type": asset,
            "summary": "Mount",
            "silhouette_notes": "Round",
            "structural_components": [],
            "materials": [],
            "lighting_and_color": "Cool",
            "motion_notes": [],
            "acceptance_checks": [],
        },
    )
    Image.new("RGB", (10, 10), "blue").save("view.png")
    for script, args in [
        ("deconstruct_oracle", ["--oracle", "view.png"]),
        ("opus_judge", ["--grid", "view.png", "--spec", spec]),
    ]:
        proc = cli(script, *args, "--out", "result.json", "--asset-type", asset, "--dry-run")
        command = json.loads(proc.stdout)["command"]
        prompt = command[command.index("-p") + 1]
        assert not Path("result.json").exists()
        assert all(key in prompt for key in keys)
        if asset == "hard_vacuum_vfx":
            assert "Automatic hard-fail penalties (cap affected axis at <= 3.0)" in prompt
            for penalty in (
                "teardrop buoyant flames",
                "curling smoke plumes",
                "decelerating sparks",
                "aerodynamic missile banking",
                "grey ambient fill",
            ):
                assert penalty in prompt
            if script == "opus_judge":
                assert "cap each affected axis at <= 3.0" in prompt
        else:
            assert "standalone views" in prompt and "mounted-in-context panels" in prompt
            assert "hard-fail" not in prompt


@pytest.mark.parametrize("include_clay,override", [(False, False), (True, False), (True, True)])
def test_context_grid(include_clay, override):
    colors = [
        (220, 0, 0),
        (0, 100, 230),
        (220, 220, 220),
        (10, 205, 110),
        (250, 130, 5),
        (112, 25, 160),
    ]
    files = ["oracle.png", "beauty.png", "clay.png", "mounted.png", "chip=2.png", "far.png"]
    for path, color in zip(files, colors):
        Image.new("RGB", (40, 30), color).save(path)
    args = ["--oracle", files[0], "--beauty", files[1]]
    headers = [
        "ORACLE",
        "CANDIDATE BEAUTY",
        "CANDIDATE CLAY / SILHOUETTE",
        "MOUNTED CONTEXT",
        "Paint chip",
        "LOD2",
    ]
    if include_clay:
        args += ["--clay", files[2]]
    else:
        del headers[2], colors[2]
    args += [
        "--mounted-image",
        files[3],
        "--mounted-image",
        files[1],
        "--context-panel",
        "Paint chip=chip=2.png",
        "--context-panel",
        "LOD2=far.png",
    ]
    if override:
        headers = ["A", "B", "C", "Installed", "Swatch", "Distance"]
        args += ["--labels", ",".join(headers)]
    width, height = 300, 120
    cli("compose_grid", *args, "--cell-width", width, "--cell-height", height, "--out", "grid.png")
    with Image.open("grid.png") as grid:
        assert grid.format == "PNG"
        assert grid.size == (12 + len(headers) * (width + 12), 64 + 2 * (height + 12))
        for i, (label, color) in enumerate(zip(headers, colors)):
            x = 12 + i * (width + 12)
            assert grid.getpixel((x + width // 2, 64 + height // 2)) == color
            expected = Image.new("RGB", (width, 40), "#12161C")
            compose_grid.centered(ImageDraw.Draw(expected), (0, 0, width - 1, 39), label, 17)
            assert grid.crop((x, 12, x + width, 52)).tobytes() == expected.tobytes()
        mounted_x = 12 + (len(headers) - 3) * (width + 12) + width // 2
        assert grid.getpixel((mounted_x, 64 + height + 12 + height // 2)) == colors[1]


def test_context_input_protection_and_invalid_panels():
    for path in ("oracle.png", "beauty.png", "mounted.png", "detail.png"):
        Image.new("RGB", (5, 5), "red").save(path)
    args = ["--oracle", "oracle.png", "--beauty", "beauty.png"]
    for bad in ("label", "=detail.png", "   =detail.png", "label=", "label= "):
        proc = cli("compose_grid", *args, "--context-panel", bad, "--out", "out.png", success=False)
        assert "LABEL=PATH" in proc.stderr
    for out in ("mounted.png", "detail.png", "ref_oracles/grid.png"):
        proc = cli(
            "compose_grid",
            *args,
            "--mounted-image",
            "mounted.png",
            "--context-panel",
            "Detail=detail.png",
            "--out",
            out,
            success=False,
        )
        assert "OPSEC" in proc.stderr
