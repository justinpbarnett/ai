"""Unit tests for Lookdev v4 upgrades: --locked-renderer and inspect_assembly.py."""

from __future__ import annotations

import json
import struct
import subprocess
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS))

import inspect_assembly as ia  # noqa: E402
import lookdev_loop as loop  # noqa: E402
import opus_judge as oj  # noqa: E402


def _make_box(cx: float, cy: float, cz: float, sx: float, sy: float, sz: float, invert: bool = False):
    hx, hy, hz = sx * 0.5, sy * 0.5, sz * 0.5
    verts = [
        (cx - hx, cy - hy, cz - hz),
        (cx + hx, cy - hy, cz - hz),
        (cx + hx, cy + hy, cz - hz),
        (cx - hx, cy + hy, cz - hz),
        (cx - hx, cy - hy, cz + hz),
        (cx + hx, cy - hy, cz + hz),
        (cx + hx, cy + hy, cz + hz),
        (cx - hx, cy + hy, cz + hz),
    ]
    faces = [
        (0, 2, 1), (0, 3, 2),  # -Z
        (4, 5, 6), (4, 6, 7),  # +Z
        (0, 1, 5), (0, 5, 4),  # -Y
        (2, 3, 7), (2, 7, 6),  # +Y
        (0, 4, 7), (0, 7, 3),  # -X
        (1, 2, 6), (1, 6, 5),  # +X
    ]
    if invert:
        faces = [(a, c, b) for a, b, c in faces]
    return verts, faces


def _write_simple_glb(path: Path, verts: list[tuple[float, float, float]], faces: list[tuple[int, int, int]]) -> None:
    pos_bytes = b"".join(struct.pack("<3f", *v) for v in verts)
    idx_bytes = b"".join(struct.pack("<3H", *f) for f in faces)
    while len(idx_bytes) % 4:
        idx_bytes += b"\x00"
    bin_blob = pos_bytes + idx_bytes
    mins = [min(v[i] for v in verts) for i in range(3)]
    maxs = [max(v[i] for v in verts) for i in range(3)]
    doc = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "mode": 4}]}],
        "buffers": [{"byteLength": len(bin_blob)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes)},
            {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(faces) * 6},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": len(verts), "type": "VEC3", "min": mins, "max": maxs},
            {"bufferView": 1, "componentType": 5123, "count": len(faces) * 3, "type": "SCALAR"},
        ],
    }
    json_bytes = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4:
        json_bytes += b" "
    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_blob)
    glb = (
        struct.pack("<4sII", b"glTF", 2, total_len)
        + struct.pack("<I4s", len(json_bytes), b"JSON")
        + json_bytes
        + struct.pack("<I4s", len(bin_blob), b"BIN\0")
        + bin_blob
    )
    path.write_bytes(glb)


def test_opus_judge_locked_renderer_prompt():
    spec = {"summary": "test ship", "oracle_scope": "full_match"}
    args_off = type("A", (), {"asset_type": "model", "target_score": 8.5, "min_axis": 8.0, "prev_judge": None, "locked_renderer": False, "editable_files": ["build.py"], "editable_file": [], "oracle_scope": None, "candidate_telemetry": None})()
    args_on = type("A", (), {"asset_type": "model", "target_score": 8.5, "min_axis": 8.0, "prev_judge": None, "locked_renderer": True, "editable_files": ["build.py"], "editable_file": [], "oracle_scope": None, "candidate_telemetry": None})()
    p_off = oj.judging_prompt(args_off, [Path("/tmp/grid.png")], spec)
    p_on = oj.judging_prompt(args_on, [Path("/tmp/grid.png")], spec)
    assert "LOCKED RENDERER:" not in p_off
    assert "LOCKED RENDERER:" in p_on
    assert "Never deduct axis scores" in p_on


def test_lookdev_loop_accepts_locked_renderer_flag():
    parser = loop.build_parser()
    ns = parser.parse_args(["--locked-renderer"])
    assert ns.locked_renderer is True
    assert "locked_renderer" in loop.DEFAULTS
    assert loop.DEFAULTS["locked_renderer"] is False


def test_inspect_assembly_self_test_and_cli(tmp_path: Path):
    res = ia.run_self_test()
    assert res["self_test"] == "pass"
    assert len(res["cases"]) == 4

    # 1. Clean single watertight box -> PASS
    v1, f1 = _make_box(0, 0, 0, 2.0, 2.0, 2.0)
    clean_glb = tmp_path / "clean.glb"
    _write_simple_glb(clean_glb, v1, f1)
    out_clean = tmp_path / "clean.json"
    cp = subprocess.run(
        [sys.executable, str(SCRIPTS / "inspect_assembly.py"), "--glb", str(clean_glb), "--out", str(out_clean)],
        capture_output=True, text=True, check=False,
    )
    assert cp.returncode == 0, cp.stderr
    data = json.loads(out_clean.read_text())
    assert data["pass"] is True
    assert data["lods"]["lod0"]["contact_groups"] == 1
    assert data["lods"]["lod0"]["inverted_closed_shells"] == 0
    assert data["lods"]["lod0"]["coplanar_pairs"] == 0

    # 2. Detached floating shell -> FAIL (contact_groups == 2)
    v2, f2 = _make_box(10.0, 0, 0, 1.0, 1.0, 1.0)
    off = len(v1)
    det_glb = tmp_path / "detached.glb"
    _write_simple_glb(det_glb, v1 + v2, f1 + [(a + off, b + off, c + off) for a, b, c in f2])
    cp2 = subprocess.run(
        [sys.executable, str(SCRIPTS / "inspect_assembly.py"), "--glb", str(det_glb)],
        capture_output=True, text=True, check=False,
    )
    assert cp2.returncode == 1
    d2 = json.loads(cp2.stdout)
    assert d2["lods"]["lod0"]["contact_groups"] == 2

    # 3. Inverted normal closed shell -> FAIL
    vi, fi = _make_box(0, 0, 0, 2.0, 2.0, 2.0, invert=True)
    inv_glb = tmp_path / "inverted.glb"
    _write_simple_glb(inv_glb, vi, fi)
    cp3 = subprocess.run(
        [sys.executable, str(SCRIPTS / "inspect_assembly.py"), "--glb", str(inv_glb)],
        capture_output=True, text=True, check=False,
    )
    assert cp3.returncode == 1
    d3 = json.loads(cp3.stdout)
    assert d3["lods"]["lod0"]["inverted_closed_shells"] == 1

    # 4. Coplanar Z-fighting overlap between two distinct overlapping shells -> FAIL
    va, fa = _make_box(0.0, 0.0, 0.0, 2.0, 2.0, 2.0)
    vb, fb = _make_box(0.5, 0.0, 0.0, 2.0, 2.0, 2.0)
    off2 = len(va)
    zf_glb = tmp_path / "zfight.glb"
    _write_simple_glb(zf_glb, va + vb, fa + [(a + off2, b + off2, c + off2) for a, b, c in fb])
    cp4 = subprocess.run(
        [sys.executable, str(SCRIPTS / "inspect_assembly.py"), "--glb", str(zf_glb)],
        capture_output=True, text=True, check=False,
    )
    assert cp4.returncode == 1
    d4 = json.loads(cp4.stdout)
    assert d4["lods"]["lod0"]["coplanar_pairs"] > 0
