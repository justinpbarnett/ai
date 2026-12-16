"""Unit and CLI tests for skills/study/scripts/study_state.py."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "study_state.py"
_SPEC = importlib.util.spec_from_file_location("study_state", _SCRIPT)
assert _SPEC and _SPEC.loader
study_state = importlib.util.module_from_spec(_SPEC)
sys.modules["study_state"] = study_state
_SPEC.loader.exec_module(study_state)


def _run_cli(args: list[str], *, cwd: Path | None = None, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *args],
        cwd=str(cwd) if cwd else None,
        input=stdin_text,
        capture_output=True,
        text=True,
        check=False,
    )


def test_init_levels_focus_and_exact_ascii_render(tmp_path: Path) -> None:
    state_path = tmp_path / "study_state.json"
    map_path = tmp_path / "SKILL-MAP.md"

    res = _run_cli([
        "init",
        "--topic",
        "Rust Ownership",
        "--subskills",
        "Moves, Borrowing, Lifetimes",
        "--target",
        "4",
        "--levels",
        "Moves:4,Borrowing:3,Lifetimes:1",
        "--state",
        str(state_path),
        "--map-out",
        str(map_path),
        "--json",
    ])
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert payload["current_focus"] == "Borrowing"  # first subskill below target=4

    rendered = payload["map"]
    assert "Topic: Rust Ownership" in rendered
    assert "overall: █████░░░░░ 53%" in rendered
    assert "[████████░░]  4/5  * independent" in rendered
    assert "[██████░░░░]  3/5  <- current focus" in rendered
    assert "[██░░░░░░░░]  1/5" in rendered
    assert "█" in rendered and "░" in rendered
    assert map_path.is_file()
    assert "<- current focus" in map_path.read_text(encoding="utf-8")


def test_init_validation_errors(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    bad_dup = _run_cli(["init", "--topic", "T", "--subskills", "A,a", "--state", str(state_path)])
    assert bad_dup.returncode == 2

    bad_lvl = _run_cli(["init", "--topic", "T", "--subskills", "A,B", "--levels", "A:7", "--state", str(state_path)])
    assert bad_lvl.returncode == 2

    bad_unknown = _run_cli(["init", "--topic", "T", "--subskills", "A,B", "--levels", "Z:2", "--state", str(state_path)])
    assert bad_unknown.returncode == 2


def test_record_check_promotion_gates_and_never_skips(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    _run_cli(["init", "--topic", "SQL", "--subskills", "Joins,Indexes", "--target", "5", "--state", str(state_path)])

    # Prompted-only checks cannot promote even with 2 checks
    r1 = json.loads(_run_cli(["record-check", "--subskill", "Joins", "--note", "guided join", "--state", str(state_path), "--json"]).stdout)
    assert r1["promoted"] is False
    assert r1["level"] == 0
    assert any("1 more independent check" in msg for msg in r1["remaining_requirements"])
    assert any("--unprompted" in msg for msg in r1["remaining_requirements"])

    r2 = json.loads(_run_cli(["record-check", "--subskill", "Joins", "--note", "still guided", "--state", str(state_path), "--json"]).stdout)
    assert r2["promoted"] is False
    assert r2["level"] == 0
    assert any("--unprompted" in msg for msg in r2["remaining_requirements"])

    # Unprompted check unlocks promotion strictly by +1 (0 -> 1)
    r3 = json.loads(_run_cli(["record-check", "--subskill", "Joins", "--unprompted", "--note", "solo recall", "--state", str(state_path), "--json"]).stdout)
    assert r3["promoted"] is True
    assert r3["from_level"] == 0
    assert r3["level"] == 1
    assert r3["checks_at_level"] == 0  # cleared upon promotion


def test_level_4_to_5_requires_adversarial_and_teach_back(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    _run_cli([
        "init",
        "--topic",
        "SQL",
        "--subskills",
        "Indexes",
        "--target",
        "5",
        "--levels",
        "Indexes:4",
        "--state",
        str(state_path),
    ])

    # Two standard unprompted checks are NOT enough for 4 -> 5
    _run_cli(["record-check", "--subskill", "Indexes", "--unprompted", "--state", str(state_path)])
    c2 = json.loads(_run_cli(["record-check", "--subskill", "Indexes", "--unprompted", "--state", str(state_path), "--json"]).stdout)
    assert c2["promoted"] is False
    assert c2["level"] == 4
    assert any("--adversarial" in req for req in c2["remaining_requirements"])
    assert any("--teach-back" in req for req in c2["remaining_requirements"])

    # Add adversarial only -> still waits for teach-back
    c3 = json.loads(_run_cli(["record-check", "--subskill", "Indexes", "--adversarial", "--state", str(state_path), "--json"]).stdout)
    assert c3["promoted"] is False
    assert any("--teach-back" in req for req in c3["remaining_requirements"])

    # Add teach-back -> promotes 4 -> 5 and renders '* mastered'
    c4 = json.loads(_run_cli(["record-check", "--subskill", "Indexes", "--teach-back", "--state", str(state_path), "--json"]).stdout)
    assert c4["promoted"] is True
    assert c4["level"] == 5
    assert "* mastered" in c4["map"]

    # Checking at max level 5 reports already_max and stays at 5
    c5 = json.loads(_run_cli(["record-check", "--subskill", "Indexes", "--unprompted", "--state", str(state_path), "--json"]).stdout)
    assert c5["promoted"] is False
    assert c5["already_max"] is True
    assert c5["level"] == 5


def test_review_fail_demotes_clears_checks_and_logs_misconception(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    _run_cli([
        "init",
        "--topic",
        "HTTP",
        "--subskills",
        "Caching,TLS",
        "--levels",
        "Caching:3,TLS:0",
        "--state",
        str(state_path),
    ])
    # Add partial check at level 3
    _run_cli(["record-check", "--subskill", "Caching", "--unprompted", "--state", str(state_path)])

    fail = json.loads(_run_cli([
        "record-review-fail",
        "--subskill",
        "Caching",
        "--note",
        "Confused ETag with Cache-Control max-age",
        "--state",
        str(state_path),
        "--json",
    ]).stdout)
    assert fail["from_level"] == 3
    assert fail["level"] == 2
    assert fail["checks_reset"] is True

    saved = json.loads(state_path.read_text(encoding="utf-8"))
    caching = next(s for s in saved["subskills"] if s["name"] == "Caching")
    assert caching["checks"] == []
    assert caching["misconceptions"][0]["note"] == "Confused ETag with Cache-Control max-age"

    # Floor at 0
    _run_cli(["record-review-fail", "--subskill", "TLS", "--state", str(state_path)])
    saved2 = json.loads(state_path.read_text(encoding="utf-8"))
    tls = next(s for s in saved2["subskills"] if s["name"] == "TLS")
    assert tls["level"] == 0


def test_next_review_selects_stalest_lowest_review_non_focus(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    _run_cli([
        "init",
        "--topic",
        "Systems",
        "--subskills",
        "VirtualMem,Scheduling,Sockets,Locking",
        "--levels",
        "VirtualMem:2,Scheduling:2,Sockets:0,Locking:3",
        "--focus",
        "Locking",
        "--state",
        str(state_path),
    ])

    # Do checks on Locking (focus) so turn advances while VirtualMem & Scheduling age
    _run_cli(["record-check", "--subskill", "Locking", "--unprompted", "--state", str(state_path)])
    _run_cli(["record-check", "--subskill", "Locking", "--state", str(state_path)])

    # First pick among level>=1 non-focus (VirtualMem vs Scheduling, Sockets=0 excluded, Locking=focus excluded)
    nr1 = json.loads(_run_cli(["next-review", "--state", str(state_path), "--json"]).stdout)
    assert nr1["subskill"] == "VirtualMem"

    # Review VirtualMem -> now Scheduling is stalest and has fewer reviews
    _run_cli(["record-check", "--subskill", "VirtualMem", "--unprompted", "--state", str(state_path)])
    nr2 = json.loads(_run_cli(["next-review", "--state", str(state_path), "--json"]).stdout)
    assert nr2["subskill"] == "Scheduling"

    # Switch focus to VirtualMem when no other subskills >=1 exist -> returns None gracefully
    state_only_one = tmp_path / "one.json"
    _run_cli(["init", "--topic", "Solo", "--subskills", "A,B", "--levels", "A:2,B:0", "--focus", "A", "--state", str(state_only_one)])
    nr_none = json.loads(_run_cli(["next-review", "--state", str(state_only_one), "--json"]).stdout)
    assert nr_none["subskill"] is None


def test_save_state_and_resume_roundtrip_and_set_focus(tmp_path: Path) -> None:
    state_a = tmp_path / "a.json"
    state_b = tmp_path / "b.json"
    _run_cli(["init", "--topic", "Git", "--subskills", "Rebase,Bisect", "--levels", "Rebase:2,Bisect:1", "--state", str(state_a)])
    _run_cli(["set-focus", "--subskill", "Bisect", "--state", str(state_a)])
    _run_cli(["record-check", "--subskill", "Bisect", "--unprompted", "--note", "used git bisect run", "--state", str(state_a)])

    exported = _run_cli(["save-state", "--state", str(state_a)]).stdout
    resumed = _run_cli(["resume", "--input", "-", "--state", str(state_b), "--json"], stdin_text=f"resume from:\n```json\n{exported}\n```\n")
    assert resumed.returncode == 0, resumed.stderr
    r_obj = json.loads(resumed.stdout)
    assert r_obj["topic"] == "Git"
    assert r_obj["current_focus"] == "Bisect"

    map_a = _run_cli(["render", "--state", str(state_a)]).stdout
    map_b = _run_cli(["render", "--state", str(state_b)]).stdout
    assert map_a == map_b


def test_check_completion_exit_codes(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    _run_cli(["init", "--topic", "Comp", "--subskills", "A,B", "--target", "4", "--levels", "A:4,B:3", "--state", str(state_path)])

    incomplete = _run_cli(["check-completion", "--state", str(state_path), "--json"])
    assert incomplete.returncode == 1
    inc_data = json.loads(incomplete.stdout)
    assert inc_data["complete"] is False
    assert [m["name"] for m in inc_data["missing"]] == ["B"]

    _run_cli(["record-check", "--subskill", "B", "--unprompted", "--state", str(state_path)])
    _run_cli(["record-check", "--subskill", "B", "--state", str(state_path)])
    complete = _run_cli(["check-completion", "--state", str(state_path), "--json"])
    assert complete.returncode == 0
    assert json.loads(complete.stdout)["complete"] is True


def test_lint_workspace_valid_and_violations(tmp_path: Path) -> None:
    ws = tmp_path / "course"
    (ws / "learning-records").mkdir(parents=True)
    (ws / "lessons").mkdir()
    (ws / "assets").mkdir()
    (ws / "assets" / "study.css").write_text("body { font-family: Georgia; }\n", encoding="utf-8")

    (ws / "MISSION.md").write_text(
        "# Mission: Rust CLI\n\n## Why\nBuild a fast internal CLI.\n\n## Success looks like\n- Ship binary with tests.\n",
        encoding="utf-8",
    )
    (ws / "RESOURCES.md").write_text(
        "# Rust Resources\n\n## Knowledge\n- [The Rust Book](https://doc.rust-lang.org/book/)\n  Official guide covering ownership and traits.\n\n"
        "## Wisdom (Communities)\n- [Rust Users Forum](https://users.rust-lang.org/)\n  Active community for idiomatic patterns and code critique.\n",
        encoding="utf-8",
    )
    (ws / "GLOSSARY.md").write_text(
        "# Rust Glossary\n\n## Terms\n\n**Ownership**:\nEvery value has a single owner variable at any point.\n_Avoid_: Garbage collection\n",
        encoding="utf-8",
    )
    (ws / "learning-records" / "0001-ownership-basics.md").write_text(
        "status: active\n\n# Ownership basics\n\nUser accurately predicted move errors on Vec<String>.\n",
        encoding="utf-8",
    )
    (ws / "lessons" / "0001-moves.html").write_text(
        '<!doctype html><html><head><link rel="stylesheet" href="../assets/study.css"></head><body>'
        '<div class="quiz"><p>What happens when s1 moves to s2?</p><ul class="choices">'
        '<li>Reading s1 triggers a compile error</li>'
        '<li>Reading s1 prints the copied string</li>'
        '<li>Reading s1 clones the heap pointer</li>'
        '</ul></div>'
        '<p>Primary source: <a href="https://doc.rust-lang.org/book/ch04-01-what-is-ownership.html">Ch 4.1</a></p>'
        "</body></html>",
        encoding="utf-8",
    )
    (ws / "quiz.json").write_text(
        json.dumps({
            "questions": [
                {"choices": ["Yes", "No"]},
                {"choices": ["Option alpha concise text", "Option beta concise words", "Option gamma concise note"]},
            ]
        }),
        encoding="utf-8",
    )

    ok_res = _run_cli(["lint-workspace", str(ws), "--json"])
    assert ok_res.returncode == 0, ok_res.stdout
    assert json.loads(ok_res.stdout)["passed"] is True

    # Introduce violations across RESOURCES, GLOSSARY, HTML quiz, JSON quiz, learning record
    (ws / "RESOURCES.md").write_text(
        "# Resources\n\n## Knowledge\n- [Bare Link](https://example.com/bare)\n- https://example.com/raw-url\n",
        encoding="utf-8",
    )
    (ws / "GLOSSARY.md").write_text(
        "# Glossary\n\n## Terms\n\n- Plain bullet entry\n\n**EmptyAvoid**:\nValid short definition here.\n_Avoid_:\n",
        encoding="utf-8",
    )
    (ws / "learning-records" / "bad-name.md").write_text("status: maybe\n\n# Bad\nNote.\n", encoding="utf-8")
    (ws / "lessons" / "0002-bad-quiz.html").write_text(
        '<div class="quiz"><div class="question"><div class="option"><label>Short wrong</label></div>'
        '<div class="option"><label>This choice is way too long and clearly gives away the textbook answer</label></div>'
        "</div></div>",
        encoding="utf-8",
    )
    (ws / "bad.json").write_text(
        json.dumps({"options": ["Tiny pick", "A vastly disproportionate explanation that leaks the answer"]}),
        encoding="utf-8",
    )

    bad_res = _run_cli(["lint-workspace", str(ws), "--json"])
    assert bad_res.returncode == 1
    rules = {v["rule"] for v in json.loads(bad_res.stdout)["violations"]}
    assert "RESOURCES_UNANNOTATED_ENTRY" in rules
    assert "RESOURCES_BARE_URL" in rules
    assert "GLOSSARY_NONCANONICAL_ENTRY" in rules
    assert "GLOSSARY_EMPTY_AVOID" in rules
    assert "LEARNING_RECORD_FILENAME" in rules
    assert "LEARNING_RECORD_STATUS" in rules
    assert "QUIZ_CHOICE_IMBALANCE" in rules
    assert "LESSON_SHARED_CSS" in rules
    assert "LESSON_PRIMARY_SOURCE" in rules

    # Test mission length/outcome & duplicate learning-record prefix checks
    (ws / "MISSION.md").write_text("# Mission: Long\n\n## Why\nX\n\n## Success looks like\nNo bullet here\n" + ("line\n" * 30), encoding="utf-8")
    (ws / "learning-records" / "0001-dup.md").write_text("status: active\n\n# Dup\nEvidence.\n", encoding="utf-8")
    bad_res2 = _run_cli(["lint-workspace", str(ws), "--json"])
    rules2 = {v["rule"] for v in json.loads(bad_res2.stdout)["violations"]}
    assert "MISSION_TOO_LONG" in rules2
    assert "MISSION_MEASURABLE_OUTCOME" in rules2
    assert "LEARNING_RECORD_DUPLICATE_NUM" in rules2


def test_lint_turn_and_new_record(tmp_path: Path) -> None:
    good_turn = _run_cli(["lint-turn", "--text", "Not quite. What happens to `s1` after `let s2 = s1;`?", "--json"])
    assert good_turn.returncode == 0
    assert json.loads(good_turn.stdout)["passed"] is True

    bad_turn = _run_cli(["lint-turn", "--text", "Great try! What happens next? Hint: check stack vs heap.", "--json"])
    assert bad_turn.returncode == 1
    rules = {v["rule"] for v in json.loads(bad_turn.stdout)["violations"]}
    assert rules == {"TURN_FLATTERY", "TURN_TRAILING_TEXT"}

    r1 = json.loads(_run_cli(["new-record", "--dir", str(tmp_path), "--title", "First Insight", "--body", "Applied move semantics.", "--json"]).stdout)
    assert r1["record_id"] == "LR-0001"
    r2 = json.loads(_run_cli([
        "new-record",
        "--dir",
        str(tmp_path),
        "--title",
        "Refined Insight",
        "--body",
        "Clarified Copy vs Move.",
        "--supersedes",
        "1",
        "--json",
    ]).stdout)
    assert r2["record_id"] == "LR-0002"
    assert "status: superseded by LR-0002" in Path(r1["path"]).read_text(encoding="utf-8")
    assert _run_cli(["lint-workspace", str(tmp_path)]).returncode == 0
