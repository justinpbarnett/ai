"""Business-rule tests for the /shrink deterministic engine."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
ENGINE = SCRIPTS / "shrink_engine.py"

sys.path.insert(0, str(SCRIPTS))

import poly_scan  # noqa: E402


def run_cli(*args: str, cwd: Path) -> tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, str(ENGINE), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    return proc.returncode, proc.stdout, proc.stderr


def run_gate(
    root: Path,
    baseline: Path,
    *,
    lane: str = "prod",
    test_cmd: str = "true",
    allow_comment_only: bool = False,
    allow_split: bool = False,
    hypothesis: str = "",
    skip_format: bool = True,
) -> tuple[int, dict[str, Any]]:
    args = [
        "gate",
        str(root),
        "--lane",
        lane,
        "--baseline",
        str(baseline),
        "--test-cmd",
        test_cmd,
    ]
    if allow_comment_only:
        args.append("--allow-comment-only")
    if allow_split:
        args.append("--allow-split")
    if hypothesis:
        args.extend(["--hypothesis", hypothesis])
    if skip_format:
        args.append("--skip-format")
    rc, out, err = run_cli(*args, cwd=root)
    return rc, json.loads(out) if out.strip() else {"error": err}


class TestShrinkEngine(unittest.TestCase):
    def test_python_scan_metrics_and_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.py").write_text(
                "# SAFETY: keep bounds check intact\n"
                "def compute(x):\n"
                "    if x > 0:\n"
                "        if x > 10:\n"
                "            return x * 2\n"
                "    return x\n\n"
                "def _dead_helper(a):\n"
                "    return a + 1\n\n"
                "def wrap_compute(x):\n"
                "    return compute(x)\n\n"
                "def dup_a(items):\n"
                "    out = []\n"
                "    for item in items:\n"
                "        v = item.strip()\n"
                "        if v:\n"
                "            out.append(v.lower())\n"
                "    return out\n\n"
                "def dup_b(rows):\n"
                "    res = []\n"
                "    for row in rows:\n"
                "        val = row.strip()\n"
                "        if val:\n"
                "            res.append(val.lower())\n"
                "    return res\n",
                encoding="utf-8",
            )
            (root / "test_app.py").write_text(
                "from app import compute\n\n"
                "def test_security_auth_bypass():\n"
                "    assert compute(20) == 40\n\n"
                "def test_no_assert():\n"
                "    compute(5)\n\n"
                "def test_clone_one():\n"
                "    a, b, c = compute(1), compute(2), compute(3)\n"
                "    assert a + b + c == 6\n\n"
                "def test_clone_two():\n"
                "    x, y, z = compute(1), compute(2), compute(3)\n"
                "    assert x + y + z == 6\n",
                encoding="utf-8",
            )

            rc, out, err = run_cli("scan", str(root), "--json", "--top", "50", cwd=root)
            self.assertEqual(rc, 0, err)
            data = json.loads(out)
            kinds = {c["kind"] for c in data["candidates"]}
            self.assertGreater(data["metrics"]["prod_code_sloc"], 15)
            self.assertGreater(data["metrics"]["sum_cog_complexity"], 0)
            self.assertTrue(
                {
                    "dead_helper",
                    "shallow_wrapper",
                    "duplicate_block",
                    "weak_assertion_test",
                    "sibling_clone_test",
                }
                <= kinds
            )
            self.assertIn("test_app.py:test_security_auth_bypass", data["locked_tests"])

    def test_go_scan_excludes_comment_ast_and_overlapping_clones(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "go.mod").write_text(
                "module example.com/demo\n\ngo 1.24\n", encoding="utf-8"
            )
            prod = root / "pkg.go"
            prod.write_text(
                "package demo\n\n"
                "//raven-lint:allow no-direct-writefile\n"
                "// INVARIANT: positive values only\n"
                "func Compute(x int) int {\n"
                "\t// narrating note 1\n"
                "\t// narrating note 2\n"
                "\tif x > 0 {\n\t\tif x > 10 {\n\t\t\treturn x * 2\n\t\t}\n\t}\n"
                "\treturn x\n}\n\n"
                "func ManyAssigns() int {\n"
                "\ta := 1\n\tb := 2\n\tc := 3\n\td := 4\n\te := 5\n\tf := 6\n\tg := 7\n"
                "\treturn a + b + c + d + e + f + g\n}\n\n"
                "func deadHelper(v int) int { return v + 1 }\n"
                "func WrapCompute(x int) int { return Compute(x) }\n",
                encoding="utf-8",
            )
            (root / "pkg_fuzz_test.go").write_text(
                'package demo\n\nimport "testing"\n\n'
                "func FuzzCompute(f *testing.F) {\n"
                "\tf.Add(1)\n"
                "\tf.Fuzz(func(t *testing.T, n int) { _ = Compute(n) })\n}\n",
                encoding="utf-8",
            )
            (root / "pkg_test.go").write_text(
                'package demo\n\nimport "testing"\n\n'
                'func TestConcurrentHardening(t *testing.T) {\n\tif Compute(5) != 5 { t.Fatal("bad") }\n}\n'
                'func TestInlineCVE(t *testing.T) {\n\t// regression for CVE-2025-1234\n\tif Compute(2) != 2 { t.Fatal("bad") }\n}\n'
                "func TestEmpty(t *testing.T) {\n\tbounty := 5\n\t_ = Compute(bounty)\n}\n",
                encoding="utf-8",
            )

            base = root / ".shrink" / "baseline.json"
            rc, _, err = run_cli("baseline", str(root), "--out", str(base), cwd=root)
            self.assertEqual(rc, 0, err)
            snap = json.loads(base.read_text(encoding="utf-8"))
            kinds = {c["kind"] for c in snap["candidates"]}
            self.assertTrue(
                {"dead_helper", "shallow_wrapper", "weak_assertion_test"} <= kinds
            )
            # Overlapping sequential assignments must not produce fake duplicate_block clones
            self.assertNotIn("duplicate_block", kinds)
            # Domain identifier `bounty` in TestEmpty body must NOT lock it; inline CVE comment MUST lock TestInlineCVE
            self.assertEqual(snap["metrics"]["locked_test_count"], 3)
            self.assertIn("pkg_fuzz_test.go:FuzzCompute", snap["locked_tests"])
            self.assertIn("pkg_test.go:TestConcurrentHardening", snap["locked_tests"])
            self.assertIn("pkg_test.go:TestInlineCVE", snap["locked_tests"])
            self.assertNotIn("pkg_test.go:TestEmpty", snap["locked_tests"])
            # Deleting pure comments in Go must NOT drop ast_nodes -> blocked without --allow-comment-only
            prod.write_text(
                prod.read_text(encoding="utf-8").replace(
                    "\t// narrating note 1\n\t// narrating note 2\n", ""
                ),
                encoding="utf-8",
            )
            rc, verdict = run_gate(root, base, lane="prod")
            self.assertEqual(rc, 1)
            self.assertEqual(verdict["deltas"]["ast_nodes"], 0)
            rc, verdict = run_gate(root, base, lane="prod", allow_comment_only=True)
            self.assertEqual(rc, 0)
            self.assertEqual(verdict["verdict"], "KEEP")

    def test_gate_anti_golf_and_scoped_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "calc.py"
            src.write_text(
                "def score(a, b, c):\n"
                "    x = a + 1\n"
                "    y = b + 2\n"
                "    z = c + 3\n"
                "    t = x + y\n"
                "    u = t + z\n"
                "    return u\n",
                encoding="utf-8",
            )
            # Deliberately unformatted test file must NOT be touched by prod-lane canonical format
            test_orig = "def test_score( ):\n  assert  True\n"
            (root / "test_calc.py").write_text(test_orig, encoding="utf-8")
            base = root / ".shrink" / "baseline.json"
            self.assertEqual(
                run_cli("baseline", str(root), "--out", str(base), cwd=root)[0], 0
            )

            # Semicolon golf spikes density with 0 AST drop -> REVERT
            src.write_text(
                "def score(a, b, c):\n    x = a + 1; y = b + 2; z = c + 3; t = x + y; u = t + z; return u\n",
                encoding="utf-8",
            )
            rc, verdict = run_gate(root, base, lane="prod", skip_format=True)
            self.assertEqual(rc, 1)
            self.assertTrue(any("anti_golf" in r for r in verdict["reasons"]))

            # Valid prod shrink WITH formatting enabled must keep test_calc.py untouched and leave no .ruff_cache
            src.write_text(
                "def score(a, b, c):\n    return a + b + c + 6\n", encoding="utf-8"
            )
            rc, verdict = run_gate(root, base, lane="prod", skip_format=False)
            self.assertEqual(rc, 0, verdict)
            self.assertEqual(
                (root / "test_calc.py").read_text(encoding="utf-8"), test_orig
            )
            self.assertFalse((root / ".ruff_cache").exists())

    def test_gate_anti_collapse_checks_max_sloc_and_files_over_400(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            body_a = (
                ["def fa(x):"]
                + [f"    a{i} = x + {i}" for i in range(230)]
                + ["    return a0"]
            )
            body_b = (
                ["def fb(x):"]
                + [f"    b{i} = x + {i}" for i in range(230)]
                + ["    return b0"]
            )
            body_big = (
                ["def fbig(x):"]
                + [f"    z{i} = x + {i}" for i in range(520)]
                + ["    return z0"]
            )
            (root / "mod_a.py").write_text("\n".join(body_a) + "\n", encoding="utf-8")
            (root / "mod_b.py").write_text("\n".join(body_b) + "\n", encoding="utf-8")
            (root / "existing_big.py").write_text(
                "\n".join(body_big) + "\n", encoding="utf-8"
            )
            base = root / ".shrink" / "baseline.json"
            self.assertEqual(
                run_cli("baseline", str(root), "--out", str(base), cwd=root)[0], 0
            )

            # Even though existing_big is 522 SLOC, merging mod_a+mod_b creates a second >400 god file -> REVERT
            (root / "mod_b.py").unlink()
            merged = (
                body_a
                + ["", "def fb(x):"]
                + [f"    b{i} = x + {i}" for i in range(210)]
                + ["    return b0"]
            )
            (root / "mod_a.py").write_text("\n".join(merged) + "\n", encoding="utf-8")
            rc, verdict = run_gate(root, base, lane="prod")
            self.assertEqual(rc, 1)
            self.assertTrue(any("files_over_400" in r for r in verdict["reasons"]))

    def test_gate_lane_isolation_locked_weakening_bypass_and_directives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init"], cwd=root, capture_output=True, check=True)
            prod = root / "service.py"
            test = root / "test_service.py"
            prod.write_text(
                "# SAFETY: invariant check\n"
                "def run(x):\n"
                "    unused = 1  # noqa: F841\n"
                "    return x + 1\n\n"
                "def _dead():\n"
                "    return 42\n",
                encoding="utf-8",
            )
            test.write_text(
                "from service import run\n\n"
                "def test_security_invariant():\n"
                "    assert run(1) == 2\n\n"
                "def test_basic():\n"
                '    marker = "pytest.mark.skip"\n'
                "    assert marker and run(5) == 6\n",
                encoding="utf-8",
            )
            base = root / ".shrink" / "baseline.json"
            self.assertEqual(
                run_cli("baseline", str(root), "--out", str(base), cwd=root)[0], 0
            )
            self.assertIn(
                ".shrink/",
                (root / ".git" / "info" / "exclude").read_text(encoding="utf-8"),
            )
            self.assertFalse((root / ".gitignore").exists())
            # String literal containing pytest.mark.skip must NOT count as a skip marker
            base_test_meta = next(
                f
                for f in json.loads(base.read_text(encoding="utf-8"))["files"]
                if f["path"] == "test_service.py"
            )
            self.assertEqual(base_test_meta["skip_count"], 0)

            # Prod lane touching test file -> REVERT
            test.write_text(
                test.read_text(encoding="utf-8") + "\n# touched\n", encoding="utf-8"
            )
            rc, verdict = run_gate(root, base, lane="prod")
            self.assertEqual(rc, 1)
            self.assertTrue(any("lane_isolation" in r for r in verdict["reasons"]))

            # Restore test; delete directive in prod -> REVERT
            test.write_text(
                test.read_text(encoding="utf-8").replace("\n# touched\n", ""),
                encoding="utf-8",
            )
            prod.write_text("def run(x):\n    return x + 1\n", encoding="utf-8")
            rc, verdict = run_gate(root, base, lane="prod")
            self.assertEqual(rc, 1)
            self.assertTrue(any("directive_deleted" in r for r in verdict["reasons"]))

            # Keep directives, remove dead helper -> KEEP + ledger row
            prod.write_text(
                "# SAFETY: invariant check\ndef run(x):\n    unused = 1  # noqa: F841\n    return x + 1\n",
                encoding="utf-8",
            )
            rc, verdict = run_gate(
                root, base, lane="prod", hypothesis="delete dead helper"
            )
            self.assertEqual(rc, 0)
            self.assertIn(
                "delete dead helper",
                (root / ".shrink" / "results.tsv").read_text(encoding="utf-8"),
            )

            # Test lane: same-shape weakening (assert run(1)==2 -> assert noop(0)==0) MUST trigger locked_test_weakened
            self.assertEqual(
                run_cli("baseline", str(root), "--out", str(base), cwd=root)[0], 0
            )
            test.write_text(
                "import pytest\nfrom service import run\n\n"
                "def noop(x): return 0\n\n"
                "def test_security_invariant():\n"
                "    assert noop(0) == 0\n\n"
                "@pytest.mark.skip\n"
                "def test_basic():\n"
                "    pass\n",
                encoding="utf-8",
            )
            rc, verdict = run_gate(root, base, lane="test")
            self.assertEqual(rc, 1)
            self.assertTrue(
                any("locked_test_weakened" in r for r in verdict["reasons"])
            )
            self.assertTrue(any("test_skip_added" in r for r in verdict["reasons"]))

    def test_ts_scanner_optional_chaining_and_full_path_locks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sec_dir = root / "tests" / "auth"
            sec_dir.mkdir(parents=True)
            (root / "util.ts").write_text(
                "export const pick = (x?: { a?: number }): number => {\n"
                "  // @ts-ignore keep\n"
                "  return x?.a ?? 0;\n"
                "};\n",
                encoding="utf-8",
            )
            (sec_dir / "login.test.ts").write_text(
                'test("checks session", () => { expect(1).toBe(1); });\n',
                encoding="utf-8",
            )
            rc, out, err = run_cli("scan", str(root), "--json", cwd=root)
            self.assertEqual(rc, 0, err)
            data = json.loads(out)
            util = next(f for f in data["files"] if f["path"] == "util.ts")
            self.assertEqual(util["sum_cog_complexity"], 0)
            self.assertEqual(len(util["directives"]), 1)
            self.assertIn("tests/auth/login.test.ts", data["locked_files"])

    def test_template_literals_keep_their_expressions_visible(self) -> None:
        """Names inside `${...}` are real callers, not string content."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "diagram.ts").write_text(
                "function sanitizeId(value: string): string {\n"
                "  return value.replace(/x/g, '_');\n"
                "}\n"
                "\n"
                "function untouched(value: string): string {\n"
                "  return value;\n"
                "}\n"
                "\n"
                "export function render(step: { key: string }): string {\n"
                "  const id = `step_${sanitizeId(step.key)}`;\n"
                "  const wide = `outer${\n"
                "    wrapped(step.key)\n"
                "  }tail`;\n"
                "  return `${id}${wide}`;\n"
                "}\n",
                encoding="utf-8",
            )
            rc, out, err = run_cli("scan", str(root), "--json", cwd=root)
            self.assertEqual(rc, 0, err)
            data = json.loads(out)
            flagged = {
                c["symbol"] for c in data["candidates"] if c["kind"] == "dead_helper"
            }
            self.assertEqual(flagged, {"untouched"})
            cleaned = "\n".join(
                poly_scan._classify_source(
                    (root / "diagram.ts").read_text(encoding="utf-8"), "ts"
                )[5]
            )
            self.assertIn("sanitizeId", cleaned)
            self.assertIn("wrapped", cleaned)

    def test_vue_template_handlers_are_not_dead_helpers(self) -> None:
        """A component calls its own functions from the markup, not the script."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Card.vue").write_text(
                "<template>\n"
                "  <button @click=\"submitFileUpload\">{{ formatDate(stamp) }}</button>\n"
                "</template>\n"
                "\n"
                "<script setup lang=\"ts\">\n"
                "function formatDate(stamp: Date): string {\n"
                "  return stamp.toISOString();\n"
                "}\n"
                "\n"
                "function submitFileUpload(): void {\n"
                "  emit('submit');\n"
                "}\n"
                "</script>\n",
                encoding="utf-8",
            )
            rc, out, err = run_cli("scan", str(root), "--json", cwd=root)
            self.assertEqual(rc, 0, err)
            data = json.loads(out)
            flagged = {
                c["symbol"] for c in data["candidates"] if c["kind"] == "dead_helper"
            }
            self.assertEqual(flagged, set())

    def test_template_text_still_masks_and_tracks_across_lines(self) -> None:
        """A multi-line literal masks its prose and never leaks a comment."""
        src = (
            "const a = `first line//\n"
            "second line with /* not a comment */\n"
            "${helper()}\n"
            "`;\n"
            "const b = 'plain';\n"
        )
        _, _, _, _, cleaned, _, _ = poly_scan._classify_source(src, "ts")
        joined = "\n".join(cleaned)
        self.assertIn("helper()", joined)
        self.assertNotIn("second line", joined)
        self.assertNotIn("plain", joined)

    def test_mutate_check_python_go_edge_cases_and_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Python: tab-indented method + decorated nested def + pseudo-tested func + non-UTF8 output
            py_mod = root / "logic.py"
            py_orig = (
                "class Calc:\n"
                "\tdef guarded(self, x):\n"
                "\t\t@staticmethod\n"
                "\t\tdef inner(v):\n"
                "\t\t\treturn v * 3\n"
                "\t\treturn inner(x) if x > 0 else 0\n\n"
                "def pseudo_fn(x):\n"
                "    return x + 99 if x > 0 else -1\n"
            )
            py_mod.write_text(py_orig, encoding="utf-8")
            (root / "test_logic.py").write_text(
                "import sys, unittest\nfrom logic import Calc, pseudo_fn\n\n"
                "class T(unittest.TestCase):\n"
                "    def test_guarded(self):\n"
                "        sys.stdout.buffer.write(b'\\xff\\xfe')\n"
                "        self.assertEqual(Calc().guarded(4), 12)\n"
                "    def test_pseudo(self):\n"
                "        pseudo_fn(4)\n",
                encoding="utf-8",
            )
            cmd = f"{sys.executable} -m unittest discover -s ."
            rc, out, _ = run_cli(
                "mutate-check",
                str(py_mod),
                "--func",
                "Calc.guarded",
                "--test-cmd",
                cmd,
                cwd=root,
            )
            self.assertEqual(rc, 0, out)
            self.assertEqual(json.loads(out)["status"], "KILLED")
            self.assertEqual(py_mod.read_text(encoding="utf-8"), py_orig)

            rc, out, _ = run_cli(
                "mutate-check",
                str(py_mod),
                "--func",
                "pseudo_fn",
                "--test-cmd",
                cmd,
                cwd=root,
            )
            self.assertEqual(rc, 1, out)
            self.assertTrue(json.loads(out)["pseudo_tested"])
            self.assertEqual(py_mod.read_text(encoding="utf-8"), py_orig)

            # Timeout returns ERROR exit 2 (never false KILLED) and restores bytes
            rc, out, _ = run_cli(
                "mutate-check",
                str(py_mod),
                "--func",
                "pseudo_fn",
                "--test-cmd",
                "sleep 2",
                "--timeout",
                "1",
                cwd=root,
            )
            self.assertEqual(rc, 2, out)
            self.assertEqual(json.loads(out)["status"], "ERROR")
            self.assertEqual(py_mod.read_text(encoding="utf-8"), py_orig)

            # Go: parameter named `len` compiles cleanly under `if true` + catches pseudo-tested
            go_dir = root / "gpkg"
            go_dir.mkdir()
            (go_dir / "go.mod").write_text(
                "module example.com/mut\n\ngo 1.24\n", encoding="utf-8"
            )
            go_src = go_dir / "calc.go"
            go_orig = (
                "package mut\n\n"
                "func Guarded(len int) int {\n\tif len > 0 { return len * 3 }\n\treturn 0\n}\n\n"
                "func Pseudo(x int) int {\n\tif x > 0 { return x + 99 }\n\treturn -1\n}\n"
            )
            go_src.write_text(go_orig, encoding="utf-8")
            (go_dir / "calc_test.go").write_text(
                'package mut\n\nimport "testing"\n\n'
                'func TestCalc(t *testing.T) {\n\tif Guarded(4) != 12 { t.Fatal("bad") }\n\t_ = Pseudo(4)\n}\n',
                encoding="utf-8",
            )
            rc, out, err = run_cli(
                "mutate-check",
                str(go_src),
                "--func",
                "Guarded",
                "--test-cmd",
                "go test ./...",
                cwd=go_dir,
            )
            self.assertEqual(rc, 0, err + out)
            self.assertEqual(json.loads(out)["status"], "KILLED")
            self.assertEqual(go_src.read_text(encoding="utf-8"), go_orig)

            rc, out, err = run_cli(
                "mutate-check",
                str(go_src),
                "--func",
                "Pseudo",
                "--test-cmd",
                "go test ./...",
                cwd=go_dir,
            )
            self.assertEqual(rc, 1, err + out)
            self.assertTrue(json.loads(out)["pseudo_tested"])
            self.assertEqual(go_src.read_text(encoding="utf-8"), go_orig)

    def test_lock_mode_minimal_and_package_shards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            big = root / "pkg" / "big"
            small = root / "pkg" / "small"
            big.mkdir(parents=True)
            small.mkdir(parents=True)

            (big / "engine.py").write_text(
                "\n".join(f"def fn_{i}(x):\n    return x + {i}" for i in range(6))
                + "\n",
                encoding="utf-8",
            )
            (small / "tiny.py").write_text(
                "def tiny(x):\n    return x\n", encoding="utf-8"
            )
            py_test = big / "test_engine.py"
            py_test.write_text(
                "def test_security_helper():\n"
                "    assert 1 + 1 == 2\n\n"
                "# shrink:lock\n"
                "def test_pinned():\n"
                "    assert 2 + 2 == 4\n\n"
                "def test_cve_2026_0001():\n"
                "    assert True\n",
                encoding="utf-8",
            )
            (small / "engine_test.go").write_text(
                'package small\n\nimport "testing"\n\n'
                "func TestSecurityHelper(t *testing.T) {\n"
                '\tif 1 != 1 { t.Fatal("x") }\n'
                "}\n\n"
                "// shrink:lock\n"
                "func TestPinned(t *testing.T) {\n"
                '\tif 2 != 2 { t.Fatal("y") }\n'
                "}\n\n"
                "func FuzzParse(f *testing.F) {\n"
                "\tf.Fuzz(func(t *testing.T, s string) { _ = s })\n"
                "}\n",
                encoding="utf-8",
            )
            (small / "ui.test.ts").write_text(
                'test("security helper", () => { expect(1).toBe(1); });\n'
                "// shrink:lock\n"
                'test("pinned ts", () => { expect(2).toBe(2); });\n',
                encoding="utf-8",
            )

            rc, out, err = run_cli("scan", str(root), "--json", cwd=root)
            self.assertEqual(rc, 0, err)
            std = json.loads(out)
            self.assertEqual(std["lock_mode"], "standard")
            std_locked = {t.split(":", 1)[-1] for t in std["locked_tests"]}
            self.assertEqual(
                std_locked,
                {
                    "test_security_helper",
                    "test_pinned",
                    "test_cve_2026_0001",
                    "TestSecurityHelper",
                    "TestPinned",
                    "FuzzParse",
                    "security helper",
                    "pinned ts",
                },
            )
            # Package shard summary is sorted by total SLOC descending
            pkgs = std["packages"]
            self.assertGreaterEqual(len(pkgs), 2)
            self.assertEqual(pkgs[0]["package"], "pkg/big")
            self.assertEqual(pkgs[1]["package"], "pkg/small")
            self.assertGreater(pkgs[0]["prod_code_sloc"], pkgs[1]["prod_code_sloc"])

            rc, out, err = run_cli(
                "scan", str(root), "--lock-mode", "minimal", "--json", cwd=root
            )
            self.assertEqual(rc, 0, err)
            minimal = json.loads(out)
            self.assertEqual(minimal["lock_mode"], "minimal")
            min_locked = {t.split(":", 1)[-1] for t in minimal["locked_tests"]}
            self.assertEqual(
                min_locked,
                {
                    "test_pinned",
                    "test_cve_2026_0001",
                    "TestPinned",
                    "FuzzParse",
                    "pinned ts",
                },
            )

            # Baseline persists lock_mode=minimal and gate inherits it automatically
            baseline = root / "baseline.json"
            rc, _, err = run_cli(
                "baseline",
                str(root),
                "--lock-mode",
                "minimal",
                "--out",
                str(baseline),
                cwd=root,
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(
                json.loads(baseline.read_text(encoding="utf-8"))["lock_mode"],
                "minimal",
            )

            # Deleting unlocked test_security_helper passes gate in inherited minimal mode
            py_test.write_text(
                "# shrink:lock\n"
                "def test_pinned():\n"
                "    assert 2 + 2 == 4\n\n"
                "def test_cve_2026_0001():\n"
                "    assert True\n",
                encoding="utf-8",
            )
            rc, report = run_gate(root, baseline, lane="test")
            self.assertEqual(rc, 0, report)

            # Deleting shrink:lock pinned test still fails LOCKED test check
            py_test.write_text(
                "def test_cve_2026_0001():\n    assert True\n",
                encoding="utf-8",
            )
            rc, report = run_gate(root, baseline, lane="test")
            self.assertEqual(rc, 1, report)
            self.assertTrue(
                any("locked_test_deleted" in r for r in report["reasons"]),
                report["reasons"],
            )

    def test_dead_internal_exports_and_test_only_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Go module root with internal/ + cmd/
            (root / "go.mod").write_text(
                "module example.com/app\n\ngo 1.24\n", encoding="utf-8"
            )
            (root / "cmd" / "app").mkdir(parents=True)
            (root / "internal" / "core").mkdir(parents=True)
            (root / "cmd" / "app" / "main.go").write_text(
                'package main\n\nimport "example.com/app/internal/core"\n\n'
                "func main() { _ = core.UsedExport(1) }\n",
                encoding="utf-8",
            )
            (root / "internal" / "core" / "core.go").write_text(
                "package core\n\n"
                "func UsedExport(x int) int { return x + 1 }\n"
                "func DeadExport(x int) int { return x + 2 }\n"
                "func TestOnlyExport(x int) int { return x + 3 }\n"
                "func testOnlyHelper(x int) int { return x + 4 }\n",
                encoding="utf-8",
            )
            (root / "internal" / "core" / "core_test.go").write_text(
                'package core\n\nimport "testing"\n\n'
                "func TestCore(t *testing.T) {\n"
                "\tif TestOnlyExport(1)+testOnlyHelper(1) == 0 { t.Fatal() }\n"
                "}\n",
                encoding="utf-8",
            )
            # Python multi-file app
            (root / "pyapp").mkdir()
            (root / "pyapp" / "lib.py").write_text(
                '__all__ = ["exported_api"]\n\n'
                "def route(fn):\n    return fn\n\n"
                "def used_fn(x):\n    return x + 1\n\n"
                "def dead_public(x):\n    return x + 2\n\n"
                "def test_only_public(x):\n    return x + 3\n\n"
                "def exported_api(x):\n    return x + 4\n\n"
                "@route\n"
                "def decorated_handler(x):\n    return x + 5\n",
                encoding="utf-8",
            )
            (root / "pyapp" / "caller.py").write_text(
                "from lib import used_fn\n\ndef main():\n    return used_fn(1)\n",
                encoding="utf-8",
            )
            (root / "pyapp" / "test_lib.py").write_text(
                "from lib import test_only_public\n\n"
                "def test_only():\n    assert test_only_public(1) == 4\n",
                encoding="utf-8",
            )

            rc, out, err = run_cli("scan", str(root), "--top", "50", "--json", cwd=root)
            self.assertEqual(rc, 0, err)
            cands = {(c["kind"], c["symbol"]) for c in json.loads(out)["candidates"]}
            self.assertIn(("dead_internal_export", "DeadExport"), cands)
            self.assertIn(("test_only_symbol", "TestOnlyExport"), cands)
            self.assertIn(("test_only_symbol", "testOnlyHelper"), cands)
            self.assertNotIn(("dead_internal_export", "UsedExport"), cands)
            self.assertIn(("dead_internal_export", "dead_public"), cands)
            self.assertIn(("test_only_symbol", "test_only_public"), cands)
            self.assertNotIn(("dead_internal_export", "used_fn"), cands)
            self.assertNotIn(("dead_internal_export", "exported_api"), cands)
            self.assertNotIn(("dead_internal_export", "decorated_handler"), cands)

            # Scanning a single internal package without go.mod must NOT false-positive UsedExport
            rc, out, err = run_cli(
                "scan",
                str(root / "internal" / "core"),
                "--top",
                "50",
                "--json",
                cwd=root,
            )
            self.assertEqual(rc, 0, err)
            sub_kinds = {c["kind"] for c in json.loads(out)["candidates"]}
            self.assertNotIn("dead_internal_export", sub_kinds)

    def test_gate_allow_split_directive_move_and_report_plateau(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            part_a = (
                ["# SAFETY: preserve bounds check", "def part_a(x):"]
                + [f"    a{i} = x + {i}" for i in range(215)]
                + ["    return a0"]
            )
            part_b = (
                ["def part_b(x):"]
                + [f"    b{i} = x + {i}" for i in range(215)]
                + ["    return b0"]
            )
            (root / "big.py").write_text(
                "\n".join(part_a + [""] + part_b) + "\n", encoding="utf-8"
            )
            base = root / ".shrink" / "baseline.json"
            self.assertEqual(
                run_cli("baseline", str(root), "--out", str(base), cwd=root)[0], 0
            )

            # Split big.py into big.py + split_b.py, moving SAFETY directive and adding import overhead
            (root / "big.py").write_text(
                "from split_b import part_b\n\n" + "\n".join(part_a[1:]) + "\n",
                encoding="utf-8",
            )
            (root / "split_b.py").write_text(
                "# SAFETY: preserve bounds check\n" + "\n".join(part_b) + "\n",
                encoding="utf-8",
            )
            # Without --allow-split, small AST header overhead fails no_improvement
            rc, verdict = run_gate(root, base, lane="prod")
            self.assertEqual(rc, 1, verdict)
            self.assertTrue(any("no_improvement" in r for r in verdict["reasons"]))
            self.assertFalse(any("directive_deleted" in r for r in verdict["reasons"]))

            # With --allow-split, files_over_400 drops 1->0 and moved SAFETY directive passes
            rc, verdict = run_gate(root, base, lane="prod", allow_split=True)
            self.assertEqual(rc, 0, verdict)

            # Deleting the SAFETY directive during a split still fails directive_deleted
            (root / "split_b.py").write_text("\n".join(part_b) + "\n", encoding="utf-8")
            rc, verdict = run_gate(root, base, lane="prod", allow_split=True)
            self.assertEqual(rc, 1, verdict)
            self.assertTrue(any("directive_deleted" in r for r in verdict["reasons"]))

            # Report command computes summary + plateau after 2 consecutive <2% KEEP iterations
            ledger = root / ".shrink" / "results.tsv"
            ledger.write_text(
                "timestamp\tcommit\tlane\tverdict\tdelta_code_sloc\tdelta_ast_nodes\tdelta_comment_lines\tdelta_cog\thypothesis\treasons\n"
                "2026-12-04T00:00:00Z\tabc\tprod\tKEEP\t-2\t-5\t0\t0\ttiny1\t\n"
                "2026-12-04T00:01:00Z\tdef\tprod\tKEEP\t-2\t-4\t0\t0\ttiny2\t\n",
                encoding="utf-8",
            )
            rc, out, err = run_cli(
                "report",
                str(root),
                "--baseline",
                str(base),
                "--ledger",
                str(ledger),
                "--json",
                cwd=root,
            )
            self.assertEqual(rc, 0, err)
            rep = json.loads(out)
            self.assertEqual(rep["summary"]["files_over_400"]["before"], 1)
            self.assertEqual(rep["summary"]["files_over_400"]["after"], 0)
            self.assertTrue(rep["lanes"]["prod"]["plateau_reached"])
            self.assertEqual(rep["lanes"]["prod"]["keeps"], 2)

    def test_polyglot_csharp_vue_php_rust_and_brace_mutate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # CSharp prod, generated Designer file, and Allman-style tests
            (root / "Server").mkdir()
            (root / "Server.Tests").mkdir()
            (root / "Server" / "Trips.cs").write_text(
                "#pragma warning disable CS8618\n"
                "public class Trips\n"
                "{\n"
                "    public int ActiveCount(string? filter)\n"
                "    {\n"
                "        if (filter != null)\n"
                "        {\n"
                "            return filter.Length;\n"
                "        }\n"
                "        return 0;\n"
                "    }\n\n"
                "    private int UnusedHelper(int x)\n"
                "    {\n"
                "        return x + 1;\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "Server" / "Init.Designer.cs").write_text(
                "// <auto-generated />\npublic partial class Init {}\n",
                encoding="utf-8",
            )
            cs_test = root / "Server.Tests" / "TripsTests.cs"
            cs_test.write_text(
                "public class TripsTests\n"
                "{\n"
                "    // shrink:lock\n"
                "    [Fact]\n"
                "    public void PinnedInvariant()\n"
                "    {\n"
                "        Assert.Equal(1, 1);\n"
                "    }\n\n"
                "    [Fact]\n"
                "    public void NoAssertTest()\n"
                "    {\n"
                "        var x = 1 + 1;\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            # Vue SFC
            (root / "Client").mkdir()
            (root / "Client" / "Card.vue").write_text(
                "<template>\n  <div>{{ title }}</div>\n</template>\n"
                '<script setup lang="ts">\n'
                "function deadLocal(v: number) {\n  return v + 1;\n}\n"
                "export function label(n: number) {\n  if (n > 0) {\n    return 'ok';\n  }\n  return 'no';\n}\n"
                "</script>\n",
                encoding="utf-8",
            )
            # Rust + PHP
            (root / "src").mkdir()
            (root / "src" / "lib.rs").write_text(
                "#[allow(dead_code)]\n"
                "pub fn compute(x: i32) -> i32 {\n    if x > 0 { return x * 2; }\n    0\n}\n"
                "// shrink:lock\n"
                "#[test]\n"
                "fn locked_rust_test() {\n    assert_eq!(compute(2), 4);\n}\n",
                encoding="utf-8",
            )
            (root / "tests").mkdir()
            (root / "tests" / "AuthTest.php").write_text(
                "<?php\n"
                "// shrink:lock\n"
                "function testPinnedPhp() {\n    assert(true);\n}\n",
                encoding="utf-8",
            )

            rc, out, err = run_cli(
                "scan",
                str(root),
                "--lock-mode",
                "minimal",
                "--top",
                "50",
                "--json",
                cwd=root,
            )
            self.assertEqual(rc, 0, err)
            snap = json.loads(out)
            by_path = {f["path"]: f for f in snap["files"]}
            # Generated Designer.cs skipped; C#, Vue, Rust, PHP all scanned
            self.assertNotIn("Server/Init.Designer.cs", by_path)
            self.assertEqual(by_path["Server/Trips.cs"]["lang"], "csharp")
            self.assertEqual(by_path["Server/Trips.cs"]["func_count"], 2)
            self.assertEqual(by_path["Server/Trips.cs"]["sum_cog_complexity"], 1)
            self.assertTrue(by_path["Server.Tests/TripsTests.cs"]["is_test"])
            self.assertEqual(by_path["Client/Card.vue"]["lang"], "vue")
            self.assertEqual(by_path["src/lib.rs"]["lang"], "rust")
            self.assertEqual(by_path["tests/AuthTest.php"]["lang"], "php")

            cands = {(c["kind"], c["symbol"]) for c in snap["candidates"]}
            self.assertIn(("dead_helper", "UnusedHelper"), cands)
            self.assertIn(("dead_helper", "deadLocal"), cands)
            self.assertIn(("weak_assertion_test", "NoAssertTest"), cands)

            locked = set(snap["locked_tests"])
            self.assertIn("Server.Tests/TripsTests.cs:PinnedInvariant", locked)
            self.assertIn("src/lib.rs:locked_rust_test", locked)
            self.assertIn("tests/AuthTest.php:testPinnedPhp", locked)

            # C# skip marker added in test lane is blocked by gate
            base = root / ".shrink" / "baseline.json"
            self.assertEqual(
                run_cli(
                    "baseline",
                    str(root),
                    "--lock-mode",
                    "minimal",
                    "--out",
                    str(base),
                    cwd=root,
                )[0],
                0,
            )
            cs_test.write_text(
                cs_test.read_text(encoding="utf-8").replace(
                    "[Fact]\n    public void NoAssertTest()",
                    '[Fact(Skip = "flaky")]\n    public void NoAssertTest()',
                ),
                encoding="utf-8",
            )
            rc, verdict = run_gate(root, base, lane="test")
            self.assertEqual(rc, 1, verdict)
            self.assertTrue(any("test_skip_added" in r for r in verdict["reasons"]))

            # Brace mutate-check works on JS with node (KILLED vs SURVIVED + restores bytes)
            js_file = root / "math.js"
            js_orig = (
                "function guarded(x) {\n  if (x > 0) { return x * 3; }\n  return 0;\n}\n"
                "function pseudo(x) {\n  if (x > 0) { return x + 9; }\n  return -1;\n}\n"
                "module.exports = { guarded, pseudo };\n"
            )
            js_file.write_text(js_orig, encoding="utf-8")
            js_cmd = (
                f"node -e \"const m = require('{js_file}'); "
                'if (m.guarded(4) !== 12) process.exit(1); m.pseudo(4);"'
            )
            rc, out, err = run_cli(
                "mutate-check",
                str(js_file),
                "--func",
                "guarded",
                "--test-cmd",
                js_cmd,
                cwd=root,
            )
            self.assertEqual(rc, 0, err + out)
            self.assertEqual(json.loads(out)["status"], "KILLED")
            self.assertEqual(js_file.read_text(encoding="utf-8"), js_orig)

            rc, out, err = run_cli(
                "mutate-check",
                str(js_file),
                "--func",
                "pseudo",
                "--test-cmd",
                js_cmd,
                cwd=root,
            )
            self.assertEqual(rc, 1, err + out)
            self.assertTrue(json.loads(out)["pseudo_tested"])
            self.assertEqual(js_file.read_text(encoding="utf-8"), js_orig)

            # C# mutate-check generates valid Allman stub and restores bytes
            cs_file = root / "Server" / "Trips.cs"
            cs_orig = cs_file.read_text(encoding="utf-8")
            rc, out, err = run_cli(
                "mutate-check",
                str(cs_file),
                "--func",
                "ActiveCount",
                "--test-cmd",
                f"python3 -c \"import pathlib,sys; sys.exit(1 if 'return default!;' in pathlib.Path('{cs_file}').read_text() else 0)\"",
                cwd=root,
            )
            self.assertEqual(rc, 0, err + out)
            self.assertEqual(json.loads(out)["status"], "KILLED")
            self.assertEqual(cs_file.read_text(encoding="utf-8"), cs_orig)

    def test_god_files_do_not_starve_line_reducing_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Create 30 god files (>450 SLOC each) plus real dead/dup/wrapper/test candidates
            big_body = "\n".join(f"X_{i} = {i}" for i in range(460)) + "\n"
            for i in range(30):
                (root / f"big_{i:02d}.py").write_text(big_body, encoding="utf-8")

            dup_body = (
                "    a = x + 1\n"
                "    b = a * 2\n"
                "    c = b - 3\n"
                "    d = c + 4\n"
                "    e = d * 5\n"
                "    f = e - 6\n"
                "    return f + a + b\n"
            )
            (root / "hot.py").write_text(
                "\n".join(
                    f"def _dead_orphan_{i}(x):\n    return x * {i + 2}\n"
                    for i in range(10)
                )
                + "\n"
                + "\n".join(f"def dup_{i}(x):\n{dup_body}" for i in range(10))
                + "\n"
                + "\n".join(
                    f"def wrap_{i}(x):\n    return dup_0(x)\n" for i in range(10)
                ),
                encoding="utf-8",
            )
            (root / "test_hot.py").write_text(
                "from hot import dup_0\n\ndef test_weak():\n    dup_0(1)\n",
                encoding="utf-8",
            )

            rc, out, err = run_cli("scan", str(root), "--top", "25", "--json", cwd=root)
            self.assertEqual(rc, 0, err)
            data = json.loads(out)
            counts = data["candidate_counts_by_kind"]
            self.assertGreaterEqual(counts.get("god_file", 0), 30)
            self.assertGreaterEqual(counts.get("dead_helper", 0), 1)
            self.assertGreaterEqual(counts.get("duplicate_block", 0), 1)
            self.assertGreaterEqual(counts.get("shallow_wrapper", 0), 1)

            top_cands = data["candidates"]
            self.assertEqual(len(top_cands), 25)
            god_in_top = [c for c in top_cands if c["kind"] == "god_file"]
            self.assertLessEqual(len(god_in_top), 3, god_in_top)
            top_kinds = {c["kind"] for c in top_cands}
            self.assertTrue(
                {"dead_helper", "duplicate_block", "shallow_wrapper"}.issubset(
                    top_kinds
                ),
                top_kinds,
            )

            # --kind and --lane filters work deterministically
            rc, out, err = run_cli(
                "scan",
                str(root),
                "--kind",
                "duplicate_block",
                "--json",
                cwd=root,
            )
            self.assertEqual(rc, 0, err)
            dup_only = json.loads(out)["candidates"]
            self.assertTrue(dup_only)
            self.assertTrue(all(c["kind"] == "duplicate_block" for c in dup_only))

            rc, out, err = run_cli(
                "scan", str(root), "--lane", "test", "--json", cwd=root
            )
            self.assertEqual(rc, 0, err)
            test_only = json.loads(out)["candidates"]
            self.assertTrue(test_only)
            self.assertTrue(all(c["lane"] == "test" for c in test_only))

    def test_audit_prose_tiers_and_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Bloated AGENTS.md + duplicate CLAUDE.md + unenforced imperative rules
            (root / "AGENTS.md").write_text(
                "# Agents\n"
                "- Never import legacy_db directly.\n"
                "- Always sort keys before writing.\n"
                "- Must not shell out with raw strings.\n"
                "- Always run ruff lint before push.\n"
                + "\n".join(f"filler line {i}" for i in range(130))
                + "\n",
                encoding="utf-8",
            )
            (root / "CLAUDE.md").write_text(
                "# Claude\n" + "\n".join(f"rule {i}" for i in range(25)) + "\n",
                encoding="utf-8",
            )
            (root / "tmp").mkdir()
            (root / "tmp" / "overhaul-prompt.md").write_text(
                "# Old prompt\n", encoding="utf-8"
            )
            skill_dir = root / ".pi" / "skills" / "huge"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text("x" * 45_000, encoding="utf-8")

            rc, out, err = run_cli("audit-prose", str(root), "--json", cwd=root)
            self.assertEqual(rc, 0, err)
            rep = json.loads(out)
            self.assertEqual(rep["tiers"]["always_loaded"]["files"], 2)
            self.assertEqual(rep["tiers"]["on_demand"]["files"], 1)
            self.assertEqual(rep["tiers"]["throwaway"]["files"], 1)
            kinds = {f["kind"] for f in rep["findings"]}
            self.assertTrue(
                {
                    "always_loaded_bloat",
                    "duplicate_root_instructions",
                    "enforceable_prose_rules",
                    "stale_throwaway_prompt",
                    "large_on_demand_pack",
                }.issubset(kinds),
                kinds,
            )


if __name__ == "__main__":
    unittest.main()
