"""Unit tests for skills/kaggle/scripts/score_round.py."""

from __future__ import annotations

import pytest
from score_round import RUBRICS, blind_entries, score_round, validate_weights


def test_builtin_rubrics_sum_to_one() -> None:
    for name, weights in RUBRICS.items():
        validated = validate_weights(weights)
        assert abs(sum(validated.values()) - 1.0) < 1e-6, name


def test_blind_entries_strips_identities_and_worktree_paths() -> None:
    subs = [
        {
            "competitor_id": "comp-1",
            "model": "neon",
            "branch": "b1",
            "worktree_path": "/tmp/swarm-comp-1",
            "summary": "approach 1",
        },
        {
            "competitor_id": "comp-2",
            "model": "fable",
            "branch": "b2",
            "worktree_path": "/tmp/swarm-comp-2",
            "summary": "approach 2",
        },
        {
            "competitor_id": "comp-3",
            "model": "pro",
            "branch": "b3",
            "worktree_path": "/tmp/swarm-comp-3",
            "summary": "approach 3",
        },
    ]
    res = blind_entries(subs, seed=42)
    assert set(res["key_map"].keys()) == {"Entry A", "Entry B", "Entry C"}
    assert set(res["key_map"].values()) == {"comp-1", "comp-2", "comp-3"}
    for item in res["blind_packet"]:
        assert "competitor_id" not in item
        assert "model" not in item
        assert "branch" not in item
        assert "worktree_path" not in item
        assert "summary" in item


def test_dq_gate_zeros_total_even_with_perfect_rubric_scores() -> None:
    payload = {
        "preset": "systems",
        "round": 1,
        "entries": [
            {
                "blind_id": "Entry A",
                "competitor_id": "comp-1",
                "dq_passed": False,
                "dq_reasons": ["pytest failed: 1 error"],
                "judge_scores": [
                    {
                        "judge": "neon",
                        "axes": {
                            "correctness": 10.0,
                            "architecture": 10.0,
                            "verification": 10.0,
                            "performance": 10.0,
                            "maintainability": 10.0,
                        },
                    }
                ],
            },
            {
                "blind_id": "Entry B",
                "competitor_id": "comp-2",
                "dq_passed": True,
                "judge_scores": [
                    {
                        "judge": "neon",
                        "axes": {
                            "correctness": 8.0,
                            "architecture": 8.0,
                            "verification": 8.0,
                            "performance": 8.0,
                            "maintainability": 8.0,
                        },
                    }
                ],
            },
        ],
    }
    res = score_round(payload)
    assert res["winner_reached"] is False
    assert res["leaderboard"][0]["blind_id"] == "Entry B"
    assert res["leaderboard"][0]["total_score"] == 8.0
    assert res["leaderboard"][1]["blind_id"] == "Entry A"
    assert res["leaderboard"][1]["dq"] is True
    assert res["leaderboard"][1]["total_score"] == 0.0


def test_hybrid_parallel_judges_combine_disjoint_axes_and_detect_winner() -> None:
    payload = {
        "preset": "hybrid",
        "round": 2,
        "entries": [
            {
                "blind_id": "Entry A",
                "competitor_id": "comp-2",
                "dq_passed": True,
                "previous_score": 8.2,
                "judge_scores": [
                    {
                        "judge": "neon",
                        "axes": {"correctness": 9.5, "architecture": 9.0, "verification": 9.0},
                    },
                    {
                        "judge": "fable",
                        "axes": {"visual_craft": 9.5, "responsive": 9.0, "interaction": 9.0},
                    },
                ],
            },
            {
                "blind_id": "Entry B",
                "competitor_id": "comp-1",
                "dq_passed": True,
                "previous_score": 8.0,
                "judge_scores": [
                    {
                        "judge": "neon",
                        "axes": {"correctness": 8.0, "architecture": 8.0, "verification": 8.0},
                    },
                    {
                        "judge": "fable",
                        "axes": {"visual_craft": 8.2, "responsive": 8.0, "interaction": 8.0},
                    },
                ],
            },
        ],
    }
    res = score_round(payload)
    assert res["winner_reached"] is True
    assert res["winner"]["competitor_id"] == "comp-2"
    assert res["winner"]["total_score"] == 9.22
    assert res["leaderboard"][1]["stalled"] is True
    assert "comp-2" not in res["blind_markdown"]
    assert "comp-2" in res["unmasked_markdown"]


def test_stall_detection_ignores_high_score_judge_noise_but_catches_unclosed_blockers() -> None:
    # Regression guard for Exp 1: 8.93 -> 8.91 (-0.02) near the 9.0 bar must NOT false-trigger stall reset.
    noise_res = score_round(
        {
            "preset": "cli",
            "round": 2,
            "entries": [
                {
                    "blind_id": "Entry A",
                    "competitor_id": "comp-2",
                    "dq_passed": True,
                    "previous_score": 8.93,
                    "judge_scores": [
                        {
                            "judge": "neon",
                            "axes": {"accuracy": 8.9, "ergonomics": 9.0, "tests": 8.9, "footprint": 8.8},
                            "blockers": [],
                            "nits": ["minor polish"],
                            "unclosed_blockers": [],
                        }
                    ],
                }
            ],
        }
    )
    row = noise_res["leaderboard"][0]
    assert row["total_score"] == 8.91
    assert row["stalled"] is False
    assert row["nits"] == ["minor polish"]
    assert row["defects"] == ["minor polish"]

    # Repeated unclosed blockers >= 2 MUST still flag stall even above 8.6.
    blocker_res = score_round(
        {
            "preset": "cli",
            "round": 2,
            "entries": [
                {
                    "blind_id": "Entry A",
                    "competitor_id": "comp-2",
                    "dq_passed": True,
                    "previous_score": 8.80,
                    "judge_scores": [
                        {
                            "judge": "neon",
                            "axes": {"accuracy": 8.8, "ergonomics": 8.8, "tests": 8.8, "footprint": 8.8},
                            "blockers": ["bug 1", "bug 2"],
                            "unclosed_blockers": ["bug 1", "bug 2"],
                        }
                    ],
                }
            ],
        }
    )
    assert blocker_res["leaderboard"][0]["stalled"] is True


def test_rejects_out_of_range_or_missing_axes() -> None:
    with pytest.raises(ValueError, match="out of range"):
        score_round(
            {
                "preset": "cli",
                "entries": [
                    {
                        "blind_id": "Entry A",
                        "dq_passed": True,
                        "judge_scores": [
                            {
                                "judge": "neon",
                                "axes": {"accuracy": 11.0, "ergonomics": 8.0, "tests": 8.0, "footprint": 8.0},
                            }
                        ],
                    }
                ],
            }
        )

    with pytest.raises(ValueError, match="Missing judge scores"):
        score_round(
            {
                "preset": "cli",
                "entries": [
                    {
                        "blind_id": "Entry A",
                        "dq_passed": True,
                        "judge_scores": [{"judge": "neon", "axes": {"accuracy": 9.0}}],
                    }
                ],
            }
        )
