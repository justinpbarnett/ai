import csv
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from blind import FIELDS, pack, score
from check import check


class ReadingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.manifest = root / "trials.json"
        self.out = root / "trial"
        self.key = self.out / "key.json"
        cases = []
        for n in range(5):
            item = {"id": f"secret-id-{n}", "brief": "Plain prompt."}
            for who in ("candidate", "control"):
                path = root / f"{who}_{n}.txt"
                path.write_text(
                    f"{n} prose {'left' if who == 'candidate' else 'right'}",
                    encoding="utf-8",
                )
                item[who] = path.name
            cases.append(item)
        self.manifest.write_text(json.dumps(cases), encoding="utf-8")

    def ballots(self, respond):
        files = sorted(self.out.glob("sheet-*/votes.csv"))
        for f in files:
            page = f.with_name("read.txt").read_text().split("========  ")[1:]
            with f.open("r", newline="") as stream:
                entries = list(csv.DictReader(stream))
            self.assertEqual(len(entries), len(page))
            with f.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=FIELDS)
                writer.writeheader()
                for row, item in zip(entries, page, strict=True):
                    self.assertTrue(item.startswith(row["ticket"]))
                    self.assertNotIn("secret-id", item)
                    self.assertNotIn("candidate", item)
                    self.assertNotIn("control_", item)
                    self.assertIn("Plain prompt.", item)
                    first = item.split("\n\nA\n\n")[1].split("\n\nB\n\n")[0]
                    row["choice"], row["recognized"] = respond(first)
                    writer.writerow(row)
        return files

    def test_order_and_scoring(self):
        pack(self.manifest, self.out, "preference", 4, seed=81)
        if os.name == "posix":
            self.assertEqual(self.key.stat().st_mode & 0o077, 0)
        self.assertFalse(any(self.out.glob("sheet-*/key.json")))
        choices = []

        def vote(first):
            choices.append(first)
            return ("A" if "left" in first else "B", "no")

        paths = self.ballots(vote)
        self.assertEqual(len(set(choices)), 10)
        self.assertTrue(all(choices.count(c) == 2 for c in set(choices)))
        tally = score(self.key, paths)
        self.assertEqual(tally["unrecognized"]["candidate"], 20)
        self.assertEqual(tally["unrecognized"]["control"], 0)

    def test_mirrored_reads_and_recognition(self):
        pack(self.manifest, self.out, "origin", 2, mirror=True, seed=81)

        def vote(first):
            if first.startswith("0"):
                return ("A", "yes" if "right" in first else "no")
            if first.startswith("1"):
                return ("A", "no")
            return ("A" if "right" in first else "B", "no")

        tally = score(self.key, self.ballots(vote))
        self.assertEqual(tally["ballots"], 20)
        self.assertEqual(tally["excluded_as_recognized"], 2)
        self.assertEqual(
            tally["unrecognized"], {"human": 6, "generated": 0, "changed": 2}
        )

    def test_matching_voice_with_shared_sample(self):
        cases = json.loads(self.manifest.read_text())
        sample = "An earlier page.\n\nThe second paragraph."
        (self.manifest.parent / "reference.txt").write_text(sample)
        for case in cases:
            case["sample"] = "reference.txt"
        self.manifest.write_text(json.dumps(cases))
        with (
            patch("narrate.shutil.which", return_value="/test"),
            patch("narrate.narrate", side_effect=lambda s: "spoken " + s) as sound,
        ):
            pack(self.manifest, self.out, "match", 2, mirror=True, seed=91, listen=True)
        self.assertEqual(sound.call_count, 11)
        for page in self.out.glob("sheet-*/listen.html"):
            html = page.read_text()
            self.assertNotIn("reference.txt", html)
            self.assertNotIn("secret-id", html)
            data = html.split('type="application/json">')[1].split("</script>")[0]
            packet = json.loads(data)
            self.assertEqual(packet["mode"], "match")
            book = page.with_name("read.txt").read_text()
            for case in packet["pairs"]:
                reference, a, b = case["text"]
                self.assertEqual(reference, sample)
                self.assertEqual(case["audio"], ["spoken " + t for t in case["text"]])
                self.assertIn(f"Sample\n\n{sample}\n\nA\n\n{a}\n\nB\n\n{b}", book)

        def vote(first):
            if first.startswith("0"):
                return "skip", "yes"
            if first.startswith("1"):
                return "A", "no"
            return ("A" if "left" in first else "B", "no")

        tally = score(self.key, self.ballots(vote))
        self.assertEqual(tally["unrecognized"], {"other": 0, "match": 6, "changed": 2})
        self.assertEqual(tally["excluded_as_recognized"], 2)
        with self.assertRaises(ValueError):
            score(self.key, self.ballots(lambda _: ("tie", "no")))

    def test_hidden_match_requires_independent_reference(self):
        cases = json.loads(self.manifest.read_text())
        with self.assertRaisesRegex(ValueError, "sample"):
            pack(self.manifest, self.out, "match", 1)
        for target in (cases[0]["control"], cases[-1]["candidate"]):
            for case in cases:
                case["sample"] = target
            self.manifest.write_text(json.dumps(cases))
            with self.assertRaisesRegex(ValueError, "reused"):
                pack(self.manifest, self.out, "match", 1)
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            pack(self.manifest, self.out, "preference", 1)
        self.assertFalse(self.out.exists())

    def test_ties_and_failures(self):
        pack(self.manifest, self.out, "preference", 1)
        tally = score(
            self.key,
            self.ballots(lambda s: ("tie" if s.startswith("0") else "neither", "no")),
        )
        self.assertEqual(tally["unrecognized"]["neither"], 4)
        self.assertEqual(tally["unrecognized"]["tie"], 1)
        with self.assertRaises(FileExistsError):
            pack(self.manifest, self.out, "origin", 2)

    def test_invalid_returns(self):
        pack(self.manifest, self.out, "origin", 2)
        files = self.ballots(lambda _: ("a", "no"))
        for bad in [files[:1], files + files]:
            with self.assertRaises(ValueError):
                score(self.key, bad)
        for response in [("tie", "no"), ("", "no"), ("B", "maybe"), ("neither", "yes")]:
            with self.assertRaises(ValueError):
                score(self.key, self.ballots(lambda _, r=response: r))

    def test_recognition_can_skip(self):
        pack(self.manifest, self.out, "origin", 1)
        tally = score(self.key, self.ballots(lambda _: ("skip", "yes")))
        self.assertEqual(tally["excluded_as_recognized"], 5)
        self.assertFalse(any(tally["unrecognized"].values()))
        with self.assertRaises(ValueError):
            score(self.key, self.ballots(lambda _: ("skip", "no")))

    def test_same_passage(self):
        rows = json.loads(self.manifest.read_text())
        rows[0]["control"] = rows[0]["candidate"]
        self.manifest.write_text(json.dumps(rows))
        with self.assertRaises(ValueError):
            pack(self.manifest, self.out, "preference", 2)
        self.assertFalse(self.out.exists())

    def test_listening_pages(self):
        # A literal script tag in a passage must not execute or break the packet.
        (self.manifest.parent / "control_1.txt").write_text(
            "We read </script><script> aloud."
        )
        with (
            patch("narrate.shutil.which", return_value="/test"),
            patch("narrate.narrate", side_effect=lambda s: "spoken " + s) as sound,
        ):
            pack(self.manifest, self.out, "preference", 2, seed=42, listen=True)
        self.assertEqual(sound.call_count, 10)
        order = {}
        sheets = sorted(self.out.glob("sheet-*/listen.html"))
        self.assertEqual(len(sheets), 2)
        for page in sheets:
            html = page.read_text(encoding="utf-8")
            self.assertNotIn("secret-id", html)
            self.assertNotIn("control_1", html)
            self.assertNotIn("read </script>", html)
            payload = html.split('type="application/json">')[1].split("</script>")[0]
            packet = json.loads(payload)
            self.assertEqual(packet["mode"], "preference")
            with page.with_name("votes.csv").open() as f:
                tickets = [row["ticket"] for row in csv.DictReader(f)]
            self.assertEqual(tickets, [p["ticket"] for p in packet["pairs"]])
            for pair in packet["pairs"]:
                self.assertEqual(set(pair), {"ticket", "brief", "text", "audio"})
                self.assertEqual(pair["audio"], ["spoken " + t for t in pair["text"]])
                for i, text in enumerate(pair["text"]):
                    order.setdefault(text, []).append(i)
        self.assertEqual(len(order), 10)
        self.assertTrue(all(sorted(indices) == [0, 1] for indices in order.values()))

    def test_audio_failure_does_not_leave_partial_sheets(self):
        with patch("narrate.shutil.which", return_value=None):
            with self.assertRaisesRegex(ValueError, "macOS"):
                pack(self.manifest, self.out, "origin", 1, listen=True)
            self.assertFalse(self.out.exists())
            pack(self.manifest, self.out, "origin", 1)
            self.assertFalse(any(self.out.glob("sheet-*/listen.html")))


class ConstraintTest(unittest.TestCase):
    def test_change_exactly_one_span(self):
        edit = ("Rain. Nobody spoke. Noon.", "Nobody spoke.")
        self.assertFalse(check("Rain. Eve laughed. Noon.", replace_only=edit)[1])
        for text in (
            edit[0],
            "Rain.  Noon.",
            "Rain! Eve laughed. Noon.",
            "Rain. Eve laughed. Noon?",
        ):
            with self.subTest(text=text):
                self.assertTrue(check(text, replace_only=edit)[1])
        self.assertFalse(
            check("A new end.", replace_only=("A bad end.", "bad end."))[1]
        )
        self.assertTrue(check("abab", replace_only=("abaXbab", "X"))[1])
        for old in ["", "missing", "aa"]:
            with self.assertRaises(ValueError):
                check("abc", replace_only=("aaa", old))

    def test_shared_details_in_each_version(self):
        text = "I sent £8.\r\nI kept the change.\r\n \r\n\r\nShe sent £8."
        _, issues = check(text, paragraphs=2, keep_each=["sent", "£8"])
        self.assertFalse(issues)
        # Two copies in one paragraph cannot compensate for a missing detail.
        text = "£8, yes, £8.\n\nEight pounds."
        self.assertEqual(
            check(text, paragraphs=2, keep_each=["£8"])[1],
            ["Paragraph 2 missing protected text 1"],
        )
        self.assertTrue(check("One\nwrapped line", paragraphs=2)[1])
        with self.assertRaises(ValueError):
            check(text, paragraphs=0)
        with self.assertRaises(ValueError):
            check(text, keep_each=[""])

    def test_requested_sections_and_excluded_text(self):
        text = "Book 1\nI liked Book 3.\nBook 2\nTom left."
        _, issues = check(text, count_lines=[(2, r"Book \d+")], avoid=["Nell"])
        self.assertFalse(issues)
        _, issues = check(text, count_lines=[(3, r"Book \d+")], avoid=["Tom"])
        self.assertEqual(len(issues), 2)
        with self.assertRaises(ValueError):
            check(text, count_lines=[(-1, ".+")])
        with self.assertRaises(ValueError):
            check(text, avoid=[""])

    def test_locked_text_and_range(self):
        text = "  No go.\n“It’s me.”\nBirch.\n"
        self.assertEqual(
            check(
                text,
                minimum=5,
                maximum=5,
                first="No go.",
                last="Birch.",
                keep=["It’s me."],
            ),
            (5, []),
        )
        _, problems = check(
            text, maximum=4, first="No, go.", last="birch.", keep=["It's me."]
        )
        self.assertEqual(len(problems), 4)
        self.assertTrue(check(text, minimum=8)[1])
        self.assertTrue(check(" \n")[1])


if __name__ == "__main__":
    unittest.main()
