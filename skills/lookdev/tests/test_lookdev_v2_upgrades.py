"""Offline end-to-end checks for acquisition, modular pre-gates, rubrics, and context grids."""

import base64
import hashlib
import io
import json
import os
import secrets
import shutil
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
import lookdev_loop  # noqa: E402
import test_lookdev as loop_tests  # noqa: E402
from lookdev_common import (  # noqa: E402
    RUBRICS,
    analyze_candidate_telemetry,
    compute_weighted_score,
    validate_spec_payload,
    validate_spec_receipt,
)
from test_event_log_sampling import make_synthetic_flash_clip  # noqa: E402
from test_lookdev import project as project  # noqa: E402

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


def ship_glb(*, axis="x", tail_width=1, tail_height=1, shift=0, mode=4, indexed=True):
    """Instance a fin on each side at three stations, with the widest pair amidships."""
    corners = [(1, -1, 0), (3, -1, 0), (3, 1, 0), (1, 1, 0)]
    order = {4: [0, 1, 2, 0, 2, 3], 5: [0, 1, 3, 2], 6: [0, 1, 2, 3]}[mode]
    vertices = corners if indexed else [corners[i] for i in order]
    binary = b"".join(struct.pack("<3f", *v) for v in vertices)
    primitive = {"attributes": {"POSITION": 0}, "mode": mode}
    views = [{"buffer": 0, "byteLength": len(binary)}]
    accessors = [
        {"type": "VEC3", "componentType": 5126, "count": len(vertices), "bufferView": 0,
         "min": [1, -1, 0], "max": [3, 1, 0]}
    ]
    if indexed:
        primitive["indices"] = 1
        views.append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(order)})
        accessors.append(
            {"type": "SCALAR", "componentType": 5121, "count": len(order), "bufferView": 1}
        )
        binary += bytes(order)

    root = {"children": []}
    if axis == "z":
        root["matrix"] = [0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 0, 0, 0, shift, 1]
    else:
        root["translation"] = [shift, 0, 0]
    nodes = [root]
    for z, width in [(-6, 1), (0, 2), (6, 0.5)]:
        for side in (-1, 1):
            sx, sy = (-tail_width, tail_height) if (side, z) == (-1, -6) else (side * width, 1)
            root["children"].append(len(nodes))
            nodes.append({"mesh": 0, "translation": [0, 0, z], "scale": [sx, sy, 1]})
    doc = {
        "asset": {"version": "2.0"},
        "nodes": nodes,
        "meshes": [{"primitives": [primitive]}],
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": views,
        "accessors": accessors,
    }
    chunks = chunk(b"JSON", json.dumps(doc).encode(), b" ") + chunk(b"BIN\0", binary, b"\0")
    path = Path("ship.glb")
    path.write_bytes(struct.pack("<4sII", b"glTF", 2, 12 + len(chunks)) + chunks)
    return path


@pytest.mark.parametrize("axis,long_axis", [("x", "z"), ("z", "x")])
def test_ship_symmetry_and_local_tail_mismatch(axis, long_axis):
    flags = ["--check-symmetry", axis]
    report = gate(ship_glb(axis=axis), *flags, mode="chassis")
    check = report["checks"]["symmetry"]
    assert (check["axis"], check["longitudinal_axis"], check["tol"]) == (axis, long_axis, 0.03)
    assert check["bbox_center_offset_ratio"] == 0
    assert set(check["slices"]) == {"aft", "mid", "bow"}
    for stats in check["slices"].values():
        assert stats["neg"] == stats["pos"]
        assert stats["neg"]["count"] == 4
    report = gate(ship_glb(axis=axis, tail_width=1.5), *flags, error="aft")
    check = report["checks"]["symmetry"]
    assert check["bbox_center_offset_ratio"] == 0
    assert check["slices"]["aft"]["max_extent_imbalance"] == pytest.approx(1.5 / 12)
    assert all(f"{axis} aft {long_axis}=[-6, -2]" in v for v in report["violations"])


def test_symmetry_opt_in_and_world_bbox_offset():
    assert not any("symmetry" in key for key in gate(ship_glb(tail_width=1.5))["checks"])
    path = ship_glb(shift=0.75)
    report = gate(path, "--check-symmetry", "x", error="bbox center offset")
    assert report["checks"]["symmetry"]["bbox_center_offset_ratio"] == 0.125


@pytest.mark.parametrize("tol", ["-0.01", "nan", "inf"])
def test_invalid_symmetry_tolerance(tol):
    gate(ship_glb(), "--check-symmetry", "x", "--symmetry-tol", tol, error="Invalid --symmetry-tol")


@pytest.mark.parametrize("mode", [4, 5, 6])
@pytest.mark.parametrize("indexed", [False, True])
def test_tail_surface_area_with_identical_counts_extents_and_centroids(mode, indexed):
    path = ship_glb(tail_height=0.5, mode=mode, indexed=indexed)
    report = gate(path, "--check-symmetry", "x", error="surface_area_imbalance")
    assert len(report["violations"]) == 1
    aft = report["checks"]["symmetry"]["slices"]["aft"]
    assert aft["neg"]["surface_area"] == 2
    assert aft["pos"]["surface_area"] == 4
    assert aft["surface_area_imbalance"] == pytest.approx(1 / 3)
    gate(path, "--check-symmetry", "x", "--symmetry-tol", 1 / 3)


def test_symmetry_degenerate_spans_and_centerline():
    path = glb(low=(0, 0, 0), high=(0, 1, 0))
    check = gate(path, "--check-symmetry", "x")["checks"]["symmetry"]
    assert check["bbox_center_offset_ratio"] == 0
    assert all(s["neg"]["count"] == s["pos"]["count"] == 0 for s in check["slices"].values())
    path = glb(low=(1, 0, 0), high=(1, 1, 0))
    report = gate(path, "--check-symmetry", "x", mode="chassis", error="bbox center offset")
    check = report["checks"]["symmetry"]
    assert check["bbox_center_offset_ratio"] is None
    assert check["slices"]["mid"]["pos"]["count"] == 3
    assert check["slices"]["mid"]["count_imbalance"] == 1


@pytest.mark.parametrize(
    "edit",
    [
        lambda doc: doc["accessors"][0].pop("bufferView"),
        lambda doc: doc["accessors"][0].update(sparse={}),
        lambda doc: doc["accessors"][0].update(componentType=5123),
    ],
)
def test_symmetry_requires_dense_float_positions_even_with_bounds(edit):
    path = glb(edit=edit)
    gate(path)
    gate(path, "--check-symmetry", "x", error="dense float32 VEC3 POSITION")


@pytest.mark.parametrize("index_type", [None, 5126, 9999])
def test_symmetry_skips_unavailable_indices_but_checks_interleaved_vertices(index_type):
    def edit(doc):
        indices = doc["accessors"][1]
        if index_type is None:
            del indices["bufferView"]
        else:
            indices["componentType"] = index_type
        doc["nodes"].append({"mesh": 0, "scale": [-1, 1, 1], "translation": [0, 0.25, 0.25]})
        doc["scenes"][0]["nodes"].append(1)

    path = glb(edit=edit, tris=1)
    report = gate(path, "--check-symmetry", "x", error="centroid_up_imbalance")
    aft = report["checks"]["symmetry"]["slices"]["aft"]
    assert aft["neg"]["count"] == aft["pos"]["count"] == 2
    assert aft["neg"]["surface_area"] == aft["pos"]["surface_area"] == 0
    assert aft["centroid_up_imbalance"] == pytest.approx(0.25 / 1.25)
    assert aft["centroid_long_imbalance"] == pytest.approx(0.25 / 2.25)
    assert any("centroid_long_imbalance" in v for v in report["violations"])


def test_symmetry_rejects_nonfinite_binary_position_despite_finite_bounds():
    path = glb()
    raw = bytearray(path.read_bytes())
    struct.pack_into("<f", raw, raw.index(b"head") + 8, float("nan"))
    path.write_bytes(raw)
    gate(path, "--check-symmetry", "x", error="Non-finite world POSITION")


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


@pytest.mark.parametrize(
    "asset,axis",
    [("model", "silhouette_proportions"), ("modular_component", "lod_silhouette_readability")],
)
def test_oracle_checks_precede_spec_in_judge_prompt(asset, axis):
    spec = json_file(
        "spec.json",
        {
            "asset_type": asset,
            "summary": "Two horizontal rail jaws",
            "silhouette_notes": "",
            "structural_components": [],
            "materials": [],
            "lighting_and_color": "",
            "motion_notes": [],
            "acceptance_checks": [],
        },
    )
    Image.new("RGB", (10, 10)).save("grid.png")
    proc = cli(
        "opus_judge", "--grid", "grid.png", "--spec", spec, "--asset-type", asset,
        "--out", "result.json", "--dry-run",
    )
    command = json.loads(proc.stdout)["command"]
    prompt = command[command.index("-p") + 1]
    before, separator, after = prompt.partition("Spec: ")
    assert separator and "Two horizontal rail jaws" in after
    for term in (
        "Oracle Image Outranks spec.json", "SPEC_DRIFT", "spec_drift: true", "notes",
        "top_deltas", "clay_findings", "Candidate Beauty", "Clay/Silhouette", f"{axis} <= 5.5",
        "Cross-View 3D Consistency", "Side Profile (F01)", "Dorsal Plan (F02)", "3D orientation",
        "Bilateral Silhouette", "Tail/Bow Alignment", "port/starboard", "tails flanking engines",
        f"{axis} <= 6.0",
    ):
        assert term in before
    if asset == "modular_component":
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


def saved_spec(project, asset="model", asset_id="ship"):
    work = project / ".lookdev" / asset_id
    work.mkdir(parents=True, exist_ok=True)
    json_file(work / "spec.json", {**loop_tests.SPEC, "asset_type": asset})
    return work


def prompt(plan):
    return loop_tests.flag(plan["command"], "-p")


def test_topology_schema_and_scoped_prompts(project):
    legacy = loop_tests.SPEC.copy()
    del legacy["cross_view_topology"]
    with pytest.raises(ValueError, match="cross_view_topology"):
        validate_spec_payload(legacy, "model")
    assert validate_spec_receipt(legacy, "model") == legacy

    scope = ["--oracle-scope", "physics_and_palette_only"]
    proc = cli(
        "deconstruct_oracle", "--oracle", project / "beauty.png", "--asset-type", "model",
        "--out", "spec.json", *scope, "--ignore-oracle-aspect", "jet layout", "--dry-run",
    )
    text = prompt(json.loads(proc.stdout))
    for term in ("cross_view_topology", "slots, split planes, and aft enclosures",
                 "physics_and_palette_only", "ignore_oracle_aspects", "jet layout"):
        assert term in text

    plan = loop_tests.judge(
        project, "--dry-run", *scope, "--editable-file", "src/jet.py",
        "--candidate-telemetry", json_file("telemetry.json", {"max_peak_luma": 237}),
        "--prev-judge", json_file("prev.json", loop_tests.score(7)),
    )
    text = prompt(plan)
    for term in (
        "spec_conflicts", "SPEC_DRIFT", "split-plane, slot, and enclosure", "aft enclosures",
        "physics_and_palette_only", "Do NOT penalize", "cones or jets", "360-degree fireball",
        "src/jet.py", "exact_fix must reference a real path", "verbatim",
        'Measured candidate telemetry: {"max_peak_luma":237}',
        "do NOT blindly carry forward", "unless freshly confirmed",
    ):
        assert term in text
    assert not loop_tests.calls()


def test_conflicts_normalized_by_judge(project):
    conflicts = ["The slot runs vertically in the top view."]
    loop_tests.replies({**loop_tests.score(6), "spec_conflicts": conflicts})
    result = loop_tests.judge(project)
    assert result["spec_conflicts"] == conflicts and result["spec_drift"] is True
    assert result["notes"] == "spec_drift: true\nscored"


def sprite(name, box=(16, 12, 47, 51)):
    image = Image.new("RGBA", (64, 64))
    ImageDraw.Draw(image).rectangle(box, fill="white")
    image.save(name)
    return Path(name)


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
def test_opaque_screenshots_ignore_alpha_but_gate_shadows(mode):
    Image.new(mode, (24, 24), "gray").save("screen.png")
    result = analyze_candidate_telemetry(["screen.png"], border_alpha_max=0)
    assert result["pass"] and result["frames"][0]["is_transparent"] is False
    result = analyze_candidate_telemetry(["screen.png"], shadow_p05_max=12)
    assert not result["pass"] and "median_shadow_p05" in result["violations"][0]


def test_image_and_modular_telemetry():
    clean = sprite("clean.png")
    clipped = sprite("clip.png", (0, 16, 63, 47))
    skew = sprite("skew.png", (4, 12, 15, 51))
    result = analyze_candidate_telemetry([clipped], border_alpha_max=0)
    assert not result["pass"] and result["frames"][0]["border_alpha_clip"] > 0
    result = analyze_candidate_telemetry(
        [clean, skew], oracle_path=clean, min_silhouette_iou=0.8, mirror_axis="lr", max_mirror_diff=0,
    )
    assert not result["pass"]
    assert result["summary"]["silhouette_iou"] == 0 and result["summary"]["mirror_diff"] > 0
    assert {v.split()[0] for v in result["violations"]} == {"silhouette_iou", "mirror_diff"}

    args = ["--image-mirror-check", "lr", "--max-mirror-diff", 0, "--border-alpha-max", 0]
    path = glb()
    report = gate(path, *args, "--telemetry-image", clean)
    assert report["checks"]["image_telemetry"]["pass"]
    gate(path, *args, "--telemetry-image", clipped, error="border_alpha_clip")
    gate(path, *args, "--telemetry-image", skew, error="mirror_diff")


def test_decelerating_front():
    result = analyze_candidate_telemetry(
        [], video_telemetry={"summary": {"r_t_curve_px": [[0, 10], [1, 20], [2, 12]]}},
        max_r_decel_drop=0.15,
    )
    assert not result["pass"] and "max_decel_drop" in result["violations"][0]
    assert result["summary"]["r_front"]["max_decel_drop"] == pytest.approx(0.4)


@pytest.mark.parametrize("asset,flags,metric", [
    ("hard_vacuum_vfx", ["--telemetry-gate"], "max_border_alpha_clip"),
    ("model", ["--border-alpha-max", "0"], "max_border_alpha_clip"),
    ("model", ["--min-peak-luma", "256"], "max_peak_luma"),
    ("model", ["--min-r-expansion", "1"], "r_t_expansion_ratio"),
    ("model", ["--image-mirror-check", "lr", "--max-mirror-diff", "0"], "mirror_diff"),
    ("model", ["--min-silhouette-iou", "0.99"], "silhouette_iou"),
])
def test_telemetry_stops_before_judge(project, asset, flags, metric):
    work = saved_spec(project, asset)
    sprite(project / "beauty.png", (0, 10, 20, 40))
    report = loop_tests.run_loop(project, *flags, asset_type=asset, max_iters=1)
    row, = report["rounds"]
    assert row["status"] == "telemetry_failed" and metric in row["stderr"]
    assert row["telemetry"] == json.loads((work / "telemetry_round_1.json").read_text())
    assert row["stderr"] == "\n".join(row["telemetry"]["violations"])
    assert row["stderr"] in (work / "round_1_handoff.md").read_text()
    assert not loop_tests.calls() and not (work / "judge_round_1.json").exists()


@pytest.mark.parametrize("asset,default", [
    ("model", "uniform"), ("vfx", "event-log"), ("hard_vacuum_vfx", "event-log"),
])
def test_sampling_default_and_override(project, asset, default):
    args = ["--config", loop_tests.config(project, asset_type=asset), "--dry-run"]
    assert json.loads(cli("lookdev_loop", *args).stdout)["video_sampling"] == default
    override = "uniform" if default == "event-log" else "event-log"
    plan = json.loads(cli("lookdev_loop", *args, "--video-sampling", override).stdout)
    assert plan["video_sampling"] == override


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg unavailable")
def test_flash_alignment_badges_and_candidate_telemetry(project):
    oracle = make_synthetic_flash_clip(project / "ref_oracles/flash.mp4", flash_frame=17)
    candidate = make_synthetic_flash_clip(project / "strip.mp4", flash_frame=1, total_frames=24)
    work = saved_spec(project, "hard_vacuum_vfx")
    loop_tests.replies({**loop_tests.score(9, "hard_vacuum_vfx"), "top_deltas": []})
    report = loop_tests.run_loop(
        project, "--telemetry-gate", "--max-r-decel-drop", 1,
        asset_type="hard_vacuum_vfx", oracle_paths=[str(oracle)], video_strip=str(candidate),
        beauty_paths=[], clay_glob="none*.png", cell_width=240, cell_height=120, max_iters=1,
    )
    assert report["status"] == "PASS"
    grid_data = json.loads((work / "grid_telemetry_round_1.json").read_text())
    assert grid_data["sampling_mode"] == "event-log"
    videos = grid_data["videos"]
    assert [v["peak_frame_idx"] for v in videos] == [17, 1]
    offsets = []
    for video in videos:
        frames = {f["offset_from_peak"]: f for f in video["sampled_frames"]}
        assert frames[0]["peak_luma"] >= 250
        offsets.append(set(frames))
    rows = sorted(offsets[0] | offsets[1])
    assert offsets[0] != offsets[1]
    with Image.open(work / "grid_round_1.png") as grid:
        assert grid.size == (516, 64 + 132 * len(rows))
        for col, video in enumerate(videos):
            x, y = 12 + col * 252, 64 + rows.index(0) * 132
            assert min(grid.getpixel((x + 120, y + 60))) >= 245
            expected = Image.new("RGB", (240, 120))
            compose_grid.draw_badge(expected, 0, 0, 240, 120,
                                    f"f{video['peak_frame_idx']:03d} (t0) Y:255", True)
            assert grid.crop((x + 6, y + 6, x + 100, y + 27)).tobytes() == (
                expected.crop((6, 6, 100, 27)).tobytes()
            )
            for missing in set(rows) - offsets[col]:
                y = 64 + rows.index(missing) * 132
                empty = Image.new("RGB", (240, 120), compose_grid.EMPTY)
                draw = ImageDraw.Draw(empty)
                draw.rectangle((0, 0, 239, 119), outline=compose_grid.BORDER)
                compose_grid.centered(draw, (0, 0, 239, 119), "N/A", 15, compose_grid.MUTED)
                assert grid.crop((x, y, x + 240, y + 120)).tobytes() == empty.tobytes()
    telemetry = json.loads((work / "telemetry_round_1.json").read_text())
    assert telemetry == analyze_candidate_telemetry([], video_telemetry=videos[1])
    assert telemetry != analyze_candidate_telemetry([], video_telemetry=videos[0])


def test_silhouette_diff_column_and_contours():
    oracle = sprite("oracle.png")
    candidate = sprite("beauty.png", (8, 16, 40, 47))
    cli("compose_grid", "--oracle", oracle, "--beauty", candidate, "--silhouette-diff",
        "--cell-width", 250, "--cell-height", 144, "--out", "grid.png")
    with Image.open("grid.png") as grid:
        assert grid.size == (12 + 3 * 262, 64 + 156)
        x = 12 + 2 * 262
        expected = Image.new("RGB", (250, 40), compose_grid.PANEL)
        compose_grid.centered(ImageDraw.Draw(expected), (0, 0, 249, 39), "SILHOUETTE DIFF", 17)
        assert grid.crop((x, 12, x + 250, 52)).tobytes() == expected.tobytes()
        overlay = grid.crop((x, 94, x + 250, 208))
        colors = {rgb for _, rgb in overlay.getcolors(overlay.width * overlay.height)}
        assert {(0, 212, 255), (255, 107, 0)} <= colors


@pytest.mark.parametrize("rows,panels,auto", [(3, 2, True), (1, 3, True), (3, 3, False), (1, 2, True)])
def test_full_resolution_judge_inputs_and_scope(project, rows, panels, auto):
    beauty = ["beauty.png"]
    if panels == 3:
        sprite(project / "side.png")
        beauty.append("side.png")
    flags = [] if auto else ["--no-judge-auto-extra-images"]
    scope = "physics_and_palette_only"
    loop_tests.replies(loop_tests.SPEC, loop_tests.score(9))
    report = loop_tests.run_loop(
        project, "--silhouette-diff", "--editable-file", "src/hull.py", "--editable-file", "jets.py",
        "--oracle-scope", scope, "--judge-extra-image", "beauty.png", *flags,
        oracle_paths=["ref_oracles/ref.png"] * rows, beauty_paths=beauty,
        max_iters=1, cell_width=180, cell_height=96,
    )
    assert report["status"] == "PASS"
    work = loop_tests.work_dir(project)
    with Image.open(work / "grid_round_1.png") as grid:
        assert grid.width == 12 + 4 * 192
    deconstruct, judge = [loop_tests.flag(c["args"], "-p") for c in loop_tests.calls()]
    assert scope in deconstruct and f"Effective oracle_scope: {scope}" in judge
    assert json.loads((work / "spec.json").read_text())["oracle_scope"] == scope
    assert 'Editable files: ["src/hull.py", "jets.py"]' in judge
    telemetry = json.loads((work / "telemetry_round_1.json").read_text())
    assert len(telemetry["frames"]) == len(beauty)
    assert "Measured candidate telemetry: " + json.dumps(telemetry, separators=(",", ":")) in judge
    expected = [*beauty, "clay.png"] if auto and (rows > 2 or panels >= 3) else ["beauty.png"]
    actual = [line.removeprefix("Additional image: ") for line in judge.splitlines()
              if line.startswith("Additional image: ")]
    assert actual == [str(project / name) for name in expected]


def test_delta_similarity_axis_and_streak():
    delta = {**loop_tests.DELTA, "observation": "Wide nose slot"}
    tracked = lookdev_loop.track_deltas([delta], [])
    other = {**delta, "axis": "materials"}
    different = {**delta, "observation": "Thin rear wings"}
    same = {**delta, "observation": "WIDE nose gap"}  # Two shared tokens out of four.
    tracked = lookdev_loop.track_deltas([other, different, same], tracked)
    assert [item["rounds"] for item in tracked] == [1, 1, 2]
    assert lookdev_loop.track_deltas([same], tracked)[0]["rounds"] == 3
    assert lookdev_loop.same_observation(" X  Y ", "x y")
    assert not lookdev_loop.same_observation("X Y", "z y")
    assert lookdev_loop.track_deltas([delta], lookdev_loop.track_deltas([], tracked))[0]["rounds"] == 1


def test_persistent_handoff_and_empty_edit(project):
    subprocess.run(["git", "init", "-q", project], check=True)
    work = saved_spec(project)
    second = {**loop_tests.DELTA, "observation": "long nose profile", "exact_fix": "Rebuild the nose"}
    loop_tests.replies(loop_tests.score(7), {**loop_tests.score(7.5), "top_deltas": [second]})
    report = loop_tests.run_loop(project, "--edit-cmd", "true", max_iters=2)
    first, last = report["rounds"]
    assert first["empty_edit_diff"] is True
    assert "Round 1 edit_cmd produced an empty git diff" in report["warnings"]
    assert last["persistent_deltas"] == [{**second, "rounds": 2}]
    text = (work / "round_2_handoff.md").read_text()
    assert text.startswith("# Round 2 · judged\n\n## PERSISTENT_DELTA (2 rounds)")
    section = text.partition("round: 2")[0]
    assert all(value in section for value in second.values())
    assert "root cause" in section and "redesign" in section
    assert "WARNING: previous edit_cmd produced an empty git diff" in section


def test_snapshot_excludes_work_and_oracles(project):
    work = saved_spec(project)
    assert lookdev_loop.working_tree_snapshot(project, work) is None
    subprocess.run(["git", "init", "-q", project], check=True)
    before = lookdev_loop.working_tree_snapshot(project, work)
    assert before
    (work / "debug").touch()
    (project / "ref_oracles/debug").touch()
    assert lookdev_loop.working_tree_snapshot(project, work) == before
    (project / "edited.py").touch()
    assert lookdev_loop.working_tree_snapshot(project, work) != before


def test_smoke_failure_before_capture(project):
    work = saved_spec(project)
    report = loop_tests.run_loop(
        project, "--smoke-cmd", "echo smoke >> stages; echo broken >&2; exit 1",
        build_cmd="echo build >> stages", gate_cmd="echo gate >> stages",
        capture_cmd="echo capture >> stages", max_iters=1,
    )
    row, = report["rounds"]
    assert row["status"] == "smoke_failed" and row["stderr"].strip() == "broken"
    assert "broken" in (work / "round_1_handoff.md").read_text()
    assert (project / "stages").read_text().splitlines() == ["build", "gate", "smoke"]
    assert not (work / "grid_round_1.png").exists() and not loop_tests.calls()


def test_batch_skip_passed_and_force_rebake(project):
    done = saved_spec(project, asset_id="done")
    pending = saved_spec(project, asset_id="pending")
    best = {"best_score": 9.4, "best_round": 4, "best_commit": "abcdef"}
    json_file(done / "lookdev_report.json", {"status": "PASS", **best})
    assets = [{"asset_id": "done"}, {"asset_id": "pending", "build_cmd": "touch pending-only"}]
    path = loop_tests.config(project, assets=assets, build_cmd="touch built-{asset_id}", max_iters=1)
    loop_tests.replies(*(loop_tests.score(9) for _ in range(3)))
    proc = cli("lookdev_loop", "--batch-config", path, "--max-parallel", 2)
    report = json.loads(proc.stdout)
    assert report == json.loads((project / "batch_report.json").read_text())
    assert report["max_parallel"] == 2 and report["skip_passed"] is True
    skipped, result = report["results"]
    assert skipped == {"asset_id": "done", "status": "SKIPPED_PASS", **best}
    assert result["asset_id"] == "pending" and result["status"] == "PASS"
    assert (pending / "lookdev_report.json").is_file()
    assert (project / "pending-only").exists() and not (project / "built-done").exists()
    assert len(loop_tests.calls()) == 1

    proc = cli("lookdev_loop", "--config", path, "--no-skip-passed", "--max-parallel", 2)
    report = json.loads(proc.stdout)
    assert report["skip_passed"] is False and report["max_parallel"] == 2
    assert [r["status"] for r in report["results"]] == ["PASS", "PASS"]
    assert (project / "built-done").exists() and len(loop_tests.calls()) == 3


@pytest.mark.parametrize("subdirs", [False, True])
def test_batch_checkpoint_serializes_shared_tree(project, subdirs):
    assets = [{"asset_id": "one"}, {"asset_id": "two"}]
    if subdirs:
        subprocess.run(["git", "init", "-q", project], check=True)
        for asset in assets:
            base = project / asset["asset_id"]
            base.mkdir()
            asset.update(base_dir=base.name, oracle_paths=["../ref_oracles/ref.png"])
    path = loop_tests.config(project, suffix="json", assets=assets, max_iters=1, git_checkpoint=True)
    proc = cli("lookdev_loop", "--config", path, "--max-parallel", 2, "--dry-run")
    assert json.loads(proc.stdout)["max_parallel"] == 1
    assert "WARNING" in proc.stderr and "git_checkpoint" in proc.stderr
    assert not (project / "batch_report.json").exists()
    for asset in assets:
        saved_spec(project / asset.get("base_dir", ""), asset_id=asset["asset_id"])
    proc = cli("lookdev_loop", "--batch-config", path, "--max-parallel", 2, "--smoke-cmd", "exit 1")
    report = json.loads((project / "batch_report.json").read_text())
    assert report == json.loads(proc.stdout) and report["max_parallel"] == 1
    assert [r["status"] for r in report["results"]] == ["MAX_ITERS", "MAX_ITERS"]


def test_batch_validates_all_assets_before_build_and_collects_errors(project):
    assets = [{"asset_id": "first"}, {"asset_id": "second", "video_sampling": "bad"}]
    path = loop_tests.config(project, assets=assets, build_cmd="touch started")
    proc = cli("lookdev_loop", "--batch-config", path, success=False)
    assert "video_sampling" in proc.stderr and not (project / "started").exists()
    assert not loop_tests.calls()

    saved_spec(project, asset_id="first")
    saved_spec(project, asset_id="second")
    assets[0].update(smoke_cmd="exit 1", edit_cmd="exit 2")
    assets[1] = {"asset_id": "second", "capture_cmd": "exit 1"}
    path = loop_tests.config(project, assets=assets, max_iters=2)
    proc = cli("lookdev_loop", "--batch-config", path, success=False)
    report = json.loads(proc.stdout)
    assert proc.returncode == 1 and report["max_parallel"] == 1
    assert [r["status"] for r in report["results"]] == ["EDIT_FAILED", "ERROR"]
    assert report == json.loads((project / "batch_report.json").read_text())


@pytest.mark.parametrize("sampling,frames,adds_images", [
    ("event-log", 1, True), ("uniform", 2, False), ("uniform", 3, True),
])
def test_video_strip_row_count_controls_full_resolution(project, sampling, frames, adds_images):
    data = {"asset_id": "ship", "asset_type": "vfx", "oracle_paths": ["ref_oracles/ref.png"],
            "video_strip": "preview.mp4", "video_sampling": sampling, "video_frames": frames}
    plan = lookdev_loop.normalize_asset_config(data, {}, project)
    files = [project / "beauty.png"]
    assert lookdev_loop.judge_images(plan, {}, files, []) == (files if adds_images else [])


def test_batch_protects_report_before_any_build(project):
    config = loop_tests.config(project, assets=[{"asset_id": "ship"}], build_cmd="touch started")
    protected = project / "ref_oracles" / "ref.png"
    before = protected.read_bytes()
    (project / "batch_report.json").symlink_to(protected)
    proc = cli("lookdev_loop", "--batch-config", config, success=False)
    assert "ref_oracles" in proc.stderr and protected.read_bytes() == before
    assert not loop_tests.calls() and not (project / "started").exists()
