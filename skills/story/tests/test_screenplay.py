"""Exercise the optional exporter through its normal uv entry point."""

import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STYLED = """INT. CABIN - NIGHT

An *old* postcard.
Two lines of print.

REMY (O.S.)
(a whisper)
Don’t **tear** it.

VIC
I won't.

SAL ^
I will.
"""


@unittest.skipUnless(shutil.which("uv"), "Screenplay export requires uv")
class ExportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def export(self, source, output, *args, error=None):
        path = self.root / "scene.fountain"
        path.write_text(source, encoding="utf-8")
        destination = self.root / output
        result = subprocess.run(
            ["uv", "run", ROOT / "scripts/screenplay.py", path, destination, *args],
            capture_output=True,
            text=True,
        )
        self.assertEqual(path.read_text(encoding="utf-8"), source)
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
            self.assertFalse(destination.exists())
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            return destination

    def test_worked_adaptation(self):
        guide = (ROOT / "references/screenwriting.md").read_text(encoding="utf-8")
        scene = re.search(r"```fountain\n(.*?)```", guide, re.S)[1]
        constraints = ["--scenes", "2", "--line", "NELL", "From the funny bit."]
        pdf = self.export(scene, "recital.pdf", *constraints, "--max-pages", "1")
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF-"))
        doc = ET.parse(self.export(scene, "recital.fdx", *constraints))
        self.assertEqual(len(doc.findall(".//Paragraph[@Type='Scene Heading']")), 2)
        self.assertEqual(
            doc.findtext(".//Paragraph[@Type='Parenthetical']/Text"),
            "(whispering to Kit)",
        )

    def test_styled_runs_and_simultaneous_dialogue(self):
        doc = ET.parse(
            self.export(STYLED, "scene.fdx", "--line", "REMY (O.S.)", "Don’t tear it.")
        )
        self.assertEqual(doc.findtext(".//Text[@Style='Bold']"), "tear")
        self.assertEqual(
            len(doc.findall(".//DualDialogue/Paragraph[@Type='Character']")), 2
        )
        self.export(STYLED, "scene.pdf")

    def test_wrong_roles_counts_and_markup_stop_delivery(self):
        self.export(
            STYLED, "wrong.fdx", "--line", "VIC", "Don’t tear it.", error="speaker"
        )
        self.export(STYLED, "count.pdf", "--scenes", "2", error="scene headings")
        self.export("```fountain\n" + STYLED + "```", "bad.pdf", error="fences")

    def test_check_only_stdin(self):
        args = [
            "uv",
            "run",
            ROOT / "scripts/screenplay.py",
            "-",
            "--heading",
            "EXT. STATION - DAY",
            "--heading",
            "INT. OFFICE - DAY",
            "--line",
            "HAL",
            "Next!",
        ]
        draft = "EXT. STATION - DAY\n\nHAL\nNext!\n\nINT. OFFICE - DAY\n\n"
        for extra, problem in (
            ("The door opens.", None),
            ("", "no action"),
            ("Nobody.\n\nEXT. MEADOW - DAY\n\nSnow.", "sequence"),
        ):
            result = subprocess.run(
                args, input=draft + extra, cwd=self.root, text=True, capture_output=True
            )
            if problem:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(problem, result.stderr)
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(list(self.root.iterdir()), [])

    def test_existing_file_is_untouched(self):
        path = self.root / "old.pdf"
        path.write_bytes(b"earlier delivery")
        result = subprocess.run(
            ["uv", "run", ROOT / "scripts/screenplay.py", "-", path],
            input=STYLED,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_bytes(), b"earlier delivery")

    def test_page_budget_and_lossy_conversions(self):
        scene = "INT. OFFICE - NIGHT #3#\n\nWait.\n\n===\n\nEXT. HILL - DAY\n\nGo."
        self.export(scene.replace("===\n\n", ""), "scene.fdx", error="scene numbers")
        self.export(scene.replace(" #3#", ""), "break.fdx", error="page breaks")
        self.export(scene, "over.pdf", "--max-pages", "1", error="limit")
        self.export(scene, "ok.pdf", "--max-pages", "2")
        titled = "Title: Alone\nAuthor: Alex\n\n" + STYLED
        self.export(titled, "title.fdx", error="title pages")
        self.export(titled, "title.pdf", "--max-pages", "2")
