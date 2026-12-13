"""Offline IEEE-754 parity, invariance, and integration checks."""

import asyncio
import math
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import calibrate as cal  # noqa: E402
import wind_tunnel as wt  # noqa: E402
import windsim_kernel as kernel  # noqa: E402


@pytest.fixture(scope="module")
def native():
    if kernel._LIB is None:
        if not shutil.which("clang") or not shutil.which("make"):
            pytest.skip("Native parity requires clang and make")
        subprocess.run(["make", "-C", SCRIPTS / "csrc"], check=True)
        kernel._LIB = kernel._load_library()
    assert kernel._LIB is not None


def _numeric(summary):
    return {k: v for k, v in summary.items() if k not in ("elapsed_ms", "backend")}


@pytest.mark.parametrize("ticks", range(3))
def test_ieee754_scalar_deterministic_tick_oracle(native, ticks):
    rng = random.Random(42)
    for n in (1, 5, 12):
        base = {k: rng.random()**3 for k in kernel.ARCHES[:n]}
        eng = {k: rng.uniform(0.15, 1) for k in base}
        weights = {k: rng.random()**5 for k in base}
        expected = cal.compute_distribution_gate_metrics(
            base, cal.propagate_distribution_ticks(base, eng, ticks=ticks), archetype_weights=weights,
        )
        actual = kernel.monte_carlo_cascade(
            base, eng, weights, ticks=ticks, noise_sigma=0, n_simulations=37,
            backend="c", backend_mode=kernel.WINDSIM_BACKEND_SCALAR,
        )
        assert actual["backend"] == "c"
        for k, v in expected.items():
            for suffix in ("mean", "p10", "p50", "p90"):
                assert abs(actual[f"{k}_{suffix}"] - v) < 1e-6


def test_ieee754_weighted_decimal_midpoints(native):
    # Includes a weighted reach at 0.77175, sensitive to summation order.
    rng = random.Random(100)
    for t in range(1300):
        base = [rng.random() for _ in kernel.ARCHES]
        engagement = [rng.random() for _ in kernel.ARCHES]
        options = dict(ticks=t % 3, noise_sigma=0)
        python = kernel.monte_carlo_cascade(base, engagement, backend="python", **options)
        scalar = kernel.monte_carlo_cascade(base, engagement, backend="c", backend_mode=0, **options)
        assert _numeric(scalar) == _numeric(python)


@pytest.mark.parametrize("n", [1, 2, 3, 4, 11, 100])
def test_ieee754_exact_interpolated_quantile_bounds(native, n):
    args = ([0.8] * 12, [0.4] * 12)
    opts = dict(n_simulations=n, ticks=2, seed=57, noise_sigma=0.15)
    py = _numeric(kernel.monte_carlo_cascade(*args, backend="python", **opts))
    fast = _numeric(kernel.monte_carlo_cascade(*args, backend="c", **opts))
    assert max(abs(fast[k] - py[k]) for k in py) < 1e-6


@pytest.mark.parametrize("seed", [0, 2**64 - 1, 119])
def test_ieee754_stochastic_percentiles_thread_invariance(native, seed):
    rng = random.Random(seed)
    args = ([rng.random()**3 for _ in range(12)], [rng.random() for _ in range(12)])
    options = dict(seed=seed, ticks=2, n_simulations=137, noise_sigma=0.3)
    python = _numeric(kernel.monte_carlo_cascade(*args, backend="python", **options))
    scalar = _numeric(kernel.monte_carlo_cascade(*args, backend_mode=0, n_threads=1, **options))
    assert max(abs(python[k] - scalar[k]) for k in python) < 1e-6
    for count in (1, 2, 4, 8):
        neon = _numeric(kernel.monte_carlo_cascade(*args, backend_mode=1, n_threads=count, **options))
        assert neon == scalar
    assert scalar["effective_reach_p10"] < scalar["effective_reach_p90"]


def _fixture():
    rng = random.Random(78)
    fs = [{k: rng.random() for k in kernel.FEATURE_KEYS} for _ in range(13)]
    fs[1] = fs[2]
    return fs, [math.log1p(i * i) for i in range(13)], [math.log1p(i % 5) for i in range(13)]


@pytest.mark.parametrize("structural", [False, True])
def test_ieee754_scalar_score_and_coordinate_objective_oracle(native, structural):
    fs, lv, bm = _fixture()
    python = kernel.calibrate_weights_fast(fs, lv, bm, include_struct=structural, backend="python")
    for mode in (0, 1):
        native_fit = kernel.calibrate_weights_fast(fs, lv, bm, include_struct=structural, backend_mode=mode)
        w = native_fit["algo_weights"]
        assert max(abs(v - python["algo_weights"][k]) for k, v in w.items()) < 1e-6
        preds = [cal.compute_x_algo_score(f, w, include_struct=structural)["raw_score"] for f in fs]
        assert max(abs(x - y) for x, y in zip(preds, native_fit["raw_scores"])) < 1e-6
        penalty = sum((v - cal.DEFAULT_ALGO_WEIGHTS[k])**2 for k, v in w.items()) * 0.0015
        obj = (0.55 * cal.pearson_corr(preds, cal.average_ranks(lv))
               + 0.25 * cal.spearman_rank_corr(preds, lv)
               + 0.15 * cal.spearman_rank_corr(preds, bm)
               + 0.05 * cal.pearson_corr(preds, cal.average_ranks(bm)) - penalty)
        assert abs(native_fit["objective"] - obj) < 1e-6


def test_ieee754_bootstrap_bounds_and_thread_invariance(native):
    fs, lv, bm = _fixture()
    args = (fs[:9], lv[:9], bm[:9])
    opts = dict(holdout_features=fs[9:], holdout_lv=lv[9:], n_bootstrap=13, n_restarts=2, seed=344)
    oracle = kernel.bootstrap_calibrate_weights(*args, **opts, backend="python")
    scalar = kernel.bootstrap_calibrate_weights(*args, **opts, backend_mode=0, n_threads=1)
    assert set(oracle) == {*kernel.tunable_keys(True), "train_spearman", "holdout_spearman"}
    for key, ci in scalar.items():
        assert len(ci) == 3 and ci == sorted(ci)
        assert max(abs(x - y) for x, y in zip(ci, oracle[key])) < 1e-6
    for count in (1, 2, 4, 8):
        assert scalar == kernel.bootstrap_calibrate_weights(*args, **opts, backend_mode=1, n_threads=count)


def test_ieee754_fallback_on_missing_or_invalid_library(monkeypatch):
    def broken(*args):
        raise OSError("invalid library")

    monkeypatch.setattr(kernel.ct, "CDLL", broken)
    monkeypatch.setattr(kernel, "_LIB", kernel._load_library())
    for backend in ("auto", "c", "python"):
        result = kernel.monte_carlo_cascade([0] * 12, [1] * 12, n_simulations=5, backend=backend)
        assert result["backend"] == "python" and result["echo_chamber_risk_mean"] == 1
        fit = kernel.calibrate_weights_fast(*_fixture(), n_restarts=1, backend=backend)
        assert fit["backend"] == "python" and math.isfinite(fit["objective"])
    with pytest.raises(ValueError):
        kernel.monte_carlo_cascade([0] * 11, [1] * 12)
    with pytest.raises(ValueError):
        kernel.calibrate_weights_fast([[1] * 15], [1], [1])


def test_ieee754_profile_schema_and_bootstrap_bounds(native):
    posts = [dict(id=str(i), views=i * 25 + 10, likes=i, replies=0, reposts=0,
                  bookmarks=i % 4, text=f"Trial {i}") for i in range(12)]
    reactions = {str(i): [dict(ok=True, archetype=kernel.ARCHES[i], reaction={
        "p_like": 0.01 * i, "p_bookmark": 0.05 * (i % 4), "dwell_secs": 1.5 * i,
        "three_sec_decision": "stop_reading" if i > 3 else "scroll_past",
    })] for i in range(12)}
    plain = cal.fit_calibration_profile(posts, reactions, backend="python")
    assert "bootstrap_ci" not in plain
    fitted = cal.fit_calibration_profile(posts, reactions, backend="c", bootstrap_samples=5)
    intervals = fitted.pop("bootstrap_ci")
    assert fitted == plain
    for key in ("holdout_spearman", "train_spearman"):
        lo, mid, hi = intervals[key]
        assert -1.000001 <= lo <= mid <= hi <= 1.000001


def test_ieee754_cli_defaults_and_exposure_bounds():
    parser = wt.build_parser()
    for sub in ("diagnose", "ab", "hillclimb", "calibrate"):
        args = [sub, "input"]
        if sub == "calibrate":
            args += ["--profile-out", "out", "--bootstrap", "2"]
        default = parser.parse_args(args)
        assert default.monte_carlo == 0 and default.backend == "auto"
        opts = parser.parse_args([*args, "--monte-carlo", "17", "--backend", "python"])
        assert opts.monte_carlo == 17 and opts.backend == "python"
    assert opts.bootstrap == 2
    offline = cal._parse_args(["--posts", "p", "--sim-results", "r", "--profile-out", "o",
                               "--backend", "python", "--bootstrap", "5"])
    assert offline.bootstrap == 5 and offline.backend == "python"

    async def mock(**kwargs):
        return None, 0.0

    def evaluate(**kwargs):
        return asyncio.run(wt.evaluate_draft(
            "I measured latency.", wt.build_panel(12), api_key="", guard=wt.SpendGuard(1),
            call_fn=mock, seed=0, backend="python", monte_carlo=17, **kwargs,
        ))

    assert "monte_carlo" not in evaluate()["metrics"]
    for res in (evaluate(distribution_gate="heuristic"), evaluate(exposure_priors={kernel.ARCHES[0]: 0.9})):
        mc = res["distribution_gate"]["monte_carlo"]
        assert mc == res["metrics"]["monte_carlo"]
        assert mc["backend"] == "python" and mc["seed"] == 0 and mc["n_simulations"] == 17
        assert 0 <= mc["effective_reach_p10"] <= mc["effective_reach_mean"] <= 1
