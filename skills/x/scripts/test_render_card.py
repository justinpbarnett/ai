#!/usr/bin/env python3
"""Parity, compaction, and benchmark tests for scripts/render_card.py."""

from __future__ import annotations

import ast
import json
import re
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
RENDER_CARD_PATH = SCRIPT_DIR / "render_card.py"

sys.path.insert(0, str(SCRIPT_DIR))
import render_card  # noqa: E402

SCORECARD_SPEC: dict[str, Any] = {
    "template": "scorecard",
    "eyebrow": "SYSTEM BENCHMARK",
    "title": "Renderer Parity Verification",
    "subtitle": "16:9 scorecard layout with dot-matrix KPI and torus halftone pane.",
    "hero_stat": "99.9%",
    "hero_label": "PIXEL PARITY",
    "art_subject": "torus",
    "art_caption": "TORUS SUBJECT",
    "headers": ["Metric", "Baseline", "Optimized", "Delta"],
    "rows": [
        {
            "cells": ["Deck Wall Time", "4.38s", "0.86s", "-80.3%"],
            "highlight": "act",
            "strip": {"filled": 9, "total": 10, "tone": "act"},
        },
        {
            "cells": ["SVG Payload", "3,142 KB", "273 KB", "-91.3%"],
            "highlight": "act",
            "strip": {"filled": 10, "total": 10, "tone": "bright"},
        },
        {
            "cells": ["Third-Party Deps", "0", "0", "0"],
            "highlight": "alert",
        },
    ],
    "footer_kicker": "VERIFIED",
    "footer_text": "All 3 templates tested at exact 2x retina dimensions.",
    "watermark": "@justinpbarnett",
}

CHARTS_SPEC: dict[str, Any] = {
    "template": "charts",
    "eyebrow": "VISUALIZATION PARITY",
    "title": "Chart-First 16:9 Board Verification",
    "subtitle": "Diverging delta chart paired with procedural terrain dot-art.",
    "hero_stat": "-80%",
    "hero_label": "LATENCY DROP",
    "chart_title": "STAGE DELTA BREAKDOWN",
    "art_subject": "terrain",
    "art_caption": "TERRAIN RELIEF",
    "delta_chart": [
        {"label": "Browser startup", "value": "-80%", "pct": 80, "good": True},
        {"label": "SVG DOM nodes", "value": "-99%", "pct": 99, "good": True},
        {"label": "Raster paint", "value": "-42%", "pct": 42, "good": True},
        {"label": "IPC setup", "value": "+4%", "pct": -4, "good": False},
    ],
    "footer_kicker": "SIGNAL",
    "footer_text": "Charts template parity check at 1600x900 @ 2x DPR.",
    "watermark": "@justinpbarnett",
}

DECK_6SLIDE_SPEC: dict[str, Any] = {
    "template": "deck",
    "eyebrow": "PERF BENCHMARK",
    "watermark": "@justinpbarnett",
    "slides": [
        {
            "kind": "cover",
            "title": "Six-Slide Dot-Matrix Pipeline",
            "subtitle": "Measuring vertical deck latency, SVG geometry weight, and capture overhead.",
            "hero_stat": "5x",
            "hero_label": "DECK SPEEDUP",
            "art_subject": "torus",
            "art_caption": "3D TORUS HALFTONE SUBJECT",
            "callout": "Zero third-party Python dependencies. Pure stdlib + headless Chrome.",
        },
        {
            "kind": "step",
            "title": "Delta Impact by Subsystem",
            "subtitle": "Zero-centered diverging dot-matrix chart across six measured stages.",
            "delta_chart": [
                {"label": "Chrome cold boot", "value": "-72%", "pct": 72, "good": True},
                {"label": "SVG DOM nodes", "value": "-99%", "pct": 99, "good": True},
                {"label": "SVG payload", "value": "-91%", "pct": 91, "good": True},
                {"label": "HTML parse ms", "value": "-61%", "pct": 61, "good": True},
                {"label": "Memory peak", "value": "+18%", "pct": -18, "good": False},
                {"label": "CLI overhead", "value": "-5%", "pct": 5, "good": True},
            ],
            "callout": "Process startup dominates multi-slide wall-clock time.",
        },
        {
            "kind": "step",
            "title": "Baseline vs Candidate Throughput",
            "subtitle": "Paired dot-matrix bars comparing latency and payload weight.",
            "paired_bars": {
                "series_a": "Baseline (serial)",
                "series_b": "Optimized",
                "groups": [
                    {
                        "label": "6-slide total",
                        "a_val": 4.38,
                        "b_val": 0.86,
                        "max": 5.0,
                        "a_text": "4.38s",
                        "b_text": "0.86s",
                    },
                    {
                        "label": "SVG payload",
                        "a_val": 3142,
                        "b_val": 273,
                        "max": 3200,
                        "a_text": "3.14MB",
                        "b_text": "273KB",
                    },
                    {
                        "label": "DOM nodes",
                        "a_val": 45272,
                        "b_val": 270,
                        "max": 46000,
                        "a_text": "45.3k",
                        "b_text": "270",
                        "b_alert": False,
                    },
                ],
            },
        },
        {
            "kind": "step",
            "title": "Pareto Frontier: Latency vs Payload",
            "subtitle": "2D dot-lattice scatter mapping designs against baseline.",
            "scatter": {
                "x_min": 0,
                "x_max": 100,
                "y_min": 0,
                "y_max": 100,
                "x_label": "PAYLOAD COMPACTION (%)",
                "y_label": "SPEEDUP SCORE",
                "arrow": {"x1": 12, "y1": 18, "x2": 91, "y2": 85},
                "points": [
                    {"x": 12, "y": 18, "label": "Baseline", "sub": "serial CLI", "tone": "dim"},
                    {"x": 91, "y": 85, "label": "Pool+Path", "sub": "3-browser CDP", "tone": "act"},
                ],
            },
            "callout": "Combining geometry compaction with a reusable browser pool wins both axes.",
        },
        {
            "kind": "step",
            "title": "Topographic Ridge Relief",
            "subtitle": "Procedural dot-art terrain stress test with shaded halftone dots.",
            "art_subject": "terrain",
            "art_pitch": 5.5,
            "art_caption": "PROCEDURAL TERRAIN RELIEF (PITCH 5.5)",
            "bullets": [
                "Dense halftone meshes inflate raw SVG element counts dramatically.",
                "Grouping dots into compact grid-unit path strings slashes DOM nodes.",
                "Visual output stays indistinguishable at 2x retina resolution.",
            ],
        },
        {
            "kind": "step",
            "title": "Verification Checklist",
            "subtitle": "Summary metrics and dot-strip gauges for ship readiness.",
            "hero_stat": "100%",
            "hero_label": "CLI + VISUAL PARITY",
            "bars": [
                {"label": "Scorecard 1600x900", "value": "PASS", "filled": 10, "total": 10, "tone": "act"},
                {"label": "Charts 1600x900", "value": "PASS", "filled": 10, "total": 10, "tone": "act"},
                {"label": "Deck 1080x1920 (6x)", "value": "PASS", "filled": 10, "total": 10, "tone": "bright"},
            ],
            "callout": "Every template renders exact target dimensions cleanly.",
        },
    ],
}


def _png_dimensions(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert len(data) >= 24, f"PNG too small: {path}"
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"Invalid PNG signature: {path}"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def _run_cli(spec: dict[str, Any], out_path: Path, work_dir: Path, name: str) -> tuple[float, list[Path]]:
    spec_file = work_dir / f"{name}.json"
    spec_file.write_text(json.dumps(spec), encoding="utf-8")
    t0 = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, str(RENDER_CARD_PATH), str(spec_file), "--out", str(out_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    elapsed = time.perf_counter() - t0
    paths = [Path(line.strip()) for line in proc.stdout.splitlines() if line.strip()]
    return elapsed, paths


def test_stdlib_only_imports() -> None:
    tree = ast.parse(RENDER_CARD_PATH.read_text(encoding="utf-8"), filename=str(RENDER_CARD_PATH))
    allowed = set(sys.stdlib_module_names) | {"__future__"}
    non_stdlib: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top not in allowed:
                    non_stdlib.append(top)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            top = node.module.split(".")[0]
            if top not in allowed:
                non_stdlib.append(top)
    assert non_stdlib == [], f"Non-stdlib imports found: {non_stdlib}"


def test_svg_compaction_memoization_and_helpers() -> None:
    render_card.ambient_dot_backdrop_svg.cache_clear()
    render_card.halftone_wave_svg.cache_clear()
    render_card.procedural_dot_art_svg.cache_clear()
    render_card.dot_text_svg.cache_clear()

    assert render_card.dot_text_svg("   ") == ""
    assert render_card.diverging_delta_chart_svg([]) == ""
    assert render_card.paired_dot_bars_svg({}) == ""
    assert render_card.pareto_scatter_svg({}) == ""

    svg_re = re.compile(r"<svg\b[^>]*>.*?</svg>", re.DOTALL)
    elem_re = re.compile(r"<(?:circle|path|rect|line|ellipse|polygon|polyline|use|text)\b")
    total_svg_bytes = 0
    total_elements = 0
    slides = DECK_6SLIDE_SPEC["slides"]
    for idx, slide in enumerate(slides, start=1):
        doc = render_card._render_deck_slide_html(
            slide,
            index=idx,
            total=len(slides),
            deck_eyebrow=DECK_6SLIDE_SPEC["eyebrow"],
            watermark=DECK_6SLIDE_SPEC["watermark"],
        )
        svgs = svg_re.findall(doc)
        total_svg_bytes += sum(len(s.encode("utf-8")) for s in svgs)
        total_elements += sum(len(elem_re.findall(s)) for s in svgs)

    assert total_svg_bytes < 500_000, f"Expected compact deck SVG (<500KB), got {total_svg_bytes} bytes"
    assert total_elements < 1_000, f"Expected compact SVG elements (<1000), got {total_elements}"
    assert render_card.ambient_dot_backdrop_svg.cache_info().hits == len(slides) - 1
    assert render_card.halftone_wave_svg.cache_info().hits >= len(slides) - 1

    with tempfile.TemporaryDirectory(prefix="test_map_") as td:
        map_file = Path(td) / "sample.map.txt"
        map_file.write_text("123456789\n987654321\n", encoding="utf-8")
        art = render_card.halftone_from_map(map_file)
        assert art.startswith("<svg ") and "<path " in art and art.endswith("</svg>")


def test_validation_errors() -> None:
    with tempfile.TemporaryDirectory(prefix="test_err_") as td:
        out = Path(td) / "out.png"
        try:
            render_card.render_from_spec({"template": "unknown"}, out)
            raise AssertionError("Expected ValueError for unsupported template")
        except ValueError:
            pass
        try:
            render_card.render_from_spec({"template": "deck", "slides": []}, Path(td) / "deck")
            raise AssertionError("Expected ValueError for empty slides")
        except ValueError:
            pass


def test_all_templates_cli_dimensions_and_prefix() -> None:
    with tempfile.TemporaryDirectory(prefix="test_render_card_cli_") as td:
        work_dir = Path(td)

        sc_out = work_dir / "scorecard.png"
        _, sc_paths = _run_cli(SCORECARD_SPEC, sc_out, work_dir, "scorecard")
        assert sc_paths == [sc_out]
        assert sc_out.is_file() and sc_out.stat().st_size > 0
        assert _png_dimensions(sc_out) == (3200, 1800)

        ch_out = work_dir / "charts.png"
        _, ch_paths = _run_cli(CHARTS_SPEC, ch_out, work_dir, "charts")
        assert ch_paths == [ch_out]
        assert ch_out.is_file() and ch_out.stat().st_size > 0
        assert _png_dimensions(ch_out) == (3200, 1800)

        # File-prefix mode: --out /path/custom.png -> custom-01.png .. custom-06.png
        prefix_out = work_dir / "prefix_deck" / "custom.png"
        _, prefix_paths = _run_cli(DECK_6SLIDE_SPEC, prefix_out, work_dir, "deck_prefix")
        expected_prefix = [prefix_out.parent / f"custom-{i:02d}.png" for i in range(1, 7)]
        assert prefix_paths == expected_prefix, f"Prefix mismatch: {prefix_paths}"
        for p in prefix_paths:
            assert p.is_file() and p.stat().st_size > 0
            assert _png_dimensions(p) == (2160, 3840)

        # Single-slide deck with directory --out
        single_spec = {**DECK_6SLIDE_SPEC, "slides": [DECK_6SLIDE_SPEC["slides"][0]]}
        single_dir = work_dir / "single_deck"
        _, single_paths = _run_cli(single_spec, single_dir, work_dir, "deck_single")
        assert single_paths == [single_dir / "slide-01.png"]
        assert _png_dimensions(single_paths[0]) == (2160, 3840)


def test_deck_benchmark_median_timing() -> None:
    with tempfile.TemporaryDirectory(prefix="test_render_card_bench_") as td:
        work_dir = Path(td)
        # Warmup run
        _run_cli(DECK_6SLIDE_SPEC, work_dir / "warmup", work_dir, "deck_warmup")

        # 3 timed runs
        timings: list[float] = []
        for run_idx in range(3):
            out_dir = work_dir / f"run_{run_idx}"
            elapsed, paths = _run_cli(DECK_6SLIDE_SPEC, out_dir, work_dir, f"deck_{run_idx}")
            expected = [out_dir / f"slide-{i:02d}.png" for i in range(1, 7)]
            assert paths == expected, f"Slide order mismatch: {paths}"
            for p in paths:
                assert p.is_file() and p.stat().st_size > 0
                assert _png_dimensions(p) == (2160, 3840)
            timings.append(round(elapsed, 4))

        median_s = round(statistics.median(timings), 4)
        print(f"Deck 6-slide CLI benchmark (3 runs): timings={timings}s median={median_s}s")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("All render_card tests passed.")
