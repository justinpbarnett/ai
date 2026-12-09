"""Unit tests for skills/garden/scripts/garden.py."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "garden.py"
_SPEC = importlib.util.spec_from_file_location("garden", _SCRIPT)
assert _SPEC and _SPEC.loader
garden = importlib.util.module_from_spec(_SPEC)
sys.modules["garden"] = garden
_SPEC.loader.exec_module(garden)


def test_inventory_finds_prose_and_flags_bloat(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("short agent rule\n" * 10, encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("bloated rule line\n" * 180, encoding="utf-8")
    (tmp_path / ".cursor" / "rules").mkdir(parents=True)
    (tmp_path / ".cursor" / "rules" / "style.mdc").write_text("rule 1\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "CLAUDE.md").write_text("ignored\n" * 300, encoding="utf-8")

    inv = garden.scan_inventory(tmp_path, max_lines=150, max_bytes=4096)
    paths = [f["path"] for f in inv["files"]]
    assert "CLAUDE.md" in paths
    assert "AGENTS.md" in paths
    assert ".cursor/rules/style.mdc" in paths
    assert not any("node_modules" in p for p in paths)
    assert inv["bloated_count"] == 1
    bloated = [f for f in inv["files"] if f["bloated"]]
    assert bloated[0]["path"] == "CLAUDE.md"
    md = garden.format_inventory_markdown(inv)
    assert "BLOATED" in md and "CLAUDE.md" in md


def test_classify_wires_fanout_diverse3_and_buckets(tmp_path: Path) -> None:
    doc = tmp_path / "SKILL.md"
    doc.write_text("# Skill\nAlways run pytest.\nNever leak keys.\n", encoding="utf-8")
    out_json = tmp_path / "out.json"
    seen_cmd: list[str] = []

    def mock_runner(cmd: list[str]) -> tuple[int, str, str]:
        seen_cmd.extend(cmd)
        out_idx = cmd.index("--out") + 1
        Path(cmd[out_idx]).write_text(
            json.dumps({
                "results": [
                    {
                        "item_id": "SKILL.md",
                        "model": "deepseek/deepseek-v4.1-flash-1017",
                        "parsed": {
                            "verdict": "CONVERT",
                            "bloat_score": 6.5,
                            "rules": [
                                {
                                    "bucket": "RESTATES_CODE",
                                    "quote": "default is 150",
                                    "replacement": "delete; visible in --help",
                                },
                                {
                                    "bucket": "MECHANICALLY_ENFORCEABLE",
                                    "quote": "Never leak keys",
                                    "replacement": "add pre-commit OPSEC regex gate",
                                },
                                {
                                    "bucket": "REFRAME_SEAM",
                                    "quote": "vague mode flag",
                                    "replacement": "replace bool with enum",
                                },
                            ],
                        },
                    }
                ],
                "summary": {"calls": 3},
            }),
            encoding="utf-8",
        )
        return 0, "ok", ""

    res = garden._run_fanout_classify([doc], panel="diverse-3", reframe=True, out_json=out_json, runner=mock_runner)
    assert "--panel" in seen_cmd and "diverse-3" in seen_cmd
    assert "--disprove-model" in seen_cmd and "auto" in seen_cmd
    assert res["bucket_counts"]["RESTATES_CODE"] == 1
    assert res["bucket_counts"]["MECHANICALLY_ENFORCEABLE"] == 1
    assert res["bucket_counts"]["REFRAME_SEAM"] == 1


def test_ablation_and_verify_receipt_keep_pruned_and_detect_tamper(tmp_path: Path) -> None:
    full_dir = tmp_path / "full"
    pruned_dir = tmp_path / "pruned"
    full_dir.mkdir()
    pruned_dir.mkdir()
    (full_dir / "SKILL.md").write_text("# Skill\n" + ("verbose filler line\n" * 40) + "Run --budget-usd 0.10\n", encoding="utf-8")
    (pruned_dir / "SKILL.md").write_text("# Skill\nRun --budget-usd 0.10\n", encoding="utf-8")
    tasks_file = tmp_path / "tasks.json"
    tasks_file.write_text(
        json.dumps([
            {
                "id": "t1",
                "prompt": "Show the exact command to run safely.",
                "expected_checks": ["--budget-usd"],
                "rubric": "Must include --budget-usd flag.",
            }
        ]),
        encoding="utf-8",
    )

    def mock_call(*, system_prompt: str, user_prompt: str, json_mode: bool = False, **_: Any) -> tuple[str, float]:
        if json_mode:
            return json.dumps({"score_x": 8.6, "score_y": 8.5, "winner": "X", "reason": "equally crisp"}), 0.0002
        return "Run `tool --budget-usd 0.10` to stay capped.", 0.0003

    receipt = garden.run_ablation(
        full_dir, pruned_dir, tasks_file, prune_margin=0.2, replicates=3, call_fn=mock_call
    )
    assert receipt["verdict"] == "KEEP_PRUNED"
    assert receipt["verified"] is True
    assert receipt["byte_reduction_pct"] > 80.0
    assert receipt["full_check_pass_rate"] == 1.0
    assert receipt["pruned_check_pass_rate"] == 1.0

    r_path = tmp_path / "receipt.json"
    r_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    ok, errs = garden.verify_receipt(r_path, root=pruned_dir)
    assert ok is True and errs == []

    # Tamper pruned file -> verify_receipt must fail!
    (pruned_dir / "SKILL.md").write_text("# Tampered\n", encoding="utf-8")
    ok2, errs2 = garden.verify_receipt(r_path, root=pruned_dir)
    assert ok2 is False
    assert any("hash mismatch" in e for e in errs2)


def test_ablation_rejects_keep_full_when_pruned_regresses(tmp_path: Path) -> None:
    full_f = tmp_path / "full.md"
    pruned_f = tmp_path / "pruned.md"
    full_f.write_text("Long rule: always include --budget-usd and --dry-run.\n" * 5, encoding="utf-8")
    pruned_f.write_text("Short.\n", encoding="utf-8")
    tasks_file = tmp_path / "tasks.json"
    tasks_file.write_text(
        json.dumps([{"id": "t1", "prompt": "Run safely", "expected_checks": ["--budget-usd"]}]),
        encoding="utf-8",
    )

    def mock_call(*, system_prompt: str, user_prompt: str, json_mode: bool = False, **_: Any) -> tuple[str, float]:
        if json_mode:
            part_x, part_y = user_prompt.split("=== RESPONSE Y ===", 1)
            sx = 9.0 if "--budget-usd" in part_x else 3.0
            sy = 9.0 if "--budget-usd" in part_y else 3.0
            return json.dumps({"score_x": sx, "score_y": sy, "winner": "X" if sx > sy else "Y", "reason": "flag"}), 0.0001
        if "--budget-usd" in system_prompt:
            return "Use --budget-usd 0.10", 0.0001
        return "Just run it.", 0.0001

    receipt = garden.run_ablation(full_f, pruned_f, tasks_file, replicates=2, call_fn=mock_call)
    assert receipt["verdict"] == "KEEP_FULL"
    assert receipt["verified"] is False
    assert receipt["pruned_check_pass_rate"] == 0.0


def test_ablation_retries_on_empty_actor_response(tmp_path: Path) -> None:
    """Regression guard: reasoning-token exhaustion yielding empty content triggers expanded max_tokens retry."""
    full_f = tmp_path / "full.md"
    pruned_f = tmp_path / "pruned.md"
    full_f.write_text("Long verbose guide\n" * 20 + "--budget-usd 0.10\n", encoding="utf-8")
    pruned_f.write_text("Run with --budget-usd 0.10\n", encoding="utf-8")
    tasks_file = tmp_path / "tasks.json"
    tasks_file.write_text(json.dumps([{"id": "t1", "prompt": "Run", "expected_checks": ["--budget-usd"]}]), encoding="utf-8")

    actor_calls: list[int] = []

    def mock_retry(*, max_tokens: int = 1024, json_mode: bool = False, **_: Any) -> tuple[str, float]:
        if json_mode:
            return json.dumps({"score_x": 9.0, "score_y": 9.0, "winner": "tie", "reason": "both ok"}), 0.0001
        actor_calls.append(max_tokens)
        if max_tokens <= 1024:
            return "", 0.0001  # simulate reasoning budget exhaustion
        return "Use --budget-usd 0.10", 0.0001

    receipt = garden.run_ablation(full_f, pruned_f, tasks_file, replicates=1, call_fn=mock_retry)
    assert 1800 in actor_calls
    assert receipt["verdict"] == "KEEP_PRUNED"
    assert receipt["full_check_pass_rate"] == 1.0
    assert receipt["pruned_check_pass_rate"] == 1.0


def test_inventory_includes_skill_companions_and_context_md_excluding_vendor_tmp(tmp_path: Path) -> None:
    """Bug 4 guard: inventory catches CONTEXT.md and sibling/nested companion *.md inside skill dirs."""
    (tmp_path / "CONTEXT.md").write_text("# Context\n", encoding="utf-8")
    sk = tmp_path / "plugins" / "a" / "skills" / "alpha"
    (sk / "nested").mkdir(parents=True)
    (sk / "SKILL.md").write_text("# Alpha\n", encoding="utf-8")
    (sk / "TELLS.md").write_text("# Tells\n", encoding="utf-8")
    (sk / "nested" / "FORMAT.md").write_text("# Format\n", encoding="utf-8")
    (sk / "README.md").write_text("# Readme should be skipped\n", encoding="utf-8")
    (tmp_path / "vendor" / "skills" / "v").mkdir(parents=True)
    (tmp_path / "vendor" / "skills" / "v" / "SKILL.md").write_text("# Vendor\n", encoding="utf-8")
    (tmp_path / "tmp").mkdir()
    (tmp_path / "tmp" / "SKILL.md").write_text("# Tmp\n", encoding="utf-8")

    inv = garden.scan_inventory(tmp_path)
    by_path = {f["path"]: f["category"] for f in inv["files"]}
    assert by_path["CONTEXT.md"] == "agent_config"
    assert by_path["plugins/a/skills/alpha/SKILL.md"] == "skill"
    assert by_path["plugins/a/skills/alpha/TELLS.md"] == "skill_companion"
    assert by_path["plugins/a/skills/alpha/nested/FORMAT.md"] == "skill_companion"
    assert "plugins/a/skills/alpha/README.md" not in by_path
    assert not any(p.startswith(("vendor/", "tmp/")) for p in by_path)


def test_classify_uses_relative_item_ids_findings_schema_and_warns_on_truncation(
    tmp_path: Path, capsys: Any
) -> None:
    """Bugs 1, 3, 6 guard: distinct relative IDs for multiple SKILL.md, findings schema key, explicit truncation warning."""
    s1 = tmp_path / "skills" / "one" / "SKILL.md"
    s2 = tmp_path / "skills" / "two" / "SKILL.md"
    s1.parent.mkdir(parents=True)
    s2.parent.mkdir(parents=True)
    s1.write_text("# One\nShort doc.\n", encoding="utf-8")
    s2.write_text("# Two\n" + ("long rule line\n" * 120), encoding="utf-8")

    seen_items: list[dict[str, Any]] = []
    seen_schema: dict[str, Any] = {}

    def mock_runner(cmd: list[str]) -> tuple[int, str, str]:
        items_p = Path(cmd[cmd.index("--items") + 1])
        schema_p = Path(cmd[cmd.index("--schema") + 1])
        out_p = Path(cmd[cmd.index("--out") + 1])
        seen_items.extend(json.loads(ln) for ln in items_p.read_text(encoding="utf-8").splitlines() if ln.strip())
        seen_schema.update(json.loads(schema_p.read_text(encoding="utf-8")))
        out_p.write_text(
            json.dumps({
                "results": [
                    {
                        "item_id": seen_items[0]["id"],
                        "model": "deepseek/deepseek-v4.1-flash-1017",
                        "parsed": {
                            "verdict": "TRIM",
                            "bloat_score": 4.0,
                            "findings": [
                                {"bucket": "RESTATES_CODE", "quote": "Short doc.", "replacement": "delete"}
                            ],
                        },
                    }
                ],
                "disprover_report": {"checked": 1, "confirmed_count": 1, "refuted_count": 0},
            }),
            encoding="utf-8",
        )
        return 0, "ok", ""

    res = garden._run_fanout_classify(
        [s1, s2],
        repo_root=tmp_path,
        max_file_chars=1000,
        runner=mock_runner,
    )
    ids = [it["id"] for it in seen_items]
    assert ids == ["skills/one/SKILL.md", "skills/two/SKILL.md"]
    assert "findings" in seen_schema.get("properties", {})
    assert res["bucket_counts"]["RESTATES_CODE"] == 1
    assert res["disprover_report"]["checked"] == 1
    assert len(res["truncated_files"]) == 1
    assert res["truncated_files"][0]["id"] == "skills/two/SKILL.md"
    assert "truncated" in capsys.readouterr().err.lower()


def test_load_dotenv_candidates_and_concurrent_ablation_order(tmp_path: Path, monkeypatch: Any) -> None:
    """Bugs 5 & 6 guard: .env autoload without clobbering + concurrent ablation preserves deterministic trial order."""
    env_f = tmp_path / ".env"
    env_f.write_text("# comment\nexport GARDEN_TEST_KEY_A='from_dotenv'\nGARDEN_TEST_KEY_B=\"kept\"\n", encoding="utf-8")
    monkeypatch.delenv("GARDEN_TEST_KEY_A", raising=False)
    monkeypatch.setenv("GARDEN_TEST_KEY_B", "already_set")
    loaded = garden.load_dotenv_candidates(extra_paths=[env_f])
    assert "GARDEN_TEST_KEY_A" in loaded
    assert garden.os.environ["GARDEN_TEST_KEY_A"] == "from_dotenv"
    assert garden.os.environ["GARDEN_TEST_KEY_B"] == "already_set"

    full_f = tmp_path / "full.md"
    pruned_f = tmp_path / "pruned.md"
    full_f.write_text("Verbose guide\n" * 20 + "--budget-usd\n", encoding="utf-8")
    pruned_f.write_text("Run --budget-usd\n", encoding="utf-8")
    tasks_f = tmp_path / "tasks.json"
    tasks_f.write_text(
        json.dumps([
            {"id": "t1", "prompt": "P1", "expected_checks": ["--budget-usd"]},
            {"id": "t2", "prompt": "P2", "expected_checks": ["--budget-usd"]},
        ]),
        encoding="utf-8",
    )

    def mock_fast(*, json_mode: bool = False, **_: Any) -> tuple[str, float]:
        if json_mode:
            return json.dumps({"score_x": 8.8, "score_y": 8.8, "winner": "tie", "reason": "ok"}), 0.0001
        return "Run --budget-usd 0.10", 0.0001

    rec = garden.run_ablation(full_f, pruned_f, tasks_f, replicates=2, concurrency=4, call_fn=mock_fast)
    assert [(t["task_id"], t["replicate"]) for t in rec["trials"]] == [
        ("t1", 1),
        ("t1", 2),
        ("t2", 1),
        ("t2", 2),
    ]
    assert rec["verdict"] == "KEEP_PRUNED"

    # Also assert argparse help formats cleanly for root + every subcommand
    parser = garden.build_parser()
    assert parser.format_help()
    for action in parser._actions:
        if isinstance(action, garden.argparse._SubParsersAction):
            for sp in action.choices.values():
                assert sp.format_help()
