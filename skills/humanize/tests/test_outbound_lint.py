"""Channel rules and the executable outbound-lint contract."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
CLI = SCRIPTS / "outbound_lint.py"
sys.path.insert(0, str(SCRIPTS))
import outbound_lint as lint  # noqa: E402

CASUAL = ("slack", "comment", "email")


def test_humanize_skill_contract():
    repo_root = Path(__file__).resolve().parents[3]
    draft = repo_root / "skills" / "draft"
    assert not draft.exists()
    assert not draft.is_symlink()

    humanize = repo_root / "skills" / "humanize"
    assert (humanize / "TELLS.md").is_file()
    skill = humanize / "SKILL.md"
    assert skill.is_file()
    text = skill.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    frontmatter, delimiter, _ = text[4:].partition("\n---\n")
    assert delimiter and "name: humanize" in frontmatter.splitlines()
    forbidden = "\u2018\u2019\u201c\u201d\u2013\u2014\u2015\u2026\u00a0"
    assert not set(forbidden).intersection(text)
    assert lint.outbound_prose.scan_ai_typography(text) == []


def rules(text, channel="slack"):
    result = lint.lint_text(text, channel=channel)
    assert result["ok"] == result["passed"] == (not result["violations"])
    return {v["rule"] for v in result["violations"]}


@pytest.mark.parametrize("channel", CASUAL)
def test_casual_channels(channel, monkeypatch):
    monkeypatch.setenv("STE_LINT_SCRIPT", "missing.py")
    text = "Don't wait, I'll call. We can't and won't retry. It's fine, we're ready when you're free."
    assert not rules(text, channel)
    assert rules("# Update\n1) **Status:** Ready.", channel) == {
        "NO_MARKDOWN_HEADERS",
        "INLINE_HEADER_BULLET",
    }
    assert rules(" \t\n", channel) == {"EMPTY"}


@pytest.mark.parametrize("channel", ("slack", "comment"))
def test_short_message_boundaries(channel):
    assert not rules("word " * 55, channel)
    assert rules("word " * 56, channel) == {"WORD_BUDGET"}
    assert not rules("Done?! Yes. Great", channel)
    assert rules("Done?! Yes. Great. Thanks", channel) == {"SENTENCE_BUDGET"}
    assert not rules("- one\n+ two", channel)
    assert rules("- one\n* two\n3) three", channel) == {"BULLET_WALL"}


def test_count_markdown_versions_and_abbreviations():
    text = (
        "Dr. Wu shipped v2.1.0, e.g. `a b. c`. See [two words](https://some.host/a) "
        "and https://example.org/q?q=1.2\n"
        "~~~text\n# hidden\n- " + "word " * 60 + "\n~~~\n"
        "Nice work!"
    )
    report = lint.lint_text(text, channel="comment")
    assert report["passed"]
    assert report["words"] == 16
    assert report["sentences"] == 2
    assert report["bullets"] == 0
    abbreviations = "Mr. Mrs. Ms. Jr. Sr. vs. etc. i.e. one. Two. Three."
    assert lint.lint_text(abbreviations, channel="comment")["sentences"] == 3


@pytest.mark.parametrize(
    "phrase",
    [
        "DELVING",
        "leveraged",
        "Holistically",
        "synergistic",
        "beacon",
        "best-in-class",
        "VALUE-ADDED",
        "low-hanging fruit",
        "robust solution",
        "Deep\nDive",
        "in summary",
    ],
)
def test_buzzwords(phrase):
    assert rules(f"Try {phrase}.") == {"AI_SLOP"}


@pytest.mark.parametrize(
    "phrase",
    [
        "Hope you're doing well",
        "Happy to help",
        "I'D BE HAPPY TO",
        "That's a great question",
        "Here's what you need to know",
        "Please let me know if you have any questions",
        "At the end of the day",
        "has the ability to",
        "have the ability to",
        "the future looks bright",
        "exciting times ahead",
        "the real question is",
        "Certainly!",
        "Sure. Certainly, I can.",
    ],
)
def test_filler(phrase):
    assert rules(phrase) == {"AI_FILLER"}


def test_decorative_emoji():
    text = "Ship 🚀\nIdea 💡\nDone ✅"
    expected = [
        {
            "rule": "DECORATIVE_EMOJI",
            "code": "DECORATIVE_EMOJI",
            "match": emoji,
            "line": line,
            "message": "Remove decorative emoji.",
        }
        for line, emoji in enumerate("🚀💡✅", start=1)
    ]
    assert lint.lint_text(text, channel="slack")["violations"] == expected
    assert lint.scan_ai_slop(text) == expected


def test_decorative_emoji_exemptions():
    text = "Use `🚀` → https://example.com/💡\n```\n✅\n```"
    assert not rules(text)
    assert not lint.scan_ai_slop(text)


def test_normalized_apostrophe_and_line_numbers():
    text = "First.\n```\nDelve\n```\nHope you\u2019re doing well.\nSynergy"
    hits = lint.lint_text(text, channel="slack")["violations"]
    assert [(v["rule"], v["line"]) for v in hits] == [
        ("AI_TELL_TYPOGRAPHY", 5),
        ("AI_FILLER", 5),
        ("AI_SLOP", 6),
    ]
    assert hits[1]["match"] == "Hope you're doing well"
    assert not rules("It certainly works. We can certainly, if needed, ship it.")


@pytest.mark.parametrize(
    "marker",
    [
        "\u2013",
        "\u2014",
        "\u2015",
        "\u2018",
        "\u2019",
        "\u201c",
        "\u201d",
        "\u2026",
        "\u00a0",
        " - ",
        " -- ",
    ],
)
def test_typography(marker):
    assert rules("Before" + marker + "after.") == {"AI_TELL_TYPOGRAPHY"}


def test_exemptions():
    text = (
        "sendBeacon delve_id _beacon beacon1 2delve --leverage -v --force\n"
        "- Read `delve - leverage` and ``a \u2014 b``\n"
        "---\n| A | B |\n| --- | --- |\n| - | -- |\n"
        "[logs](https://host/beacon) https://host/delve/\u2014\n"
        "```py\n# Happy to help\nprint('a -- b')\n```\n"
        "~~~\n- **Info:** \u2019\n~~~"
    )
    assert not rules(text)
    assert rules("[delve](https://host/ok)") == {"AI_SLOP"}


def test_email_envelope_and_body_budgets():
    envelope = "Subject: Release\n\nHi Sam,\n\n{}\n\nThanks,\nJo"
    intro = "I've checked the logs."
    items = "\n\n- Build\n- Test\n- Ship"
    report = lint.lint_text(envelope.format(intro + items), channel="email")
    assert report["passed"]
    assert (report["paragraphs"], report["bullets"], report["words"]) == (1, 3, 13)
    two = intro + "\n\nCall me."
    assert not rules(envelope.format(two), "email")
    assert rules(envelope.format(two + "\n\nTry again."), "email") == {"PARAGRAPH_BUDGET"}
    assert rules(envelope.format(two + items), "email") == {"PARAGRAPH_BUDGET"}
    assert rules(envelope.format(intro + items + "\n- Wait"), "email") == {"BULLET_WALL"}
    assert not rules("go " * 120, "email")
    assert rules("go " * 121, "email") == {"WORD_BUDGET"}
    assert rules("Subject: Synergy\nHello Pat,\nReady.\nBest,\nJo\u2026", "email") == {
        "AI_SLOP",
        "AI_TELL_TYPOGRAPHY",
    }


@pytest.mark.parametrize("channel", ("pr", "ticket"))
def test_technical_ste_reports_and_slop(channel):
    result = lint.lint_text("# Fix cache\n- **Tests:** Run `pytest`.", channel=channel)
    assert result["passed"] and result["ste"]["mode"] == "flavored"
    bad = lint.lint_text("It's a pivotal fix.", channel=channel)
    assert {v["rule"] for v in bad["violations"]} == {"AI_SLOP", "STE_LINT_FAILED"}
    assert bad["ste"]["offenders"]["contraction"]
    assert bad["ste"]["samples"]["sample_contraction"]


@pytest.mark.parametrize(
    "source",
    [
        None,
        "invalid syntax!",
        "raise SystemExit(2)",
        "def lint(text, mode): return {'passed': True}",
    ],
)
def test_missing_or_invalid_ste_fails_closed(tmp_path, monkeypatch, source):
    script = tmp_path / "ste-lint.py"
    if source:
        script.write_text(source)
    monkeypatch.setenv("STE_LINT_SCRIPT", str(script))
    assert rules("Fix it.", "ticket") == {"STE_LINT_UNAVAILABLE"}


def test_missing_default_ste_fails_closed(tmp_path, monkeypatch):
    monkeypatch.delenv("STE_LINT_SCRIPT", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    result = lint.lint_text("Fix it.", channel="pr", repo_root=tmp_path / "repo")
    assert result["violations"][0]["rule"] == "STE_LINT_UNAVAILABLE"
    assert not result["passed"]


@pytest.mark.parametrize("passed,dashes,total", [(False, 0, 0), (True, 1, 0), (True, 0, 1)])
def test_ste_requires_all_signals(tmp_path, monkeypatch, passed, dashes, total):
    script = tmp_path / "ste-lint.py"
    data = {"passed": passed, "em_dash(slop-marker)": dashes, "total": total}
    script.write_text(f"def lint(text, mode):\n    assert mode == 'flavored'\n    return {data!r}\n")
    monkeypatch.setenv("STE_LINT_SCRIPT", str(script))
    assert rules("Fix it.", "pr") == {"STE_LINT_FAILED"}


def run_cli(*args, text=""):
    return subprocess.run([CLI, *args], input=text, text=True, capture_output=True)


def test_invalid_ste_cannot_corrupt_cli_json(tmp_path, monkeypatch):
    script = tmp_path / "ste-lint.py"
    script.write_text("print('no lint function')\n")
    monkeypatch.setenv("STE_LINT_SCRIPT", str(script))
    result = run_cli("--channel", "ticket", "--json", text="Fix it.")
    assert result.returncode == 1
    assert json.loads(result.stdout)["violations"][0]["rule"] == "STE_LINT_UNAVAILABLE"


def test_cli_input_output_and_status(tmp_path):
    clean = run_cli("--channel", "slack", "--stdin", "--check", text="Ship it.")
    assert clean.returncode == 0
    assert clean.stdout == "PASS channel=slack words=2 sentences=1\n"
    path = tmp_path / "draft.md"
    path.write_text("Hello.\nDelve \u2014 now.")
    bad = run_cli("--channel", "comment", "--file", path, "--json")
    assert bad.returncode == 1
    result = json.loads(bad.stdout)
    assert not result["passed"] and not result["ok"]
    assert set(result) == {
        "ok",
        "passed",
        "channel",
        "words",
        "sentences",
        "paragraphs",
        "bullets",
        "violations",
        "ste",
    }
    for hit in result["violations"]:
        assert set(hit) == {"rule", "code", "match", "line", "message"}
        assert hit["line"] == 2
    plain = run_cli("--channel", "comment", text=path.read_text())
    assert plain.returncode == 1
    assert len(plain.stdout.splitlines()) == 2
    assert 'FAIL channel=comment words=3 sentences=2 line=2 rule=AI_SLOP match=Delve msg="' in plain.stdout
    assert "\u2014" not in plain.stdout + bad.stdout
    assert run_cli("--channel", "slack", "--check").returncode == 1
    assert run_cli("--channel", "slack", "--stdin", "--file", path).returncode == 2
    assert run_cli("--channel", "email", "--file", tmp_path / "absent").returncode == 2
    assert run_cli("--channel", "other").returncode == 2
    assert run_cli().returncode == 2
