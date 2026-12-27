"""Channel rules and the executable outbound-lint contract."""

import json
import re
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


def test_packaged_writing_guides_are_reachable():
    """Check local references in the installed skill without fetching any source."""
    root = SCRIPTS.parent
    todo = [root / "SKILL.md"]
    visited = set()
    while todo:
        current = todo.pop()
        if current in visited:
            continue
        visited.add(current)
        source = current.read_text(encoding="utf-8")
        for path, fragment in re.findall(r"\]\(([\w./-]+\.md)(?:#([\w-]+))?\)", source):
            target = (current.parent / path).resolve()
            assert target.is_relative_to(root) and target.is_file(), path
            if fragment:
                headings = re.findall(
                    r"^#+ (.+)$", target.read_text(encoding="utf-8"), re.M
                )
                assert fragment in {name.lower().replace(" ", "-") for name in headings}
            todo.append(target)
    assert {root / "FORMATS.md", root / "TELLS.md"} <= visited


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
    "message",
    [
        "I'll be there at 9 a.m. tomorrow. I can take the first shift. Does that help?",
        "It's in the U.S. report. I can't find it in the U.K. one. Can you check?",
        "I'll be there at 9 a.m. Can I take the first shift? I'm free until noon.",
        'The dialog asks "Save changes?" I clicked Cancel. The file stayed open.',
        'I saw "Save changes?" in the dialog. I clicked Cancel. The file stayed open.',
    ],
)
def test_reply_sentences_follow_the_message(message):
    report = lint.lint_text(message, channel="comment")
    assert report["passed"] and report["sentences"] == 3
    assert rules(message + " Thanks!", "comment") == {"SENTENCE_BUDGET"}


@pytest.mark.parametrize("channel", ("slack", "comment"))
@pytest.mark.parametrize("time", ("9 a.m. ET", "4:30 p.m. PDT", "11 A.M. UTC"))
def test_time_zone_does_not_displace_a_follow_up_question(channel, time):
    text = f"Does {time} work? I thought we'd have the numbers by then. Is that still right?"
    result = lint.lint_text(text, channel=channel)
    assert result["passed"] and result["sentences"] == 3
    assert rules(text + " I can wait.", channel) == {"SENTENCE_BUDGET"}


@pytest.mark.parametrize("next_word", ("ETA", "Either", "Pat"))
def test_time_before_a_new_sentence_still_counts(next_word):
    text = f"I can stay until 9 a.m. {next_word} can wait. Can we talk? I'll call."
    assert rules(text, "slack") == {"SENTENCE_BUDGET"}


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


@pytest.mark.parametrize("channel", CASUAL)
@pytest.mark.parametrize(
    "text",
    [
        "I tried adding a letter but it still doesn't like the underscore.",
        "Can I use an underscore in a file name?",
        "I had to remove the trailing underscores.",
        "Did you mean a leading underscore?",
        "There are two underscores in that name.",
    ],
)
def test_underscore_as_a_character(text, channel):
    assert not rules(text, channel)
    assert not lint.scan_ai_slop(text)


def test_literal_underscore_does_not_hide_other_matches():
    text = "Use an\nunderscore.\nThese results underscore the risk.\nThis underscores why we need a deep dive."
    hits = lint.scan_ai_slop(text)
    assert [(v["rule"], v["match"], v["line"]) for v in hits] == [
        ("AI_SLOP", "underscore", 3),
        ("AI_SLOP", "underscores", 4),
        ("AI_SLOP", "deep dive", 4),
    ]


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


def test_email_can_put_each_destination_on_its_own_line():
    first = "A few people asked for the survey.\n\nhttps://example.org/poll"
    second = "You can leave feedback here.\n\nhttps://example.org/feedback"
    body = f"Hi all,\n\n{first}\n\n{second}\n\nThanks,\nPat"
    report = lint.lint_text(body, channel="email")
    inline = lint.lint_text(body.replace("\n\nhttps", " https"), channel="email")
    assert report["passed"] and report["paragraphs"] == 2
    assert report["words"] == inline["words"] == 18
    extra = lint.lint_text(f"{first}\n\n{second}\n\nThe poll closes today.", channel="email")
    assert [(x["rule"], x["line"]) for x in extra["violations"]] == [("PARAGRAPH_BUDGET", 9)]


@pytest.mark.parametrize(
    "last_block",
    [
        "url",
        "https://example.org/x closes today.",
        "https://example.org/x\nIt closes today.",
        "https://example.org/x\n\nhttps://example.org/y",
        "[Vote here](https://example.org/x)",
        "Read https://example.org/x",
        "`https://example.org/x`",
    ],
)
def test_email_link_exception_preserves_other_paragraphs(last_block):
    text = f"Can you come?\n\nPick a day.\n\n{last_block}"
    assert rules(text, "email") == {"PARAGRAPH_BUDGET"}


def test_link_spacing_only_affects_email_body_layout():
    link = "https://example.org/results?day=2026-12-25"
    assert lint.lint_text(link, channel="email")["paragraphs"] == 1
    assert lint.lint_text(f"Here it is.\n\n{link}", channel="comment")["paragraphs"] == 2
    assert rules("word " * 120 + "\n\n" + link, "email") == {"WORD_BUDGET"}
    assert rules(f"Please vote.\n\n- Monday\n\n{link}", "email") == {"PARAGRAPH_BUDGET"}


def test_email_can_separate_cited_sources_from_the_last_paragraph():
    intro = "Hi all,\n\nThe proposal [1] and mockup [2] are ready.\n\nPlease leave comments in the issue [3]."
    sources = "[1] https://example.org/proposal\n[2] = https://example.org/mockup\n[3]: https://example.org/issue"
    closing = "\n\nThanks,\nJo"
    tight, spaced = [
        lint.lint_text(intro + gap + sources + closing, channel="email")
        for gap in ("\n", "\n\n")
    ]
    assert spaced["passed"] and spaced["paragraphs"] == 2
    assert spaced["words"] == tight["words"] > lint.lint_text(intro + closing, channel="email")["words"]
    assert rules(intro + " word" * 110 + "\n\n" + sources, "email") == {"WORD_BUDGET"}
    assert lint.lint_text(intro + "\n\n" + sources, channel="comment")["paragraphs"] == 4


@pytest.mark.parametrize(
    "references",
    [
        "[2] https://example.org/uncited",
        "[1] https://example.org/source with comments",
        "[1] https://example.org/source\n[2] https://example.org/another",
        "[1] https://example.org/source\n[1] https://example.org/duplicate",
        "[1] https://example.org/source\n\nThis is another request.",
        "[1] https://example.org/source\nOne more thing.",
        "[1] url",
    ],
)
def test_email_uncited_links_and_prose_still_count_as_paragraphs(references):
    body = f"Look at the drawing [1].\n\nDoes it fit?\n\n{references}"
    assert rules(body, "email") == {"PARAGRAPH_BUDGET"}


def test_email_preserves_the_line_number_of_extra_prose_before_references():
    body = "Hi Jo,\n\nThe map [1] changed.\n\nCan you check it?\n\nI moved the pin.\n\n[1] https://example.org/map"
    report = lint.lint_text(body, channel="email")
    assert report["paragraphs"] == 3
    assert [(x["rule"], x["line"]) for x in report["violations"]] == [("PARAGRAPH_BUDGET", 7)]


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


@pytest.mark.parametrize(
    "greeting, signoff",
    [
        ("Hi Marta!", "Thanks again,\nAvery"),
        ("Hi Marta!", "Thanks.\n\nAvery Lee"),
        ("Hi Marta!", "Thanks!\nAvery"),
        ("Hi Marta!", "Thank you!\n\nÉlodie de la Cruz"),
        ("Hi,", "Thanks again.\nA. J. O'Neil"),
        ("Hi Marta!", "Thank you,\nAvery"),
        ("Hi,", "Greetings,\n\nLasse"),
        ("Hey, team!", "Best regards,\nAvery"),
        ("Good morning, Marta,", "All the best,\nAvery"),
        ("Dear Marta,", "Sincerely,\nAvery"),
        ("Dear Marta,", "Yours sincerely,\n\nAvery Lee"),
        ("Hi Marta,", "Warm regards,\nAvery"),
        ("Hello Marta,", "Kind regards, Avery"),
        ("Hi Marta,", "Warmly,\nAvery"),
        ("Hi Marta,", "Take care,\nAvery"),
        ("Hi Marta,", "Best wishes,\nAvery"),
        ("Hi Marta,", "With thanks, Avery"),
        ("Hi Marta,", "Thanks, A. J. O'Neil"),
        ("Hi Marta,", "Best,\nAvery Lee Jr."),
        ("Hi Marta,", "Best,\nAvery Lee, Jr."),
        ("Hi Marta,", "Thanks,\nAnne-Marie de la Cruz"),
        ("Hi Marta,", "Regards,\n\nAvery Lee"),
        ("Hi Marta,", "Take care,\n \nJo"),
        ("Hi Marta,", "Best,\n\nÉlodie de la Cruz"),
        ("Hi Marta,", "Best, jo"),
        ("Hi Marta,", "Thanks,\njo"),
    ],
)
def test_email_courtesies_do_not_displace_body_paragraphs(greeting, signoff):
    body = (
        "I don't have the room numbers yet.\n\nCan you send the handout without them?"
    )
    message = f"{greeting}\n\n{body}\n\n{signoff}"
    report = lint.lint_text(message, channel="email")
    assert report["passed"] and report["paragraphs"] == 2
    assert report["words"] == len(message.split())
    extra = message.replace(body, body + "\n\nI can fill them in on Tuesday.")
    assert rules(extra, "email") == {"PARAGRAPH_BUDGET"}


@pytest.mark.parametrize(
    "opening",
    ["Greetings fellow readers!", "Hello fellow contributors!", "Greetings, everyone!"],
)
def test_greeting_to_a_group_leaves_room_for_two_paragraphs(opening):
    text = f"{opening}\n\nWe've picked a book.\n\nWho's coming?"
    result = lint.lint_text(text, channel="email")
    assert result["passed"] and result["paragraphs"] == 2
    assert rules(text + "\n\nBring a pencil.", "email") == {"PARAGRAPH_BUDGET"}


@pytest.mark.parametrize("closing", ["Peace and Love,", "Pencils and Paper,"])
def test_paired_farewell_above_a_separate_full_signature(closing):
    body = "Greetings fellow readers!\n\nWe've picked a book.\n\nWho's coming?"
    end = f"\n\n{closing}\n\nAvery J. Lee"
    message = body + end
    result = lint.lint_text(message, channel="email")
    assert result["passed"] and result["paragraphs"] == 2
    assert result["words"] == len(message.split())
    extra = lint.lint_text(body + "\n\nBring a pencil." + end, channel="email")
    assert [(x["rule"], x["line"]) for x in extra["violations"]] == [
        ("PARAGRAPH_BUDGET", 7)
    ]
    assert rules("Hello!\n\n" + "book " * 116 + end, "email") == {"WORD_BUDGET"}
    assert rules(body + "\n\n- One" + end, "email") == {"PARAGRAPH_BUDGET"}


@pytest.mark.parametrize(
    "candidate",
    [
        "Please and thanks,\n\nAvery Lee",
        "Stop and wait,\n\nAvery Lee",
        "Stop and Wait,\n\nNext Friday",
        "Read and Sign,\n\nProject Brief",
        "Peace and Love,\n\nGive Me Space",
        "Peace and Love,\n\nWe can talk",
        "Peace and Love,\n\nFriday",
        "Peace and Love,\n\n3 PM",
        "Peace and Love,\n\nAvery Lee\nBring a pencil.",
        "Peace and Love,\n\n\nAvery Lee",
        "Peace and Love.",
        "Peace and Love,",
    ],
)
def test_paired_words_need_a_clear_signoff_and_name(candidate):
    text = "Hi,\n\nI can wait.\n\nAre you free?\n\n" + candidate
    assert "PARAGRAPH_BUDGET" in rules(text, "email")


def test_two_title_lines_without_a_salutation_still_count():
    text = "We've picked a book.\n\nWho's coming?\n\nPeace and Love,\n\nAvery J. Lee"
    assert lint.lint_text(text, channel="email")["paragraphs"] == 4


@pytest.mark.parametrize("opening", ["Hi, please save me a copy!", "Hey, please wait!"])
def test_email_opening_with_a_request_is_a_body_paragraph(opening):
    text = f"{opening}\n\nI'm out today.\n\nI can pick it up tomorrow."
    assert rules(text, "email") == {"PARAGRAPH_BUDGET"}


def test_email_signatures_in_scripts_without_uppercase_letters():
    body = "I'm out today.\n\nI can pick it up tomorrow."
    text = f"{body}\n\nRegards,\n\n王 小明"
    assert lint.lint_text(text, channel="email")["paragraphs"] == 2
    assert rules(f"Can you wait?\n\n{text}", "email") == {"PARAGRAPH_BUDGET"}


@pytest.mark.parametrize(
    "closing",
    [
        "Thanks, I'll bring the notes.",
        "Thank you, please keep the appointment",
        "Greetings,\nWe can wait",
        "Take care,\nI won't be there.",
        "Thanks, Jo\nPlease save me a seat",
        "With thanks,\nI'll ask Jo",
        "Thanks, I will",
        "Thanks, send me the link",
        "Thanks, Call me",
        "With thanks,\nCall me",
        "Regards,\nSee you Friday",
        "Thanks, 3 PM",
        "Thanks! Please save me a seat.",
        "Thanks.\nWe can help",
        "Thanks!\nCall me",
        "Thanks!\nwait",
        "Thanks.\n3 PM",
        "Thanks!\nAvery\nWait until noon.",
        "Thanks again!",
        "Monday",
    ],
)
def test_email_last_sentence_is_not_a_signature(closing):
    text = f"I can help.\n\nCan we meet at 10?\n\n{closing}"
    report = lint.lint_text(text, channel="email")
    assert report["paragraphs"] == 3
    assert [(v["rule"], v["line"]) for v in report["violations"]] == [
        ("PARAGRAPH_BUDGET", 5)
    ]


@pytest.mark.parametrize(
    "last_line",
    [
        "Please save me a seat",
        "We can meet",
        "I will",
        "3 PM",
        "Call me.",
        "See you Friday",
        "Jo\nLee",
    ],
)
def test_email_new_paragraph_after_courtesy_is_still_body(last_line):
    text = f"Can you wait?\n\nI'll be there soon.\n\nThanks,\n\n{last_line}"
    report = lint.lint_text(text, channel="email")
    assert report["paragraphs"] >= 3
    assert rules(text, "email") == {"PARAGRAPH_BUDGET"}


def test_signature_does_not_change_word_or_bullet_limits():
    words = "go " * 118 + "\n\nRegards,\n\nAvery Lee"
    assert rules(words, "email") == {"WORD_BUDGET"}
    lines = (
        "Please check these.\n\n- One\n- Two\n- Three\n- Four\n\nRegards,\n\nAvery Lee"
    )
    assert rules(lines, "email") == {"BULLET_WALL"}


@pytest.mark.parametrize(
    "signature",
    [
        "--\nAvery Lee",
        "-- \nA. B. Chen",
        "--\nÓscar de la Cruz",
        "Thanks,\n\n--\nAvery",
        "Thanks!\n-- \nAvery Lee",
        "Kind regards,\n--\nÓscar de la Cruz",
    ],
)
def test_email_signature_separator(signature):
    body = "I can arrive at noon.\n\nCould you cover the morning?"
    text = f"{body}\n\n{signature}"
    report = lint.lint_text(text, channel="email")
    assert report["passed"] and report["paragraphs"] == 2
    assert report["bullets"] == 0
    assert report["words"] > lint.lint_text(body, channel="email")["words"]
    assert rules(f"One more thing.\n\n{text}", "email") == {"PARAGRAPH_BUDGET"}


@pytest.mark.parametrize(
    "ending",
    [
        "--\nCall me",
        "--\nWe can help",
        "--\nSee you Friday",
        "--dry-run",
        "Thanks,\n--\nCall me",
        "Thank you for confirming.\n--\nAvery",
        "Thanks,\nPlease wait.\n--\nAvery",
        "Thanks,\n\n\n--\nAvery",
    ],
)
def test_email_separator_does_not_hide_prose_or_flags(ending):
    text = f"I can wait.\n\nAre you free?\n\n{ending}"
    assert "PARAGRAPH_BUDGET" in rules(text, "email")


def test_email_list_items_that_could_be_names_still_count():
    report = lint.lint_text("People\n\n- Ari\n- Andy\n- Drew\n- Cam", channel="email")
    assert report["bullets"] == 4
    assert [v["rule"] for v in report["violations"]] == ["BULLET_WALL"]


def test_named_signoff_keeps_source_lines_and_word_limit():
    text = "Hi,\n\nThanks for explaining.\n\nWe have enough time.\n\nOne more thing.\n\nGreetings,\n\nLasse"
    report = lint.lint_text(text, channel="email")
    assert report["paragraphs"] == 3
    assert [(v["rule"], v["line"]) for v in report["violations"]] == [
        ("PARAGRAPH_BUDGET", 7)
    ]
    assert rules("go " * 118 + "\n\nThank you,\nAvery", "email") == {"WORD_BUDGET"}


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


def test_pr_reply_and_description_use_different_checks():
    reply = "I've checked the preview. I haven't tried the export yet. Can you hold off on merging?"
    comment = run_cli("--channel", "comment", "--stdin", "--json", text=reply)
    assert comment.returncode == 0
    assert json.loads(comment.stdout)["ste"] is None
    description = run_cli("--channel", "pr", "--stdin", "--json", text=reply)
    assert description.returncode == 1
    assert json.loads(description.stdout)["ste"]["offenders"]["contraction"]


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
