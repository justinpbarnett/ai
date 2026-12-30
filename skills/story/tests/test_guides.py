"""Verify the skill's reading paths without hitting external services."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class GuideTest(unittest.TestCase):
    def test_links_and_reachability(self):
        pending = [ROOT / "SKILL.md"]
        seen = set()
        while pending:
            guide = pending.pop()
            if guide in seen:
                continue
            seen.add(guide)
            body = guide.read_text(encoding="utf-8")
            for link in re.findall(r"\]\(([^)]+)\)", body):
                if link.startswith(("http://", "https://")):
                    continue
                with self.subTest(guide=guide.name, link=link):
                    name, _, anchor = link.partition("#")
                    dest = (guide.parent / name).resolve() if name else guide
                    self.assertTrue(dest.is_relative_to(ROOT) and dest.is_file())
                    if anchor:
                        headings = re.findall(
                            r"^#+ (.+)$", dest.read_text(encoding="utf-8"), re.M
                        )
                        self.assertIn(
                            anchor,
                            [
                                re.sub(r"[^\w -]", "", s.lower()).replace(" ", "-")
                                for s in headings
                            ],
                        )
                    if dest.suffix == ".md":
                        pending.append(dest)
        self.assertEqual(
            seen, {ROOT / "SKILL.md", *(ROOT / "references").rglob("*.md")}
        )
