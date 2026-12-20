#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow", "pyyaml"]
# ///
"""Run build, gate, smoke, capture, judge and edit rounds for one asset or a batch."""

import argparse
import glob
import hashlib
import json
import math
import os
import re
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lookdev_common import (  # noqa: E402
    EVENT_LOG_OFFSETS,
    HANDOFF_MAX_BYTES,
    HARD_VACUUM_TELEMETRY_DEFAULTS,
    ORACLE_SCOPES,
    RUBRICS,
    SAMPLING_MODES,
    analyze_candidate_telemetry,
    assert_finite_score,
    assert_sha256_hex,
    is_image,
    is_video,
    load_json,
    sha256_file,
    sha256_files,
    truncate_utf8_bytes,
    validate_spec_receipt,
    write_json,
)
from lookdev_common import (  # noqa: E402
    assert_not_oracle_output as safe,
)

Data = dict[str, Any]
HANDOFF_TOKENS = ("handoff", "round", "work_dir", "spec", "grid", "judge", "asset_id")
TOKEN_PATTERN = re.compile(r"\{(" + "|".join(HANDOFF_TOKENS) + r")\}")
DEFAULTS = {
    "target_score": 8.8, "min_axis": 8.0, "plateau_delta": 0.2, "rollback_margin": 0.15,
    "max_iters": 5, "video_frames": 6, "git_checkpoint": False, "model": "opus", "effort": "high",
    "cell_width": 1024, "cell_height": 768,
    "silhouette_diff": False, "judge_auto_extra_images": True, "telemetry_gate": False,
    "locked_renderer": False, "editable_files": [],
}
STRING_KEYS = (
    "base_dir", "work_dir", "asset_id", "build_cmd", "gate_cmd", "smoke_cmd", "capture_cmd",
    "edit_cmd", "astra_brief_cmd", "beauty_glob", "clay_glob", "video_strip", "title", "context",
)
CHOICES = {
    "video_sampling": SAMPLING_MODES,
    "oracle_scope": ORACLE_SCOPES,
    "image_mirror_check": ("lr", "tb"),
}
THRESHOLDS = (
    "border_alpha_max", "shadow_p05_max", "min_peak_luma", "min_r_expansion",
    "max_r_decel_drop", "min_silhouette_iou", "max_mirror_diff",
)
CONFIG_KEYS = {
    *CHOICES, *THRESHOLDS,
    *DEFAULTS, *STRING_KEYS, "asset_type", "oracle_paths", "beauty_paths", "clay_paths",
    "labels", "judge_extra_images",
}


def captures(cfg: Data, kind: str) -> list[Path]:
    base = cfg["base_dir"]
    paths = [base / p for p in cfg.get(kind + "_paths", [])]
    if pattern := cfg.get(kind + "_glob"):
        safe(base / pattern, kind + "_glob")
        paths.extend(base / p for p in glob.glob(pattern, root_dir=base, recursive=True))
    return sorted({safe(p, kind).resolve() for p in paths})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        argument_default=argparse.SUPPRESS,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Command substitution tokens:\n  " + " ".join(f"{{{key}}}" for key in HANDOFF_TOKENS),
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--config", type=Path)
    source.add_argument("--batch-config", type=Path)
    parser.add_argument("--max-parallel", type=int, help="Concurrent assets (default: 1)")
    parser.add_argument("--no-skip-passed", dest="skip_passed", action="store_false",
                        help="Re-run batch assets with a saved PASS report")
    parser.add_argument("--asset-type", choices=RUBRICS)
    for kind in ("oracle", "beauty", "clay"):
        parser.add_argument("--" + kind, dest=kind + "_paths", action="extend", nargs="+")
    parser.add_argument("--label", dest="labels", action="append")
    parser.add_argument("--judge-extra-image", dest="judge_extra_images", action="append")
    parser.add_argument("--editable-file", dest="editable_files", action="append")
    for key, choices in CHOICES.items():
        parser.add_argument("--" + key.replace("_", "-"), choices=choices)
    for key in THRESHOLDS:
        parser.add_argument("--" + key.replace("_", "-"), type=float)
    for key in STRING_KEYS:
        parser.add_argument("--" + key.replace("_", "-"))
    for key, default in DEFAULTS.items():
        if key == "editable_files":
            continue
        flag = "--" + key.replace("_", "-")
        help_text = f"(default: {default})"
        if isinstance(default, bool):
            parser.add_argument(flag, help=help_text, action=argparse.BooleanOptionalAction)
        else:
            parser.add_argument(flag, help=help_text, type=type(default))
    parser.add_argument("--dry-run", action="store_true")
    return parser


def git_root(*options: str, cwd: Path | None = None) -> Path | None:
    try:
        root = subprocess.check_output(
            ["git", *options, "rev-parse", "--show-toplevel"], cwd=cwd,
            stderr=subprocess.DEVNULL, text=True,
        ).strip()
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None
    return Path(root).resolve() if root else None


def configuration() -> Data:
    parser = build_parser()
    overrides = vars(parser.parse_args())
    batch_path = overrides.pop("batch_config", None)
    path = batch_path or overrides.pop("config", None)
    raw_data = {}
    if path:
        loader = json.loads if path.suffix.lower() == ".json" else yaml.safe_load
        raw_data = loader(path.read_text(encoding="utf-8"))
    if not isinstance(raw_data, dict):
        parser.error("Expected a configuration mapping")
    base = path.resolve().parent if path else None
    parallel = overrides.pop("max_parallel", raw_data.pop("max_parallel", 1))
    skip = overrides.pop("skip_passed", raw_data.pop("skip_passed", True))
    try:
        if not batch_path and "assets" not in raw_data:
            return normalize_asset_config(raw_data, overrides, base)
        assets = raw_data.pop("assets", None)
        if not isinstance(assets, list) or not assets or not all(isinstance(a, dict) for a in assets):
            parser.error("Expected assets to be a non-empty list of mappings")
        if type(parallel) is not int or parallel < 1:
            parser.error("max_parallel must be a positive integer")
        if not isinstance(skip, bool):
            parser.error("skip_passed must be boolean")
        plans = [normalize_asset_config({**raw_data, **asset}, overrides, base) for asset in assets]
        if len({plan["work_dir"] for plan in plans}) != len(plans):
            parser.error("Batch assets require distinct work_dir paths")
        return {"assets": plans, "max_parallel": parallel, "skip_passed": skip,
                "dry_run": overrides.get("dry_run", raw_data.get("dry_run", False)),
                "batch_report": safe(base / "batch_report.json")}
    except ValueError as exc:
        parser.error(str(exc))


def normalize_asset_config(data: Data, overrides: Data, base: Path | None) -> Data:
    """Resolve YAML paths from the config directory and CLI base_dir from the caller."""
    if "base_dir" in overrides or "base_dir" in data:
        directory = overrides.get("base_dir", data.get("base_dir"))
        if not isinstance(directory, str) or not directory.strip():
            raise ValueError("Expected a non-empty string for base_dir")
        parent = Path.cwd() if "base_dir" in overrides or base is None else base
        base = (parent / Path(directory).expanduser()).resolve()
    elif base is not None:
        base = git_root(cwd=base) or base
    else:
        base = Path.cwd().resolve()
    cfg = {**DEFAULTS, **data, **overrides, "base_dir": base}
    asset = cfg.get("asset_id")
    if not isinstance(asset, str) or not asset.strip() or cfg.get("asset_type") not in RUBRICS:
        raise ValueError("Provide asset_id and a valid asset_type")
    for key in ("oracle_paths", "beauty_paths", "clay_paths", "labels", "judge_extra_images", "editable_files"):
        items = cfg.get(key, [])
        if not isinstance(items, list) or not all(isinstance(p, str) and p.strip() for p in items):
            raise ValueError(f"{key} must be a list of non-empty strings")
    for key in ("cell_width", "cell_height"):
        if type(cfg[key]) is not int or cfg[key] < 3:
            raise ValueError(f"{key} must be an integer of at least 3 pixels")
    for key in ("max_iters", "video_frames"):
        if type(cfg[key]) is not int or cfg[key] < 1:
            raise ValueError(f"{key} must be a positive integer")
    for key in ("target_score", "min_axis"):
        cfg[key] = assert_finite_score(cfg[key], key)
    for key in ("plateau_delta", "rollback_margin"):
        if type(cfg[key]) not in (int, float) or not math.isfinite(cfg[key]) or cfg[key] < 0:
            raise ValueError(f"Invalid {key}")
    for key in ("work_dir", "model", "effort", "build_cmd", "gate_cmd", "smoke_cmd", "capture_cmd",
                "edit_cmd", "astra_brief_cmd", "beauty_glob", "clay_glob", "video_strip"):
        if key in cfg and (not isinstance(cfg[key], str) or not cfg[key].strip()):
            raise ValueError(f"Expected a non-empty string for {key}")
    for key in ("context", "title"):
        if not isinstance(cfg.get(key, ""), str):
            raise ValueError(f"Expected a string for {key}")
    for key, default in DEFAULTS.items():
        if isinstance(default, bool) and not isinstance(cfg[key], bool):
            raise ValueError(f"{key} must be boolean")
    for key, choices in CHOICES.items():
        if cfg.get(key) is not None and cfg[key] not in choices:
            raise ValueError(f"{key} must be one of {choices}")
    if cfg.get("video_sampling") is None:
        vfx = cfg["asset_type"] in ("vfx", "hard_vacuum_vfx")
        cfg["video_sampling"] = "event-log" if vfx else "uniform"
    for key in THRESHOLDS:
        value = cfg.get(key)
        if value is None:
            continue
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(f"Invalid {key}")
        if key in ("border_alpha_max", "min_silhouette_iou", "max_mirror_diff") and value > 1:
            raise ValueError(f"Invalid {key}")
    cfg["oracle_paths"] = [(base / p).resolve() for p in cfg.get("oracle_paths", [])]
    if not cfg["oracle_paths"] or not all(p.is_file() for p in cfg["oracle_paths"]):
        raise ValueError("oracle_paths must contain existing files")
    work = safe(base / cfg.get("work_dir", f".lookdev/{asset}"), "work_dir").resolve()
    cfg.update(work_dir=work, spec=safe(work / "spec.json"),
               report_json=safe(work / "lookdev_report.json"), report_md=safe(work / "lookdev_report.md"))
    if cfg.get("video_strip"):
        cfg["video_strip"] = safe(base / cfg["video_strip"], "video_strip")
    for kind in ("beauty", "clay"):
        cfg[kind + "_paths"] = [safe(base / p, kind) for p in cfg.get(kind + "_paths", [])]
        matches = captures(cfg, kind)
        if cfg.get("dry_run"):
            cfg[kind + "_paths"] = matches
    return cfg


def script(cfg: Data, name: str, *args: object) -> None:
    cmd = [sys.executable, str(SCRIPT_DIR / f"{name}.py"), *map(str, args)]
    subprocess.run(cmd, cwd=cfg["base_dir"], stdout=subprocess.DEVNULL, check=True)


def shell(cfg: Data, stage: str, tokens: Data) -> subprocess.CompletedProcess[str] | None:
    command = cfg.get(stage + "_cmd")
    env = os.environ.copy()
    if stage == "edit":
        command = command or cfg.get("astra_brief_cmd")
        for key in ("CLAUDECODE", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY"):
            env.pop(key, None)
    if not command:
        return None
    command = TOKEN_PATTERN.sub(lambda m: shlex.quote(str(tokens[m[1]])), command)
    return subprocess.run(command, shell=True, cwd=cfg["base_dir"], env=env, text=True,
                          errors="replace", stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def git_paths(root: Path, outputs: tuple[Path, ...]) -> list[str]:
    paths = [".", ":(exclude,glob,icase)**/ref_oracles/**"]
    for output in outputs:
        if output.is_relative_to(root):
            paths.append(":(exclude,literal)" + str(output.relative_to(root)))
    return paths


def working_tree_snapshot(base_dir: Path, work_dir: Path) -> str | None:
    root = git_root(cwd=base_dir)
    if root is None:
        return None
    paths = git_paths(root, (work_dir,))

    def read(*args: str) -> bytes:
        return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.DEVNULL)

    try:
        status = read("status", "--porcelain", "--untracked-files=all", "--", *paths)
        try:
            diff = read("diff", "HEAD", "--", *paths)
        except subprocess.CalledProcessError:
            # Before the first commit there is only the index to compare against.
            diff = read("diff", "--", *paths)
    except (OSError, subprocess.CalledProcessError):
        return None
    return hashlib.sha256(status + b"\0" + diff).hexdigest()


class Checkpoints:
    def __init__(self, cfg: Data, batch_outputs: tuple[Path, ...] = ()) -> None:
        self.base = cfg["base_dir"]
        self.baseline: str | None = None
        if cfg["git_checkpoint"]:
            root = git_root(cwd=self.base)
            if root is None:
                return
            self.base = root
            try:
                self.baseline = self.git("rev-parse", "HEAD")
            except subprocess.CalledProcessError:
                return
            self.paths = git_paths(root, batch_outputs or (cfg["work_dir"],))

    def git(self, *args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=self.base, text=True).strip()

    def checkpoint_commit(self, msg: str) -> str | None:
        if self.baseline:
            self.git("add", "-A", "--", *self.paths)
            if self.git("diff", "--cached", "--name-only", "--", *self.paths):
                self.git("commit", "--only", "-m", msg, "--", *self.paths)
            return self.git("rev-parse", "HEAD")
        return None

    def restore_commit(self, sha: str) -> None:
        self.git("reset", "--hard", sha)


def same_observation(left: str, right: str) -> bool:
    a, b = (re.findall(r"[^\W_]+", text.lower()) for text in (left, right))
    if a == b:
        return bool(a) or left.strip() == right.strip()
    x, y = ({word for word in words if len(word) >= 3} for words in (a, b))
    return bool(x and y) and len(x & y) / len(x | y) >= 0.5


def track_deltas(current: list[Data], previous: list[Data]) -> list[Data]:
    tracked = []
    for delta in current:
        prior = max((old["rounds"] for old in previous if old["axis"] == delta["axis"]
                     and same_observation(old["observation"], delta["observation"])), default=0)
        tracked.append({**delta, "rounds": prior + 1})
    return tracked


def handoff(tokens: Data, row: Data, spec: Data) -> None:
    lines = [f"# Round {row['round']} · {row['status']}"]
    if persistent := row.get("persistent_deltas"):
        rounds = max(item["rounds"] for item in persistent)
        lines.extend([f"## PERSISTENT_DELTA ({rounds} rounds)",
                      "Find the root cause and redesign the failing feature. Avoid repeated micro-tweaks."])
        for item in persistent:
            lines.append(f"* {item['axis']} ({item['rounds']} rounds): {item['observation']} "
                         f"Suggested fix: {item['exact_fix']}")
    if row.get("previous_empty_edit_diff"):
        lines.append("WARNING: previous edit_cmd produced an empty git diff")
    if "stderr" in row:
        lines.append(row["stderr"])
    lines.extend(f"{k}: {v}" for k, v in tokens.items())
    lines.extend(f"{k}: {json.dumps(row[k], ensure_ascii=False)}"
                 for k in ("overall", "axes", "top_deltas", "clay_findings", "spec_conflicts") if k in row)
    lines.append(f"Spec summary: {spec.get('summary', '')}")
    content = truncate_utf8_bytes("\n\n".join(lines).encode(), HANDOFF_MAX_BYTES)
    assert len(content) <= HANDOFF_MAX_BYTES
    safe(tokens["handoff"]).write_bytes(content)


def evaluate(cfg: Data, tokens: Data, previous: Path | None) -> Data:
    beauty_files = captures(cfg, "beauty")
    clay_files = captures(cfg, "clay")
    sampling = cfg["video_sampling"]
    grid = ["--oracle", *cfg["oracle_paths"], "--frames", cfg["video_frames"],
            "--sampling", sampling, "--cell-width", cfg["cell_width"], "--cell-height", cfg["cell_height"]]
    if beauty_files:
        grid.extend(["--beauty", *beauty_files])
    if clay_files:
        grid.extend(["--clay", *clay_files])
    if cfg.get("video_strip"):
        grid.extend(["--video-strip", safe(cfg["video_strip"])])
    grid_telemetry = None
    sources = [*cfg["oracle_paths"], *beauty_files, *clay_files]
    if cfg.get("video_strip") or any(map(is_video, sources)):
        grid_telemetry = safe(cfg["work_dir"] / f"grid_telemetry_round_{tokens['round']}.json")
        grid.extend(["--telemetry-out", grid_telemetry])
    if cfg["silhouette_diff"]:
        grid.append("--silhouette-diff")
    if cfg.get("title"):
        grid.extend(["--title", cfg["title"]])
    if cfg.get("labels"):
        grid.extend(["--labels", *cfg["labels"]])
    script(cfg, "compose_grid", *grid, "--out", safe(tokens["grid"]))

    video_telemetry = None
    if grid_telemetry and grid_telemetry.is_file():
        # compose_grid appends video_strip last in the Beauty column. Never gate on the oracle.
        videos = load_json(grid_telemetry)["videos"]
        video_telemetry = next((v for v in reversed(videos) if v["column_index"] == 1), None)
    thresholds = {key: cfg[key] for key in THRESHOLDS if cfg.get(key) is not None}
    if cfg["telemetry_gate"] and cfg["asset_type"] == "hard_vacuum_vfx":
        thresholds = {**HARD_VACUUM_TELEMETRY_DEFAULTS, **thresholds}
    oracle = cfg["oracle_paths"][0]
    telemetry = analyze_candidate_telemetry(
        [p for p in beauty_files if is_image(p)], video_telemetry=video_telemetry,
        oracle_path=oracle if is_image(oracle) else None, mirror_axis=cfg.get("image_mirror_check"),
        **thresholds,
    )
    telemetry_path = safe(cfg["work_dir"] / f"telemetry_round_{tokens['round']}.json")
    write_json(telemetry_path, telemetry)
    if (cfg["telemetry_gate"] or thresholds) and not telemetry["pass"]:
        return {"status": "telemetry_failed", "stderr": "\n".join(telemetry["violations"]),
                "telemetry": telemetry}

    extras = ["--candidate-telemetry", telemetry_path]
    for path in judge_images(cfg, tokens, beauty_files, clay_files):
        extras.extend(["--extra-image", path])
    for path in cfg["editable_files"]:
        extras.extend(["--editable-file", path])
    if cfg.get("oracle_scope"):
        extras.extend(["--oracle-scope", cfg["oracle_scope"]])
    if cfg.get("locked_renderer"):
        extras.append("--locked-renderer")
    script(cfg, "opus_judge", "--grid", tokens["grid"], "--spec", tokens["spec"],
           "--asset-type", cfg["asset_type"], "--out", safe(tokens["judge"]),
           "--target-score", cfg["target_score"], "--min-axis", cfg["min_axis"],
           "--model", cfg["model"], "--effort", cfg["effort"], *extras,
           *(["--prev-judge", previous] if previous else []))
    return load_json(tokens["judge"])


def judge_images(cfg: Data, tokens: Data, beauty_files: list[Path], clay_files: list[Path]) -> list[Path]:
    images = []
    for template in cfg.get("judge_extra_images", []):
        name = TOKEN_PATTERN.sub(lambda m: str(tokens[m[1]]), template)
        path = (cfg["base_dir"] / name).resolve()
        if not path.is_file():
            raise FileNotFoundError(path)
        images.append(path)
    video_row_count = 0
    if cfg.get("video_strip"):
        video_row_count = (len(EVENT_LOG_OFFSETS) if cfg["video_sampling"] == "event-log"
                           else cfg["video_frames"])
    max_rows = max(len(cfg["oracle_paths"]), len(beauty_files), len(clay_files), video_row_count)
    if cfg["judge_auto_extra_images"] and (max_rows > 2 or len(beauty_files) + len(clay_files) >= 3):
        images.extend(p for p in (*beauty_files, *clay_files) if is_image(p))
    return list(dict.fromkeys(images))


def stderr_tail(stderr: str) -> str:
    error = stderr.encode()
    tail = error[-12000:].decode(errors="ignore")
    return ("[truncated]\n" if len(error) > 12000 else "") + tail


def run_stages(cfg: Data, tokens: Data, previous: Path | None) -> Data:
    for stage in ("build", "gate", "smoke"):
        result = shell(cfg, stage, tokens)
        if result and result.returncode:
            return {"status": stage + "_failed", "stderr": stderr_tail(result.stderr)}
    capture = shell(cfg, "capture", tokens)
    if capture and capture.returncode:
        raise RuntimeError(f"Capture failed: {capture.stderr[-2000:]}")
    judgment = evaluate(cfg, tokens, previous)
    if judgment.get("status") == "telemetry_failed":
        return judgment
    return {
        **judgment, "status": "judged",
        "grid": str(tokens["grid"]), "judge": str(tokens["judge"]),
    }


def write_report(cfg: Data, report: Data) -> Data:
    write_json(safe(cfg["report_json"]), report)
    lines = [f"# {cfg['asset_id']} · {report['status']}", ""]
    rnd = report["best_round"]
    best = report["rounds"][rnd - 1] if rnd else None
    if best and best.get("axes"):
        weakest = min(best["axes"], key=best["axes"].get)
        lines.extend([
            f"Round {rnd} scored {best['overall']}. Its weakest axis was "
            f"{weakest} ({best['axes'][weakest]}).",
            f"[Grid](grid_round_{rnd}.png) · [Judgment](judge_round_{rnd}.json)", "",
        ])
    else:
        lines.append("No round reached the judge.\n")
    for row in report["rounds"]:
        lines.append(f"- Round {row['round']} · {row['status']} {row.get('overall', '')}".rstrip())
    lines.extend(["", "## Receipts", *(f"- {k}: `{v}`" for k, v in report["receipts"].items())])
    safe(cfg["report_md"]).write_text("\n".join([*lines, *report["warnings"]]) + "\n", encoding="utf-8")
    keys = ("asset_id", "status", "stop_reason", "best_score", "best_round", "best_commit")
    return {k: report[k] for k in keys}


def run(cfg: Data, batch_outputs: tuple[Path, ...] = ()) -> Data:
    work, spec = cfg["work_dir"], cfg["spec"]
    work.mkdir(parents=True, exist_ok=True)
    if not spec.exists():
        script(cfg, "deconstruct_oracle", "--oracle", *cfg["oracle_paths"], "--out", spec,
               "--asset-type", cfg["asset_type"], "--frames", cfg["video_frames"],
               "--sampling", cfg["video_sampling"], "--model", cfg["model"], "--effort", cfg["effort"],
               *(["--oracle-scope", cfg["oracle_scope"]] if cfg.get("oracle_scope") else []),
               *(["--context", cfg["context"]] if cfg.get("context") else []))
    reference = load_json(spec)
    validate_spec_receipt(reference, cfg["asset_type"])
    git = Checkpoints(cfg, batch_outputs)
    receipts = {
        "oracle_sha256": sha256_files(cfg["oracle_paths"]), "spec_sha256": sha256_file(spec),
        "best_grid_sha256": None, "best_judge_sha256": None, "best_commit": None,
    }
    report = {k: cfg[k] for k in ("asset_id", "asset_type", "target_score", "min_axis",
                                  "plateau_delta", "max_iters", "rollback_margin")}
    report.update(status="MAX_ITERS", rounds=[], warnings=[], receipts=receipts,
                  best_round=None, baseline_commit=git.baseline, rolled_back_at_exit=False)
    report["stop_reason"] = report["status"]
    best: float | None = None
    last: float | None = None
    previous: Path | None = None
    commit: str | None = None
    tracked: list[Data] = []
    streak = 0
    try:
        for rnd in range(1, cfg["max_iters"] + 1):
            tokens = {
                "round": rnd, "work_dir": work, "asset_id": cfg["asset_id"], "spec": spec,
                "grid": safe(work / f"grid_round_{rnd}.png"), "judge": safe(work / f"judge_round_{rnd}.json"),
                "handoff": safe(work / f"round_{rnd}_handoff.md"),
            }
            row: Data = {"round": rnd, "rolled_back": False}
            if rnd > 1 and report["rounds"][-1].get("empty_edit_diff"):
                row["previous_empty_edit_diff"] = True
            report["rounds"].append(row)
            row.update(run_stages(cfg, tokens, previous))
            if row["status"] == "judged":
                tracked = track_deltas(row["top_deltas"], tracked)
                row["persistent_deltas"] = [item for item in tracked if item["rounds"] >= 2]
                previous, last = tokens["judge"], row["overall"]
                if best is not None:
                    row["gain"] = round(last - best, 4)
                    streak = streak + 1 if row["gain"] < cfg["plateau_delta"] else 0
                row["low_gain_streak"] = streak
                if best is None or last > best:
                    best, report["best_round"] = last, rnd
                    commit = git.checkpoint_commit(f"lookdev {cfg['asset_id']} round {rnd} score {best}")
                    receipts.update(best_grid_sha256=sha256_file(tokens["grid"]),
                                    best_judge_sha256=sha256_file(previous), best_commit=commit)
                elif commit and last < best - cfg["rollback_margin"]:
                    row.update(rolled_back=True, rollback_to=commit)
                    report["warnings"].append(f"Round {rnd} regressed, restored {commit}")
                    git.restore_commit(commit)
                if row["pass"]:
                    report["status"] = "PASS"
                    break
                if streak >= 2 or rnd == cfg["max_iters"]:
                    if streak >= 2:
                        report["status"] = "PLATEAU"
                    if row["persistent_deltas"] or row.get("previous_empty_edit_diff"):
                        handoff(tokens, row, reference)
                    break
            handoff(tokens, row, reference)
            if rnd < cfg["max_iters"] and (cfg.get("edit_cmd") or cfg.get("astra_brief_cmd")):
                before = working_tree_snapshot(cfg["base_dir"], work)
                edit = shell(cfg, "edit", tokens)
                if edit and edit.returncode:
                    row.update(edit_failed=True, edit_returncode=edit.returncode,
                               edit_stderr=stderr_tail(edit.stderr))
                    report["status"] = report["stop_reason"] = "EDIT_FAILED"
                    report["warnings"].append(f"Round {rnd} edit failed (exit {edit.returncode})")
                    break
                after = working_tree_snapshot(cfg["base_dir"], work)
                if before is not None and before == after:
                    row["empty_edit_diff"] = True
                    report["warnings"].append(f"Round {rnd} edit_cmd produced an empty git diff")
    except Exception as exc:
        report["status"] = report["stop_reason"] = "ERROR"
        report["error"] = str(exc)
        if report["rounds"]:
            report["rounds"][-1].setdefault("status", "error")
        raise
    finally:
        regressed = best is not None and last is not None and last < best - cfg["rollback_margin"]
        if commit and (report["status"] == "EDIT_FAILED" or (report["status"] != "ERROR" and regressed)):
            git.restore_commit(commit)
            report["rolled_back_at_exit"] = True
            if report["status"] == "EDIT_FAILED":
                report["warnings"].append(f"Restored best checkpoint {commit} after edit failure")
        report.update(best_score=best, best_commit=commit, stop_reason=report["status"])
        for key in ("oracle_sha256", "spec_sha256"):
            assert_sha256_hex(receipts[key], key)
        for key in ("best_grid_sha256", "best_judge_sha256"):
            if receipts[key] is not None:
                assert_sha256_hex(receipts[key], key)
        summary = write_report(cfg, report)
    return summary


def run_batch(batch_cfg: Data) -> Data:
    assets = batch_cfg["assets"]
    parallel = batch_cfg["max_parallel"]
    skip = batch_cfg["skip_passed"]
    if parallel > 1 and any(asset["git_checkpoint"] for asset in assets):
        # A checkpoint resets the entire repository, including non-checkpointed siblings.
        roots: dict[Path, bool] = {}
        for asset in assets:
            base = asset["base_dir"]
            root = git_root(cwd=base) or base
            if root in roots and (roots[root] or asset["git_checkpoint"]):
                print("WARNING: shared base_dir or git root with git_checkpoint enabled. "
                      "Falling back to --max-parallel 1.", file=sys.stderr)
                parallel = 1
                break
            roots[root] = asset["git_checkpoint"]
    if batch_cfg["dry_run"]:
        return {**batch_cfg, "max_parallel": parallel}

    batch_outputs = (batch_cfg["batch_report"], *(asset["work_dir"] for asset in assets))

    def run_asset(asset: Data) -> Data:
        try:
            report = asset["report_json"]
            if skip and report.is_file():
                saved = load_json(report)
                if saved.get("status") == "PASS":
                    return {"asset_id": asset["asset_id"], "status": "SKIPPED_PASS",
                            "best_score": saved.get("best_score"), "best_round": saved.get("best_round"),
                            "best_commit": saved.get("best_commit")}
            return run(asset, batch_outputs)
        except Exception as exc:
            return {"asset_id": asset["asset_id"], "status": "ERROR", "error": str(exc)}

    with ThreadPoolExecutor(max_workers=parallel) as pool:
        results = list(pool.map(run_asset, assets))
    summary = {"results": results, "max_parallel": parallel, "skip_passed": skip}
    write_json(safe(batch_cfg["batch_report"]), summary)
    return summary


if __name__ == "__main__":
    try:
        config = configuration()
        if "assets" in config:
            result = run_batch(config)
        else:
            result = config if config.get("dry_run") else run(config)
        print(json.dumps(result, default=str, indent=2))
        if any(item.get("status") in ("EDIT_FAILED", "ERROR") for item in result.get("results", [result])):
            raise SystemExit(1)
    except (ValueError, TypeError, OSError, RuntimeError, subprocess.CalledProcessError, yaml.YAMLError) as exc:
        sys.exit(f"lookdev_loop: {exc}")
