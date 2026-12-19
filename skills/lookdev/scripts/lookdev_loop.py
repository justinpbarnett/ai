#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml"]
# ///
"""Run build, gate, capture, judge and edit rounds for one asset."""

import argparse
import glob
import json
import math
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lookdev_common import (  # noqa: E402
    HANDOFF_MAX_BYTES,
    RUBRICS,
    assert_finite_score,
    assert_sha256_hex,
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
DEFAULTS = {
    "target_score": 8.8, "min_axis": 8.0, "plateau_delta": 0.2, "rollback_margin": 0.15,
    "max_iters": 5, "video_frames": 6, "git_checkpoint": False, "model": "opus", "effort": "high",
}


def captures(cfg: Data, kind: str) -> list[Path]:
    base = cfg["base_dir"]
    paths = [base / p for p in cfg.get(kind + "_paths", [])]
    if pattern := cfg.get(kind + "_glob"):
        safe(base / pattern, kind + "_glob")
        paths.extend(base / p for p in glob.glob(pattern, root_dir=base, recursive=True))
    return sorted({safe(p, kind).resolve() for p in paths})


def configuration() -> Data:
    parser = argparse.ArgumentParser(
        description=__doc__,
        argument_default=argparse.SUPPRESS,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Command substitution tokens:\n  " + " ".join(f"{{{key}}}" for key in HANDOFF_TOKENS),
    )
    parser.add_argument("--config", type=Path)
    parser.add_argument("--asset-type", choices=RUBRICS)
    parser.add_argument("--oracle", dest="oracle_paths", action="extend", nargs="+")
    for name in [
        "work-dir", "asset-id", "build-cmd", "gate-cmd", "capture-cmd",
        "edit-cmd", "beauty-glob", "clay-glob", "video-strip",
    ]:
        parser.add_argument("--" + name)
    for key, default in DEFAULTS.items():
        options = {"action": "store_true"} if key == "git_checkpoint" else {"type": type(default)}
        parser.add_argument("--" + key.replace("_", "-"), help=f"(default: {default})", **options)
    parser.add_argument("--dry-run", action="store_true")
    overrides = vars(parser.parse_args())
    path = overrides.pop("config", None)
    base = path.resolve().parent if path else Path.cwd()
    data = {}
    if path:
        loader = json.loads if path.suffix.lower() == ".json" else yaml.safe_load
        data = loader(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        parser.error("Expected a configuration mapping")
    cfg = {**DEFAULTS, **data, **overrides, "base_dir": base}
    asset = cfg.get("asset_id")
    if not isinstance(asset, str) or not asset.strip() or cfg.get("asset_type") not in RUBRICS:
        parser.error("Provide asset_id and a valid asset_type")
    for key in ("oracle_paths", "beauty_paths", "clay_paths", "labels"):
        items = cfg.get(key, [])
        if not isinstance(items, list) or not all(isinstance(p, str) and p for p in items):
            parser.error(f"{key} must be a list of strings")
    for key in ("max_iters", "video_frames"):
        if type(cfg[key]) is not int or cfg[key] < 1:
            parser.error(f"{key} must be a positive integer")
    try:
        for key in ("target_score", "min_axis"):
            cfg[key] = assert_finite_score(cfg[key], key)
    except ValueError as exc:
        parser.error(str(exc))
    for key in ("plateau_delta", "rollback_margin"):
        if type(cfg[key]) not in (int, float) or not math.isfinite(cfg[key]) or cfg[key] < 0:
            parser.error(f"Invalid {key}")
    for key in ("work_dir", "model", "effort", "build_cmd", "gate_cmd", "capture_cmd",
                "edit_cmd", "astra_brief_cmd", "beauty_glob", "clay_glob", "video_strip"):
        if key in cfg and (not isinstance(cfg[key], str) or not cfg[key].strip()):
            parser.error(f"Expected a non-empty string for {key}")
    for key in ("context", "title"):
        if not isinstance(cfg.get(key, ""), str):
            parser.error(f"Expected a string for {key}")
    if not isinstance(cfg["git_checkpoint"], bool):
        parser.error("git_checkpoint must be boolean")
    cfg["oracle_paths"] = [(base / p).resolve() for p in cfg.get("oracle_paths", [])]
    if not cfg["oracle_paths"] or not all(p.is_file() for p in cfg["oracle_paths"]):
        parser.error("oracle_paths must contain existing files")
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
    command = re.sub(r"\{(" + "|".join(HANDOFF_TOKENS) + r")\}",
                     lambda m: shlex.quote(str(tokens[m[1]])), command)
    return subprocess.run(command, shell=True, cwd=cfg["base_dir"], env=env, text=True,
                          errors="replace", stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


class Checkpoints:
    def __init__(self, cfg: Data) -> None:
        self.base = cfg["base_dir"]
        self.paths = [".", ":(exclude,glob,icase)**/ref_oracles/**"]
        self.baseline: str | None = None
        if cfg["git_checkpoint"]:
            try:
                self.baseline = self.git("rev-parse", "HEAD")
            except subprocess.CalledProcessError:
                return
            if cfg["work_dir"].is_relative_to(self.base):
                self.paths.append(":(exclude,literal)" + str(cfg["work_dir"].relative_to(self.base)))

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


def handoff(tokens: Data, row: Data, spec: Data) -> None:
    lines = [f"# Round {row['round']} · {row['status']}"]
    lines.extend(f"{k}: {v}" for k, v in tokens.items())
    lines.extend(f"{k}: {json.dumps(row[k], ensure_ascii=False)}"
                 for k in ("overall", "axes", "top_deltas", "clay_findings") if k in row)
    lines.append(f"Spec summary: {spec.get('summary', '')}")
    if "stderr" in row:
        lines.insert(1, row["stderr"])
    content = truncate_utf8_bytes("\n\n".join(lines).encode(), HANDOFF_MAX_BYTES)
    assert len(content) <= HANDOFF_MAX_BYTES
    safe(tokens["handoff"]).write_bytes(content)


def evaluate(cfg: Data, tokens: Data, previous: Path | None) -> Data:
    grid = ["--oracle", *cfg["oracle_paths"], "--frames", cfg["video_frames"]]
    for kind in ("beauty", "clay"):
        if files := captures(cfg, kind):
            grid.extend(["--" + kind, *files])
    if cfg.get("video_strip"):
        grid.extend(["--video-strip", safe(cfg["video_strip"])])
    if cfg.get("title"):
        grid.extend(["--title", cfg["title"]])
    if cfg.get("labels"):
        grid.extend(["--labels", *cfg["labels"]])
    script(cfg, "compose_grid", *grid, "--out", safe(tokens["grid"]))
    script(cfg, "opus_judge", "--grid", tokens["grid"], "--spec", tokens["spec"],
           "--asset-type", cfg["asset_type"], "--out", safe(tokens["judge"]),
           "--target-score", cfg["target_score"], "--min-axis", cfg["min_axis"],
           "--model", cfg["model"], "--effort", cfg["effort"],
           *(["--prev-judge", previous] if previous else []))
    return load_json(tokens["judge"])


def write_report(cfg: Data, report: Data) -> Data:
    write_json(safe(cfg["report_json"]), report)
    lines = [f"# {cfg['asset_id']} · {report['status']}", ""]
    if rnd := report["best_round"]:
        best = report["rounds"][rnd - 1]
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
    return {k: report[k] for k in ("asset_id", "status", "best_score", "best_round", "best_commit")}


def run(cfg: Data) -> Data:
    work, spec = cfg["work_dir"], cfg["spec"]
    work.mkdir(parents=True, exist_ok=True)
    if not spec.exists():
        script(cfg, "deconstruct_oracle", "--oracle", *cfg["oracle_paths"], "--out", spec,
               "--asset-type", cfg["asset_type"], "--frames", cfg["video_frames"],
               "--model", cfg["model"], "--effort", cfg["effort"],
               *(["--context", cfg["context"]] if cfg.get("context") else []))
    reference = load_json(spec)
    validate_spec_receipt(reference, cfg["asset_type"])
    git = Checkpoints(cfg)
    receipts = {
        "oracle_sha256": sha256_files(cfg["oracle_paths"]), "spec_sha256": sha256_file(spec),
        "best_grid_sha256": None, "best_judge_sha256": None, "best_commit": None,
    }
    report = {k: cfg[k] for k in ("asset_id", "asset_type", "target_score", "min_axis",
                                  "plateau_delta", "max_iters", "rollback_margin")}
    report.update(status="MAX_ITERS", rounds=[], warnings=[], receipts=receipts,
                  best_round=None, baseline_commit=git.baseline, rolled_back_at_exit=False)
    best: float | None = None
    last: float | None = None
    previous: Path | None = None
    commit: str | None = None
    streak = 0
    for rnd in range(1, cfg["max_iters"] + 1):
        tokens = {
            "round": rnd, "work_dir": work, "asset_id": cfg["asset_id"], "spec": spec,
            "grid": safe(work / f"grid_round_{rnd}.png"), "judge": safe(work / f"judge_round_{rnd}.json"),
            "handoff": safe(work / f"round_{rnd}_handoff.md"),
        }
        row: Data = {"round": rnd, "rolled_back": False}
        report["rounds"].append(row)
        for stage in ("build", "gate"):
            result = shell(cfg, stage, tokens)
            if result and result.returncode:
                error = result.stderr.encode()
                tail = error[-12000:].decode(errors="ignore")
                row.update(status=stage + "_failed", stderr=("[truncated]\n" if len(error) > 12000 else "") + tail)
                break
        else:
            capture = shell(cfg, "capture", tokens)
            if capture and capture.returncode:
                raise RuntimeError(f"Capture failed: {capture.stderr[-2000:]}")
            row.update(evaluate(cfg, tokens, previous), status="judged",
                       grid=str(tokens["grid"]), judge=str(tokens["judge"]))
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
            if row["pass"] or streak >= 2:
                report["status"] = "PASS" if row["pass"] else "PLATEAU"
                break
            if rnd == cfg["max_iters"]:
                break
        handoff(tokens, row, reference)
        if rnd < cfg["max_iters"]:
            edit = shell(cfg, "edit", tokens)
            if edit and edit.returncode:
                raise RuntimeError(f"Edit failed: {edit.stderr[-2000:]}")
    if commit and best is not None and last is not None and last < best - cfg["rollback_margin"]:
        git.restore_commit(commit)
        report["rolled_back_at_exit"] = True
    report.update(best_score=best, best_commit=commit)
    for key in ("oracle_sha256", "spec_sha256"):
        assert_sha256_hex(receipts[key], key)
    for key in ("best_grid_sha256", "best_judge_sha256"):
        if receipts[key] is not None:
            assert_sha256_hex(receipts[key], key)
    return write_report(cfg, report)


if __name__ == "__main__":
    try:
        config = configuration()
        print(json.dumps(config if config.get("dry_run") else run(config), default=str, indent=2))
    except (ValueError, TypeError, OSError, RuntimeError, subprocess.CalledProcessError, yaml.YAMLError) as exc:
        sys.exit(f"lookdev_loop: {exc}")
