"""Exercise the public lookdev commands from outside their scripts directory."""

import argparse
import ast
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from PIL import Image

SKILL = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import deconstruct_oracle  # noqa: E402
import lookdev_loop  # noqa: E402
import opus_judge  # noqa: E402
from lookdev_common import (  # noqa: E402
    HANDOFF_MAX_BYTES,
    RUBRICS,
    assert_finite_score,
    assert_sha256_hex,
    compute_weighted_score,
    is_sha256_hex,
    judge_json_schema,
    sha256_files,
    truncate_utf8_bytes,
    validate_schema,
    validate_spec_receipt,
)

SPEC = {
    "asset_type": "model",
    "summary": "Three swept fins",
    "silhouette_notes": "Tapered nose",
    "structural_components": [
        {"name": "fin", "proportion": "1/3", "placement": "rear", "construction": "extrude"}
    ],
    "materials": [
        {"name": "steel", "albedo_hex": "#777777", "roughness": 0.4, "metallic": 1, "notes": "worn"}
    ],
    "lighting_and_color": "Cool light",
    "motion_notes": [],
    "acceptance_checks": ["Check fin spacing"],
    "cross_view_topology": {
        "views_observed": ["side", "top"],
        "split_planes": [],
        "slots_and_enclosures": [],
        "aft_enclosures": "",
        "conflicts_resolved": [],
    },
}
DELTA = {"axis": "silhouette_proportions", "observation": "Long nose", "exact_fix": "Shorten by 5%"}
SECRETS = ("CLAUDECODE", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY")
FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

base = Path(__file__).resolve().parent
log = base / "calls.jsonl"
index = len(log.read_text().splitlines()) if log.exists() else 0
env = {k: os.environ.get(k) for k in ("CLAUDECODE", "ANTHROPIC_API_KEY")}
with log.open("a") as stream:
    print(json.dumps({"args": sys.argv[1:], "env": env}), file=stream)
reply = json.loads((base / "replies.json").read_text())[index]
print(reply if isinstance(reply, str) else json.dumps(reply))
"""


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cli(name, *args, success=True):
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / f"{name}.py"), *map(str, args)],
        text=True,
        capture_output=True,
        timeout=45,
    )
    assert (proc.returncode == 0) == success, (proc.returncode, proc.stdout, proc.stderr)
    return proc


def replies(*payloads):
    Path("bin/replies.json").write_text(json.dumps(payloads))


def calls():
    log = Path("bin/calls.jsonl")
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def flag(args, name):
    return args[args.index(name) + 1]


def assert_read_only(call):
    args = call["args"]
    assert call["env"] == {"CLAUDECODE": None, "ANTHROPIC_API_KEY": None}
    assert "-p" in args
    for name, value in (
        ("--output-format", "json"),
        ("--tools", "Read"),
        ("--allowedTools", "Read"),
        ("--permission-mode", "dontAsk"),
    ):
        assert args.count(name) == 1 and flag(args, name) == value
    assert {"--no-session-persistence", "--strict-mcp-config"} <= set(args)
    assert json.loads(flag(args, "--mcp-config")) == {"mcpServers": {}}


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    binary = tmp_path / "bin" / "claude"
    binary.parent.mkdir()
    binary.write_text(FAKE_CLAUDE)
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(binary.parent) + os.pathsep + os.environ["PATH"])
    for key in SECRETS:
        monkeypatch.setenv(key, "test-value")
    replies()
    root = tmp_path / "ship project"
    (root / "ref_oracles").mkdir(parents=True)
    for path, color in (
        ("ref_oracles/ref.png", "red"),
        ("beauty.png", "blue"),
        ("clay.png", "white"),
    ):
        Image.new("RGB", (96, 64), color).save(root / path)
    (root / "spec.json").write_text(json.dumps(SPEC))
    return root


@pytest.fixture
def video(project):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg unavailable")
    path = project / "clip.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "color=c=lime:s=96x64:r=12:d=1",
            "-c:v",
            "mpeg4",
            str(path),
        ],
        check=True,
    )
    return path


def test_sha256_hex():
    valid = "0123456789abcdef" * 4
    assert is_sha256_hex(valid) and assert_sha256_hex(valid) == valid
    for bad in (valid.upper(), valid[:-1], "g" * 64, valid + "\n", None, 42, valid.encode()):
        assert not is_sha256_hex(bad)
        with pytest.raises(ValueError, match="grid_sha256"):
            assert_sha256_hex(bad, "grid_sha256")


def test_finite_scores():
    for value in (0, 8.8, 10):
        result = assert_finite_score(value)
        assert isinstance(result, float) and result == value
    for bad in (True, "8", None, float("nan"), float("inf"), -float("inf"), -0.1, 11):
        with pytest.raises(ValueError, match="score"):
            assert_finite_score(bad)
        with pytest.raises(ValueError, match="silhouette_proportions"):
            compute_weighted_score("model", score(bad)["axes"])


def test_schema_constraints():
    schema = judge_json_schema("model")
    validate_schema(score(8), schema, "judge")
    missing = score(8)
    del missing["spec_conflicts"]
    with pytest.raises(ValueError, match="missing required fields: spec_conflicts"):
        validate_schema(missing, schema, "judge")
    for bad in (
        {"pass": 1}, {"top_deltas": [DELTA] * 4}, {"top_deltas": [{**DELTA, "axis": "other"}]},
        {"overall": True}, {"overall": float("nan")}, {"overall": -1}, {"overall": 11},
    ):
        with pytest.raises(ValueError, match="judge"):
            validate_schema({**score(8), **bad}, schema, "judge")
    with pytest.raises(ValueError, match="number"):
        validate_schema(float("inf"), {"type": "number"}, "unbounded")


def test_truncate_utf8_bytes():
    data = "船é".encode() * 5000
    marker = b"\n[truncated]\n"
    assert HANDOFF_MAX_BYTES == 16_384
    assert truncate_utf8_bytes(data, len(data)) == data
    for limit in (*range(32), HANDOFF_MAX_BYTES):
        result = truncate_utf8_bytes(data, limit)
        assert len(result) <= limit
        prefix = data[:max(0, limit - len(marker))].decode(errors="ignore")
        assert result.decode() == prefix + marker[:limit].decode()


@pytest.fixture
def receipt(project):
    oracle = project / "ref_oracles/ref.png"
    return {
        **SPEC,
        "oracle_files": [{"path": str(oracle), "kind": "image", "sha256": digest(oracle)}],
        "oracle_digest": sha256_files([oracle]),
        "keyframe_paths": ["frame.png"],
    }


def test_spec_receipt(receipt):
    assert validate_spec_receipt(SPEC) is SPEC
    assert validate_spec_receipt(receipt, "model") is receipt
    with pytest.raises(ValueError, match="asset_type"):
        validate_spec_receipt(receipt, "shader")
    for key in ("oracle_files", "oracle_digest"):
        incomplete = receipt.copy()
        del incomplete[key]
        with pytest.raises(ValueError, match="oracle_files and oracle_digest"):
            validate_spec_receipt(incomplete)


def test_invalid_spec_fields(receipt):
    material = {**SPEC["materials"][0], "albedo_hex": "#12345G"}
    for bad in (
        {"extra": 1}, {"summary": " "}, {"materials": [material]},
        {"oracle_files": []}, {"oracle_files": [None]}, {"oracle_digest": "0" * 64},
        {"oracle_digest": "A" * 64}, {"oracle_digest": "abc"},
        {"keyframe_paths": "frame.png"}, {"keyframe_paths": [" "]}, {"keyframe_paths": [1]},
    ):
        with pytest.raises(ValueError):
            validate_spec_receipt({**receipt, **bad})


def test_invalid_oracle_records(receipt):
    for bad in (
        {"extra": 1}, {"kind": "audio"}, {"path": ""}, {"sha256": "A" * 64}, {"sha256": "abc"},
    ):
        record = {**receipt["oracle_files"][0], **bad}
        with pytest.raises(ValueError, match=r"oracle_files\[0\]"):
            validate_spec_receipt({**receipt, "oracle_files": [record]})


def test_grid_geometry_and_headers(project):
    output = project / "grid.png"
    cli(
        "compose_grid",
        "--oracle",
        project / "ref_oracles/ref.png",
        "--beauty",
        project / "beauty.png",
        "--clay",
        project / "clay.png",
        "--cell-width",
        256,
        "--cell-height",
        128,
        "--out",
        output,
    )
    with Image.open(output) as image:
        assert (image.format, image.mode) == ("PNG", "RGB")
        assert image.size == (3 * 256 + 4 * 12, 128 + 40 + 3 * 12)
        assert image.getpixel((0, 0)) == (11, 13, 16)
        for index, rgb in enumerate(((255, 0, 0), (0, 0, 255), (255, 255, 255))):
            x = 12 + index * (256 + 12)
            header = image.crop((x, 12, x + 256, 52)).convert("L")
            assert sum(header.histogram()[200:]) > 15
            assert image.getpixel((x + 128, 128)) == rgb


def test_video_strip(project, video):
    output = project / "strip.png"
    cli(
        "compose_grid",
        "--oracle",
        project / "ref_oracles/ref.png",
        "--video-strip",
        video,
        "--frames",
        3,
        "--cell-width",
        144,
        "--cell-height",
        96,
        "--out",
        output,
    )
    with Image.open(output) as image:
        assert image.size == (2 * 144 + 36, 64 + 3 * 108)
        for index in range(3):
            r, g, b = image.getpixel((240, 112 + index * 108))
            assert g > 200 and r < 30 and b < 30


def deconstruct(project, oracle, success=True):
    out = project / "output.json"
    cli(
        "deconstruct_oracle",
        "--oracle",
        oracle,
        "--asset-type",
        "model",
        "--frames",
        3,
        "--out",
        out,
        success=success,
    )
    if success:
        return json.loads(out.read_text())
    assert not out.exists()


def test_spec_receipts_and_claude_permissions(project):
    oracle = project / "ref_oracles/ref.png"
    replies({"structured_output": SPEC}, SPEC)
    spec = deconstruct(project, oracle)
    assert spec["summary"] == SPEC["summary"]
    assert spec["oracle_digest"] == sha256_files([oracle])
    assert spec["oracle_files"][0]["sha256"] == digest(oracle)
    assert spec["oracle_digest"] == deconstruct(project, oracle)["oracle_digest"]
    assert len(calls()) == 2
    for call in calls():
        assert_read_only(call)
        assert str(oracle) in flag(call["args"], "-p")


def test_deconstruct_checks_receipt_before_write(project, monkeypatch):
    out = project / "output.json"
    oracle = project / "ref_oracles/ref.png"
    monkeypatch.setattr(sys, "argv", [
        "deconstruct_oracle", "--oracle", str(oracle), "--asset-type", "model", "--out", str(out),
    ])
    monkeypatch.setattr(deconstruct_oracle, "digest_file_pairs", lambda pairs: "0" * 64)
    replies(SPEC)
    with pytest.raises(ValueError, match="oracle_digest"):
        deconstruct_oracle.main()
    assert not out.exists()


def test_video_oracle_sends_pngs(project, video):
    replies(SPEC)
    spec = deconstruct(project, video)
    prompt = flag(calls()[0]["args"], "-p")
    assert len(set(spec["keyframe_paths"])) == 3
    for path in spec["keyframe_paths"]:
        assert path.endswith(".png") and path in prompt
        with Image.open(path) as frame:
            assert frame.size == (96, 64)


def test_rejects_incomplete_spec(project):
    replies({"summary": "incomplete"}, {"summary": "still incomplete"})
    deconstruct(project, project / "ref_oracles/ref.png", success=False)
    assert len(calls()) == 2


@pytest.mark.parametrize("name", ["compose_grid", "deconstruct_oracle", "opus_judge"])
def test_output_boundary(project, name):
    oracle = project / "ref_oracles/ref.png"
    args = {
        "compose_grid": ["--oracle", oracle, "--beauty", project / "beauty.png"],
        "deconstruct_oracle": ["--oracle", oracle, "--asset-type", "model"],
        "opus_judge": [
            "--grid",
            project / "beauty.png",
            "--spec",
            project / "spec.json",
            "--asset-type",
            "model",
        ],
    }
    output = oracle.parent / ("bad.png" if name == "compose_grid" else "bad.json")
    result = cli(name, *args[name], "--out", output, success=False)
    assert "ref_oracles" in result.stderr
    assert not output.exists() and not calls()


def score(value, asset="model"):
    return {
        "axes": {axis["key"]: value for axis in RUBRICS[asset]["axes"]},
        "overall": 0.1,
        "pass": False,
        "notes": "scored",
        "top_deltas": [DELTA],
        "clay_findings": ["Check fins"],
        "spec_conflicts": [],
    }


def judge(project, *args, success=True, asset="model"):
    out = project / "judge.json"
    proc = cli(
        "opus_judge",
        "--grid",
        project / "beauty.png",
        "--spec",
        project / "spec.json",
        "--asset-type",
        asset,
        "--out",
        out,
        *args,
        success=success,
    )
    if not success:
        assert not out.exists()
        return
    data = json.loads(proc.stdout)
    if "--dry-run" in args:
        assert not out.exists()
    else:
        assert data == json.loads(out.read_text())
    return data


@pytest.mark.parametrize("wrapper", ["structured_output", "result"])
def test_local_scoring_and_wrappers(project, wrapper):
    payload = score(9)
    payload["axes"]["silhouette_proportions"] = 10
    payload["top_deltas"] *= 4
    fenced = "```json\n" + json.dumps(payload) + "\n```"
    replies({"type": "result", wrapper: payload if wrapper == "structured_output" else fenced})
    result = judge(project)
    assert result["raw_llm_overall"] == 0.1
    assert result["overall"] == 9.3 and result["pass"] is True
    assert result["min_axis_score"] == 9
    assert result["top_deltas"] == [DELTA] * 3
    assert result["grid_sha256"] == digest(project / "beauty.png")
    assert result["spec_sha256"] == digest(project / "spec.json")
    assert_read_only(calls()[0])


@pytest.mark.parametrize(
    "values,overall,passed",
    [
        ([9.5, 9.5, 9.25, 7.5], 9.0375, False),
        ([10, 9, 9, 7.5], 9.0, False),
        ([8, 8, 8, 8], 8.0, False),
        ([9, 9, 9, 8], 8.8, True),
    ],
)
def test_both_thresholds(project, values, overall, passed):
    payload = score(10)
    payload["pass"] = True
    payload["axes"] = dict(zip(payload["axes"], values, strict=True))
    replies(payload)
    result = judge(project)
    assert result["overall"] == overall
    assert result["min_axis_score"] == min(values)
    assert result["pass"] is passed


@pytest.mark.parametrize("asset", ["shader", "vfx"])
def test_selected_rubric_and_rounded_values(project, asset):
    (project / "spec.json").write_text(json.dumps({**SPEC, "asset_type": asset}))
    replies({**score(8.123456, asset), "top_deltas": []})
    result = judge(project, "--target-score", 8.1, "--min-axis", 8.1, asset=asset)
    assert result["asset_type"] == asset and result["pass"] is True
    assert result["axes"] == {a["key"]: 8.1235 for a in RUBRICS[asset]["axes"]}
    assert result["overall"] == result["min_axis_score"] == 8.1235


@pytest.mark.parametrize(
    "bad",
    [
        "not JSON",
        {"axes": {}},
        {"top_deltas": "none"},
        {"top_deltas": [None]},
        {"top_deltas": [{**DELTA, "exact_fix": " "}]},
        {"clay_findings": [1]},
        {"notes": []},
    ],
)
def test_judge_retry(project, bad):
    replies(bad if isinstance(bad, str) else {**score(9), **bad}, score(8.5))
    assert judge(project)["overall"] == 8.5
    assert len(calls()) == 2


def test_retry_exhausted(project):
    replies("broken", "broken again", score(10))
    judge(project, success=False)
    assert len(calls()) == 2


@pytest.mark.parametrize("flag_name,value", [("--target-score", 11), ("--min-axis", -1)])
def test_invalid_judge_threshold(project, flag_name, value):
    judge(project, flag_name, value, "--dry-run", success=False)
    assert not calls()


def test_judge_rejects_invalid_receipt(project, receipt):
    receipt["oracle_digest"] = "0" * 64
    (project / "spec.json").write_text(json.dumps(receipt))
    judge(project, "--dry-run", success=False)
    assert not calls()


@pytest.mark.parametrize("label", ["grid_sha256", "spec_sha256"])
def test_judge_checks_hashes_before_opus(project, monkeypatch, label):
    grid, spec, out = project / "beauty.png", project / "spec.json", project / "judge.json"
    monkeypatch.setattr(sys, "argv", [
        "opus_judge", "--grid", str(grid), "--spec", str(spec), "--asset-type", "model",
        "--out", str(out),
    ])
    bad_path = grid if label == "grid_sha256" else spec
    monkeypatch.setattr(opus_judge, "sha256_file", lambda p: "bad" if p == bad_path else digest(p))
    with pytest.raises(ValueError, match=label):
        opus_judge.judge(opus_judge.arguments())
    assert not out.exists() and not calls()


def test_judge_dry_run(project):
    previous = project / "prev.json"
    previous.write_text(json.dumps(score(7.1)))
    extra = project / "ref_oracles/ref.png"
    plan = judge(project, "--dry-run", "--extra-images", extra, "--prev-judge", previous)
    assert plan["dry_run"] is True and not calls()
    assert plan["spec_sha256"] == digest(project / "spec.json")
    assert plan["grid_sha256"] == digest(project / "beauty.png")
    cmd = plan["command"]
    prompt = flag(cmd, "-p")
    for item in (
        str(extra),
        str(project / "beauty.png"),
        "Read",
        "7.1",
        DELTA["exact_fix"],
        SPEC["summary"],
        "Tapered nose",
        "extrude",
        "steel",
        "Check fin spacing",
    ):
        assert item in prompt
    assert {cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--add-dir"} == {
        str(project),
        str(extra.parent),
    }
    judge(project, "--dry-run", "--extra-images", "missing.png", success=False)
    assert not calls()


def config(project, *, suffix="yaml", **options):
    cfg = {
        "asset_type": "model",
        "asset_id": "ship",
        "oracle_paths": ["ref_oracles/ref.png"],
        "beauty_paths": ["beauty.png"],
        "clay_glob": "clay*.png",
        **options,
    }
    path = project / f"loop.{suffix}"
    path.write_text(json.dumps(cfg) if suffix == "json" else yaml.safe_dump(cfg))
    return path


def work_dir(project):
    return project / ".lookdev/ship"


def run_loop(project, *args, **options):
    proc = cli("lookdev_loop", "--config", config(project, **options), *args)
    work = work_dir(project)
    report = json.loads((work / "lookdev_report.json").read_text())
    assert json.loads(proc.stdout)["status"] == report["status"]
    assert report["status"] in (work / "lookdev_report.md").read_text()
    return report


def test_default_cell_size_and_propagation(project):
    grid = project / "grid.png"
    cli("compose_grid", "--oracle", project / "ref_oracles/ref.png",
        "--beauty", project / "beauty.png", "--out", grid)
    with Image.open(grid) as image:
        assert image.size == (2 * 1024 + 3 * 12, 768 + 40 + 3 * 12)

    replies(SPEC, score(9), score(9))
    for args, width, height in (
        ((), 320, 240),
        (("--cell-width", 400, "--cell-height", 300), 400, 300),
    ):
        run_loop(project, *args, cell_width=320, cell_height=240, max_iters=1)
        with Image.open(work_dir(project) / "grid_round_1.png") as image:
            assert image.size == (3 * width + 4 * 12, height + 40 + 3 * 12)


def test_extra_image_flag_and_loop_wiring(project):
    ref = project / "ref_oracles/ref.png"
    detail = project / "details/view-1.png"
    detail.parent.mkdir()
    shutil.copy(project / "beauty.png", detail)

    def check_images(args):
        prompt = flag(args, "-p")
        assert "Inspect every full-resolution extra image below alongside the comparison grid" in prompt
        dirs = {args[i + 1] for i, arg in enumerate(args) if arg == "--add-dir"}
        for image in (ref, detail):
            assert str(image) in prompt and str(image.parent) in dirs

    plan = judge(project, "--dry-run", "--extra-image", ref, "--extra-image", detail)
    check_images(plan["command"])
    judge(project, "--extra-image", "missing.png", success=False)
    assert not calls()

    images = ["ref_oracles/ref.png", "details/view-{round}.png"]
    replies(SPEC, score(9), score(9))
    run_loop(project, judge_extra_images=images, max_iters=1)
    check_images(calls()[-1]["args"])
    run_loop(project, "--judge-extra-image", images[0], "--judge-extra-image", images[1],
             judge_extra_images=["missing.png"], max_iters=1)
    check_images(calls()[-1]["args"])
    before = calls()
    path = config(project, judge_extra_images=["missing-{round}.png"], max_iters=1)
    proc = cli("lookdev_loop", "--config", path, success=False)
    assert "missing-1.png" in proc.stderr and "Traceback" not in proc.stderr
    assert calls() == before


def test_prompt_guards_blueprint_and_spec_conflict(project):
    ref = project / "ref_oracles/ref.png"
    context = "Keep the origin at the nose"
    proc = cli("deconstruct_oracle", "--dry-run", "--oracle", ref, "--asset-type", "model",
               "--context", context, "--out", project / "output.json")
    for prompt in (deconstruct_oracle.build_prompt("model", [ref], context),
                   flag(json.loads(proc.stdout)["command"], "-p")):
        prompt = " ".join(prompt.split())
        assert context in prompt
        assert "Measure proportions only on solid object geometry" in prompt
        assert "Ignore outer blueprint dimension arrows, callouts, borders, and whitespace margins" in prompt
        assert "Preserve coordinate-system and anchor constraints from the project context" in prompt

    args = argparse.Namespace(asset_type="model", target_score=8.8, min_axis=8, prev_judge=None)
    for prompt in (opus_judge.judging_prompt(args, [project / "beauty.png"], SPEC),
                   flag(judge(project, "--dry-run")["command"], "-p")):
        assert ("If a numeric ratio in the text spec conflicts with the oracle image, "
                "prioritize a direct visual match to the oracle over matching that ratio") in prompt
    assert not calls()


def assert_receipts(project, report):
    work = work_dir(project)
    best = report["best_round"]
    receipts = report["receipts"]
    assert receipts["oracle_sha256"] == sha256_files([project / "ref_oracles/ref.png"])
    assert receipts["spec_sha256"] == digest(work / "spec.json")
    assert receipts["best_grid_sha256"] == digest(work / f"grid_round_{best}.png")
    assert receipts["best_judge_sha256"] == digest(work / f"judge_round_{best}.json")
    assert receipts["best_commit"] == report["best_commit"]
    summary = (work / "lookdev_report.md").read_text()
    assert f"grid_round_{best}.png" in summary and f"judge_round_{best}.json" in summary
    assert "silhouette_proportions" in summary


@pytest.mark.parametrize("stage", ["gate", "build"])
def test_prejudge_failure_and_stderr_limit(project, stage):
    work = work_dir(project)
    work.mkdir(parents=True)
    shutil.copyfile(project / "spec.json", work / "spec.json")
    code = "import sys; print('é' * 45000 + ' keep this tail', file=sys.stderr); sys.exit(1)"
    failure = shlex.join([sys.executable, "-c", code])
    report = run_loop(
        project,
        max_iters=2,
        capture_cmd="touch captured",
        astra_brief_cmd="cat {handoff} >> edits",
        **{stage + "_cmd": failure},
    )
    assert report["status"] == "MAX_ITERS" and report["best_score"] is None
    assert not calls() and not (project / "captured").exists()
    assert (project / "edits").read_text().count("keep this tail") == 1
    for rnd, row in enumerate(report["rounds"], 1):
        assert row["status"] == stage + "_failed"
        assert "keep this tail" in row["stderr"]
        handoff = (work / f"round_{rnd}_handoff.md").read_bytes()
        assert len(handoff) <= 16384
        assert "keep this tail" in handoff.decode() and b"[truncated]" in handoff


def test_pass_and_edit_environment(project):
    replies(SPEC, score(7), score(9))
    code = (
        "import json,os,sys; "
        f"json.dump([sys.argv[1:], [os.getenv(k) for k in {SECRETS!r}]], open('edited.json','w'))"
    )
    edit = (
        shlex.join([sys.executable, "-c", code])
        + " {round} {work_dir} {spec} {grid} {judge} {asset_id} {handoff}"
    )
    report = run_loop(
        project,
        "--max-iters",
        5,
        suffix="json",
        max_iters=1,
        edit_cmd=edit,
        astra_brief_cmd="exit 1",
        capture_cmd="cp beauty.png candidate-{round}.png",
        beauty_paths=[],
        beauty_glob="candidate-*.png",
    )
    work = work_dir(project)
    assert report["status"] == "PASS" and len(report["rounds"]) == 2
    assert report["best_round"] == 2 and report["best_score"] == 9
    assert len(calls()) == 3
    assert DELTA["exact_fix"] in flag(calls()[-1]["args"], "-p")
    argv, env = json.loads((project / "edited.json").read_text())
    assert env == [None] * 4
    assert argv == list(
        map(
            str,
            [
                1,
                work,
                work / "spec.json",
                work / "grid_round_1.png",
                work / "judge_round_1.json",
                "ship",
                work / "round_1_handoff.md",
            ],
        )
    )
    handoff = (work / "round_1_handoff.md").read_text()
    for text in (SPEC["summary"], DELTA["exact_fix"], "Check fins", "axes", "judge_round_1.json"):
        assert text in handoff
    assert not (work / "round_2_handoff.md").exists()
    assert_receipts(project, report)


def test_plateau_and_multibyte_handoff(project):
    replies(SPEC, {**score(7), "clay_findings": ["船" * 20000]}, score(7.1), score(7.15))
    report = run_loop(project)
    assert report["status"] == "PLATEAU"
    assert [r["low_gain_streak"] for r in report["rounds"]] == [0, 1, 2]
    assert report["best_round"] == 3 and report["best_score"] == 7.15
    handoff = (work_dir(project) / "round_1_handoff.md").read_bytes()
    assert len(handoff) <= 16384 and handoff.decode().strip().endswith("[truncated]")
    assert_receipts(project, report)


def test_streak_resets_and_pass_precedes_plateau(project):
    replies(SPEC, *(score(value) for value in (8.2, 8.3, 8.6, 8.7, 8.8)))
    report = run_loop(project)
    assert report["status"] == "PASS"
    assert [r["low_gain_streak"] for r in report["rounds"]] == [0, 1, 0, 1, 2]


@pytest.fixture
def repo_git(project):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=project, text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Lookdev Test")
    git("config", "user.email", "lookdev@example.invalid")
    git("config", "commit.gpgsign", "false")
    candidate = project / "asset.txt"
    candidate.write_text("base")
    git("add", "asset.txt")
    git("commit", "-qm", "baseline")
    return git


def test_subdir_config_git_checkpoint(project, repo_git):
    baseline = repo_git("rev-parse", "HEAD")
    path = project / "subdir/lookdev.yaml"
    path.parent.mkdir()
    config(project, max_iters=1, build_cmd="echo round-{round} > asset.txt").rename(path)
    replies(SPEC, score(8.2))
    proc = cli("lookdev_loop", "--config", path, "--git-checkpoint")
    assert json.loads(proc.stdout)["best_commit"] == repo_git("rev-parse", "HEAD") != baseline
    assert repo_git("show", "HEAD:asset.txt") == "round-1"
    assert not any("ref_oracles/" in p or ".lookdev/" in p for p in repo_git("ls-files").splitlines())


def test_explicit_base_dir_outside_git(project):
    path = project / "subdir/lookdev.yaml"
    path.parent.mkdir()
    config(project, base_dir="..").rename(path)
    for args in ((), ("--base-dir", project.name)):
        plan = json.loads(cli("lookdev_loop", "--config", path, "--dry-run", *args).stdout)
        assert plan["base_dir"] == str(project)
        assert plan["oracle_paths"] == [str(project / "ref_oracles/ref.png")]
        assert plan["work_dir"] == str(work_dir(project))
    for blank in ("", "  "):
        proc = cli("lookdev_loop", "--config", path, "--dry-run", "--base-dir", blank, success=False)
        assert proc.returncode == 2
        assert "Expected a non-empty string for base_dir" in proc.stderr


def test_edit_cmd_failure_writes_report_and_rolls_back(project, repo_git):
    baseline = repo_git("rev-parse", "HEAD")
    replies(SPEC, score(8.2))
    path = config(
        project, max_iters=2, build_cmd="echo round-{round} > asset.txt",
        edit_cmd="echo broken-edit > asset.txt; echo timeout boom >&2; exit 124",
    )
    proc = cli("lookdev_loop", "--config", path, "--git-checkpoint", success=False)
    work = work_dir(project)
    report = json.loads((work / "lookdev_report.json").read_text())
    markdown = (work / "lookdev_report.md").read_text()
    assert "EDIT_FAILED" in markdown and "Round 1 scored 8.2" in markdown
    for result in (json.loads(proc.stdout), report):
        assert result["status"] == result["stop_reason"] == "EDIT_FAILED"
        assert result["best_round"] == 1 and result["best_score"] == 8.2
        assert result["best_commit"] == repo_git("rev-parse", "HEAD") != baseline
    row, = report["rounds"]
    assert row["edit_failed"] is True and row["edit_returncode"] == 124
    assert "timeout boom" in row["edit_stderr"]
    assert report["rolled_back_at_exit"] is True
    assert (project / "asset.txt").read_text().strip() == "round-1"


def test_git_rollback_and_checkpoint_exclusions(project, repo_git):
    git = repo_git
    candidate = project / "asset.txt"
    baseline = git("rev-parse", "HEAD")
    (project / "nested/ref_oracles").mkdir(parents=True)
    (project / "nested/ref_oracles/secret.txt").write_text("reference")
    replies(SPEC, score(8.3), score(8.1))
    report = run_loop(
        project, "--git-checkpoint", max_iters=2, build_cmd="echo round-{round} > asset.txt"
    )
    best = report["best_commit"]
    assert report["status"] == "MAX_ITERS" and report["best_round"] == 1
    assert report["baseline_commit"] == baseline != best == git("rev-parse", "HEAD")
    assert report["rolled_back_at_exit"] and report["warnings"]
    assert report["rounds"][1]["rolled_back"] is True
    assert report["rounds"][1]["rollback_to"] == best
    assert candidate.read_text().strip() == git("show", "HEAD:asset.txt") == "round-1"
    tracked = git("ls-files").splitlines()
    assert not any("ref_oracles/" in p or p.startswith(".lookdev/") for p in tracked)
    assert_receipts(project, report)


@pytest.mark.parametrize(
    "label,bad_file",
    [
        ("oracle_sha256", None),
        ("spec_sha256", "spec.json"),
        ("best_grid_sha256", "grid_round_1.png"),
        ("best_judge_sha256", "judge_round_1.json"),
    ],
)
def test_loop_checks_hashes_before_report(project, monkeypatch, label, bad_file):
    path = config(project, work_dir=".", max_iters=1)
    monkeypatch.setattr(sys, "argv", ["lookdev_loop", "--config", str(path)])
    cfg = lookdev_loop.configuration()
    monkeypatch.setattr(lookdev_loop, "sha256_files", lambda paths: "bad" if bad_file is None else "a" * 64)
    monkeypatch.setattr(lookdev_loop, "sha256_file", lambda p: "bad" if p.name == bad_file else "a" * 64)
    monkeypatch.setattr(lookdev_loop, "evaluate", lambda *args: score(9))
    with pytest.raises(ValueError, match=label):
        lookdev_loop.run(cfg)
    assert not cfg["report_json"].exists() and not cfg["report_md"].exists()


def test_loop_help():
    help_text = cli("lookdev_loop", "--help").stdout
    for default in ("8.8", "8.0", "0.2", "0.15", "5", "6"):
        assert f"(default: {default})" in help_text
    for token in ("handoff", "round", "work_dir", "spec", "grid", "judge", "asset_id"):
        assert f"{{{token}}}" in help_text


@pytest.mark.parametrize("key,value", [("target_score", 11), ("min_axis", -0.5)])
def test_loop_rejects_invalid_threshold_before_build(project, key, value):
    path = config(project, build_cmd="touch started", **{key: value})
    proc = cli("lookdev_loop", "--config", path, success=False)
    assert proc.returncode == 2 and key in proc.stderr
    assert not (project / "started").exists() and not calls()


@pytest.mark.parametrize("field", ["oracle_digest", "sha256", "summary"])
def test_loop_rejects_invalid_saved_spec_before_build(project, receipt, field):
    if field == "oracle_digest":
        receipt[field] = "0" * 64
    elif field == "sha256":
        receipt["oracle_files"][0][field] = "A" * 64
    else:
        del receipt[field]
    work = work_dir(project)
    work.mkdir(parents=True)
    (work / "spec.json").write_text(json.dumps(receipt))
    path = config(project, build_cmd="touch started", gate_cmd="touch gated")
    proc = cli("lookdev_loop", "--config", path, success=False)
    assert field in proc.stderr and not calls()
    assert not (project / "started").exists() and not (project / "gated").exists()


def test_cli_yaml_parity_and_overrides(project):
    destinations = {action.dest for action in lookdev_loop.build_parser()._actions}
    assert destinations >= lookdev_loop.CONFIG_KEYS
    assert set(lookdev_loop.DEFAULTS) <= destinations

    keys = set()
    tree = ast.parse((SCRIPTS / "lookdev_loop.py").read_text())
    for node in ast.walk(tree):
        match node:
            case ast.Call(ast.Attribute(ast.Name("cfg"), "get"), [ast.Constant(str(key)), *_]):
                keys.add(key)
            case ast.Subscript(ast.Name("cfg"), ast.Constant(str(key))):
                keys.add(key)
            case ast.Compare(ast.Constant(str(key)), [ast.In()], [ast.Name("cfg")]):
                keys.add(key)
    keys -= {"spec", "report_json", "report_md", "dry_run"}
    assert keys <= lookdev_loop.CONFIG_KEYS
    assert keys <= destinations

    path = config(
        project, base_dir="wrong", title="old", labels=["old"], context="old",
        cell_width=100, cell_height=200, judge_extra_images=["old.png"],
        astra_brief_cmd="echo old", beauty_paths=["old.png"], clay_paths=["old.png"],
        clay_glob="unused*.png",
    )
    proc = cli(
        "lookdev_loop", "--config", path, "--dry-run", "--base-dir", project.name,
        "--title", "Ship", "--label", "Ref", "--label", "Render", "--context", "Z up",
        "--cell-width", 480, "--cell-height", 320, "--judge-extra-image", "beauty.png",
        "--judge-extra-image", "clay.png", "--astra-brief-cmd", "echo brief",
        "--beauty", "beauty.png", "--clay", "clay.png",
    )
    plan = json.loads(proc.stdout)
    assert plan["base_dir"] == str(project)
    assert plan["title"] == "Ship" and plan["labels"] == ["Ref", "Render"]
    assert plan["context"] == "Z up" and plan["astra_brief_cmd"] == "echo brief"
    assert (plan["cell_width"], plan["cell_height"]) == (480, 320)
    assert plan["judge_extra_images"] == ["beauty.png", "clay.png"]
    assert plan["beauty_paths"] == [str(project / "beauty.png")]
    assert plan["clay_paths"] == [str(project / "clay.png")]


def test_loop_plan_and_missing_oracle(project):
    path = config(project, build_cmd="touch started", git_checkpoint=True)
    plan = json.loads(cli("lookdev_loop", "--config", path, "--dry-run").stdout)
    assert plan["dry_run"] is True
    assert plan["oracle_paths"] == [str(project / "ref_oracles/ref.png")]
    assert plan["clay_paths"] == [str(project / "clay.png")]
    assert plan["work_dir"] == str(work_dir(project))
    assert not work_dir(project).exists()
    cli("lookdev_loop", "--config", path, "--oracle", "absent.png", "--dry-run", success=False)
    assert not (project / "started").exists() and not calls()


@pytest.mark.parametrize(
    "bad",
    [
        {"work_dir": "ref_oracles/work"},
        {"beauty_paths": ["ref_oracles/ref.png"]},
        {"clay_paths": ["ref_oracles/clay.png"]},
        {"beauty_glob": "ref_oracles/absent*.png"},
        {"clay_glob": "ref_oracles/*.png"},
        {"beauty_glob": "ref_*/*.png"},
        {"clay_glob": "**/ref.png"},
        {"beauty_paths": ["alias/ref.png"]},
    ],
)
def test_rejects_oracle_candidates_before_build(project, bad):
    (project / "alias").symlink_to(project / "ref_oracles", target_is_directory=True)
    path = config(project, build_cmd="touch started", **bad)
    for flags in ([], ["--dry-run"]):
        proc = cli("lookdev_loop", "--config", path, *flags, success=False)
        assert "ref_oracles" in proc.stderr
    assert not (project / "started").exists() and not calls()


@pytest.mark.parametrize("file", ["spec.json", "lookdev_report.md", "lookdev_report.json"])
def test_rejects_redirected_outputs(project, file):
    work = work_dir(project)
    work.mkdir(parents=True)
    target = project / "ref_oracles" / file
    (work / file).symlink_to(target)
    path = config(project, build_cmd="touch started")
    proc = cli("lookdev_loop", "--config", path, success=False)
    assert "ref_oracles" in proc.stderr
    assert not target.exists() and not calls() and not (project / "started").exists()


def test_rechecks_globs_after_capture(project):
    path = config(
        project, beauty_glob="late*.png", capture_cmd="ln -s ref_oracles/ref.png late.png"
    )
    replies(SPEC)
    proc = cli("lookdev_loop", "--config", path, success=False)
    assert "ref_oracles" in proc.stderr
    assert len(calls()) == 1 and not (work_dir(project) / "grid_round_1.png").exists()


def test_documented_rubrics_match_runtime():
    text = (SKILL / "references/rubrics.md").read_text()
    tables = {}
    for section in re.split(r"(?m)^#{1,3} ", text):
        if match := re.match(r"`(model|vfx|shader|hard_vacuum_vfx|modular_component)`", section):
            asset = match[1]
            assert asset not in tables
            rows = [line for line in section.splitlines() if line.startswith("|")]
            assert len(rows) > 2
            tables[asset] = []
            for line in rows[2:]:
                key, _, weight = [cell.strip(" `") for cell in line.strip("|").split("|")]
                tables[asset].append((key, float(weight)))
    assert set(tables) == {"model", "vfx", "shader", "hard_vacuum_vfx", "modular_component"}
    assert tables == {
        asset: [(axis["key"], axis["weight"]) for axis in rubric["axes"]]
        for asset, rubric in RUBRICS.items()
    }


@pytest.mark.parametrize("doc", ["SKILL.md", "references/rubrics.md"])
def test_prose_hygiene(doc):
    violations = [
        (n, line)
        for n, line in enumerate((SKILL / doc).read_text().splitlines(), 1)
        if re.search(r"[‘’“”–—]|\S\s+-\s+\S", line)
    ]
    assert not violations
