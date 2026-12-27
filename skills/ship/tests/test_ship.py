"""Tests for /ship skill contract, seam classifier, and blind Opus review runner."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_DIR / "scripts" / "ship_review.py"
SKILL_MD = SKILL_DIR / "SKILL.md"


def test_ship_skill_hygiene() -> None:
    text = SKILL_MD.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    header = yaml.safe_load(text.split("---\n", 2)[1])
    assert header["name"] == "ship"
    assert header["description"].strip()
    assert len(text.splitlines()) <= 50
    for bad in ("\u2014", "\u2013", "\u2018", "\u2019", "\u201c", "\u201d"):
        assert bad not in text


def test_spec_handoff_resolves_to_installed_sibling() -> None:
    text = SKILL_MD.read_text(encoding="utf-8")
    targets = {SKILL_DIR / path for path in re.findall(r"\]\(([^)]+)\)", text)}
    assert SCRIPT in targets
    sibling = SKILL_DIR.parent / "build-from-spec" / "SKILL.md"
    assert sibling in {path.resolve() for path in targets}
    header = yaml.safe_load(sibling.read_text(encoding="utf-8").split("---\n", 2)[1])
    assert header["name"] == "build-from-spec"
    interface = yaml.safe_load((SKILL_DIR / "agents/openai.yaml").read_text(encoding="utf-8"))["interface"]
    assert "$ship" in interface["default_prompt"]


def test_classify_coupled_vs_independent() -> None:
    coupled = json.loads(
        subprocess.check_output(
            [sys.executable, str(SCRIPT), "classify", "--files", "harness/rex/rex-bus", "harness/rex/rex-chief-bridge"],
            text=True,
        )
    )
    assert coupled["route"] == "single_persistent"
    assert coupled["max_wall_minutes"] == 60
    assert coupled["max_compactions"] == 2
    assert coupled["blind_opus_review_required"] is True

    disjoint = json.loads(
        subprocess.check_output(
            [sys.executable, str(SCRIPT), "classify", "--files", "a/x.py", "b/y.py", "c/z.py"],
            text=True,
        )
    )
    assert disjoint["route"] == "parallel_high"

    single = json.loads(
        subprocess.check_output(
            [sys.executable, str(SCRIPT), "classify", "--files", "only.py"],
            text=True,
        )
    )
    assert single["route"] == "single_high"


def test_review_gate_fail_fast_and_blind_opus_repair_brief(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")

    # 1. Dry-run succeeds without running gate or claude
    out_dry = subprocess.run(
        [sys.executable, str(SCRIPT), "review", "--repo", str(repo), "--base", "HEAD", "--gate-cmd", "false", "--out", str(tmp_path / "dry.json"), "--dry-run"],
        capture_output=True, text=True, check=True,
    )
    assert json.loads(out_dry.stdout)["dry_run"] is True

    # 2. Failing gate stops before invoking blind reviewer
    fail_out = tmp_path / "fail.json"
    fail_proc = subprocess.run(
        [sys.executable, str(SCRIPT), "review", "--repo", str(repo), "--base", "HEAD", "--gate-cmd", "false", "--out", str(fail_out)],
        capture_output=True, text=True, check=False,
    )
    assert fail_proc.returncode == 1
    assert json.loads(fail_out.read_text())["status"] == "gate_failed"

    # 3. Stub claude returning a HIGH bug triggers exit 3 + repair brief
    stub = tmp_path / "fake_claude"
    stub.write_text(
        "#!/usr/bin/env python3\nimport json, sys\n"
        "_ = sys.stdin.read()\n"
        "payload = {'high_bugs': [{'file': 'app.py', 'symbol': 'x', 'title': 'Bad', 'why': 'Breaks invariant'}], "
        "'medium_bugs': [], 'overall_score_0_to_10': 5, 'ship_ready': False}\n"
        "print(json.dumps({'result': json.dumps(payload)}))\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    rev_out = tmp_path / "review.json"
    rev_proc = subprocess.run(
        [sys.executable, str(SCRIPT), "review", "--repo", str(repo), "--base", "HEAD", "--gate-cmd", "true", "--claude-bin", str(stub), "--out", str(rev_out)],
        capture_output=True, text=True, check=False,
    )
    assert rev_proc.returncode == 3
    report = json.loads(rev_out.read_text())
    assert report["status"] == "needs_repair"
    assert report["high_bugs_count"] == 1
    assert len(report["proof_receipt"]) == 64
    repair_md = Path(report["repair_brief"])
    assert repair_md.is_file()
    assert "Breaks invariant" in repair_md.read_text()

    # 4. Repair round > 1 escalates immediately with exit 4 (mechanical cap)
    esc_out = tmp_path / "escalate.json"
    esc_proc = subprocess.run(
        [sys.executable, str(SCRIPT), "review", "--repo", str(repo), "--base", "HEAD", "--gate-cmd", "true", "--repair-round", "2", "--out", str(esc_out)],
        capture_output=True, text=True, check=False,
    )
    assert esc_proc.returncode == 4
    assert json.loads(esc_out.read_text())["status"] == "escalate"
