"""Optional C99 kernels. Build with make -C scripts/csrc from the skill directory."""

from __future__ import annotations

import ctypes as ct
import math
import os
import random
import time
from collections.abc import Mapping
from pathlib import Path

import calibrate as cal

WINDSIM_BACKEND_SCALAR = 0
WINDSIM_BACKEND_NEON = 1
FEATURE_KEYS = (
    "stop_rate", "p_bookmark", "p_share_copy_link", "p_repost", "p_like", "p_reply",
    "p_quote_debate", "p_follow", "dwell_log", "p_quote_dunk", "p_negative", "p_ai_smell",
    "has_media", "is_article", "has_external_url", "scoped_engage_delta",
)
WEIGHT_KEYS = tuple(cal.DEFAULT_ALGO_WEIGHTS)
ARCHES = tuple(cal.DEFAULT_ARCHETYPE_WEIGHTS)
_SEGMENTS = sorted(set(cal.ARCHETYPE_TO_SEGMENT.values()))
_BRIDGE = [dict(cal.ARCHETYPE_BRIDGE_GRAPH[a]).get(b, 0.0) for a in ARCHES for b in ARCHES]
_METRICS = ("effective_reach", "for_you_drop_rate", "echo_chamber_risk", "bridged_reach_lift")
_MASK = (1 << 64) - 1


def _load_library():
    d, i, u = ct.POINTER(ct.c_double), ct.c_int, ct.c_uint64
    try:
        lib = ct.CDLL(str(Path(__file__).with_name("libwindsim.so").resolve()))
        lib.windsim_monte_carlo_cascade.argtypes = [
            d, d, d, ct.POINTER(i), d, i, i, u, ct.c_double, i, i, d,
        ]
        lib.windsim_calibrate_weights.argtypes = [
            i, d, d, d, d, d, d, i, i, d, u, i, i, i, d, d,
        ]
        return lib
    except (OSError, AttributeError):
        return None


_LIB = _load_library()


def _native(backend, mode):
    if backend not in ("auto", "c", "python") or mode not in (0, 1):
        raise ValueError("Invalid windsim backend or mode")
    return backend != "python" and _LIB is not None


def _count(n, minimum=1):
    if not isinstance(n, int) or not minimum <= n <= 2**31 - 1:
        raise ValueError(f"Expected integer in [{minimum}, 2147483647]")
    return n


def _threads(n):
    return _count(n if n is not None else min(16, os.cpu_count() or 1))


def _doubles(values):
    return (ct.c_double * len(values))(*values)


def _stream(seed, index, *, full_width=True):
    """SplitMix64 expansion followed by xoshiro256** (indices) or + (floats). Match the C stream by index."""
    x = seed + index
    state = []
    for _ in range(4):
        x = (x + 0x9E3779B97F4A7C15) & _MASK
        z = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & _MASK
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK
        state.append(z ^ (z >> 31))
    a, b, c, d = state
    while True:
        if full_width:
            r = (b * 5) & _MASK
            yield (((r << 7) | (r >> 57)) * 9) & _MASK
        else:
            yield (a + d) & _MASK
        t = (b << 17) & _MASK
        c ^= a
        d ^= b
        b ^= c
        a ^= d
        c ^= t
        d = ((d << 45) & _MASK) | (d >> 19)


def _percentiles(values, qs=(0.025, 0.5, 0.975)):
    ordered = sorted(values)
    result = []
    for q in qs:
        pos = (len(ordered) - 1) * q
        x = ordered[int(pos)]
        result.append(x + (pos - int(pos)) * (ordered[math.ceil(pos)] - x))
    return result


def _python_cascade(base, engagement, weights, segments, ticks, n, seed, sigma):
    largest = max(w for w, seg in zip(weights, segments) if seg >= 0)
    if largest > 1e300:
        weights = [max(1e-6, w) / largest * 1e300 if seg >= 0 else 0 for w, seg in zip(weights, segments)]
    if not sigma:
        prior = {a: base[i] for i, a in enumerate(ARCHES) if segments[i] >= 0}
        final = cal.propagate_distribution_ticks(prior, dict(zip(ARCHES, engagement)), ticks=ticks)
        metrics = cal.compute_distribution_gate_metrics(prior, final, archetype_weights=dict(zip(ARCHES, weights)))
        return [metrics[key] for key in _METRICS for _ in range(4)]

    eng = [max(0.0, e - 0.1) / 0.9 for e in engagement]
    edges = []
    for k, w in enumerate(_BRIDGE):
        i, j = divmod(k, 12)
        if w and segments[i] >= 0 and segments[j] >= 0 and eng[i] > 1e-6:
            edges.append((i, j, eng[i] * w * 0.65))
    weights = [max(1e-6, w) if seg >= 0 else 0 for w, seg in zip(weights, segments)]
    total = sum(weights)
    amplitude = sigma * math.sqrt(3)
    columns = [[], [], [], []]
    for idx in range(n):
        rng = _stream(seed, idx, full_width=False)

        def jitter():
            return max(0.0, 1 + amplitude * ((next(rng) >> 11) * 2**-52 - 1))

        p = [min(1.0, x * jitter()) for x in base]
        initial = sum(w * x for w, x in zip(weights, p)) / total
        for _ in range(ticks):
            survive = [1.0] * 12
            for i, j, edge in edges:
                spill = p[i] * edge * jitter()
                if p[i] > 1e-6 and spill > 1e-6:
                    survive[j] *= 1 - min(0.95, spill)
            p = [min(1.0, x + (1 - x) * (1 - s)) for x, s in zip(p, survive)]
        exposure = [0.0] * 6
        for w, seg, x in zip(weights, segments, p):
            exposure[seg] += w * x
        seen = sum(exposure)
        reach = min(1.0, seen / total)
        hhi = sum((x / seen)**2 for x in exposure) if seen > 1e-9 else 1.0
        columns[0].append(reach)
        columns[1].append(1 - reach)
        columns[2].append(min(1.0, max(0.0, (6 * hhi - 1) / 5)))
        columns[3].append(max(0.0, reach - initial))
    return [x for col in columns for x in (sum(col) / n, *_percentiles(col, (0.1, 0.5, 0.9)))]


def monte_carlo_cascade(
    base_p_shown, engagement_by_arch, archetype_weights=None, *, ticks=0,
    n_simulations=100_000, seed=20261208, noise_sigma=0.08, n_threads=None,
    backend="auto", backend_mode=WINDSIM_BACKEND_NEON,
):
    """Simulate a panel using mappings or canonical vectors and relative uniform jitter."""
    start = time.perf_counter()
    native = _native(backend, backend_mode)
    n, threads = _count(n_simulations), _threads(n_threads)
    if n_threads is None:
        # Small ranges cost more in pthread startup and scheduling than they save.
        threads = min(threads, max(1, n // 50_000))
    ticks = max(0, min(2, int(ticks)))
    seed &= _MASK
    if not math.isfinite(noise_sigma * math.sqrt(3)) or noise_sigma < 0:
        raise ValueError("noise_sigma must be finite and nonnegative")

    def vector(data, default=0.0):
        vals = [data.get(a, default) for a in ARCHES] if isinstance(data, Mapping) else list(data)
        if len(vals) != len(ARCHES) or not all(map(math.isfinite, vals)):
            raise ValueError("Expected 12 finite archetype values")
        return vals

    base = [max(0.0, min(1.0, x)) for x in vector(base_p_shown)]
    engagement = vector(engagement_by_arch)
    weights = vector(archetype_weights or cal.DEFAULT_ARCHETYPE_WEIGHTS, 0.08)
    segments = [
        -1 if isinstance(base_p_shown, Mapping) and a not in base_p_shown
        else _SEGMENTS.index(cal.ARCHETYPE_TO_SEGMENT[a]) for a in ARCHES
    ]
    if max(segments) < 0:
        values = [1.0] * 4 + [0.0] * 12
    elif native:
        values = (ct.c_double * 16)()
        error = _LIB.windsim_monte_carlo_cascade(
            _doubles(base), _doubles(engagement), _doubles(weights), (ct.c_int * 12)(*segments),
            _doubles(_BRIDGE), ticks, n, seed, noise_sigma, threads, backend_mode, values,
        )
        if error:
            raise OSError(error, os.strerror(error))
    else:
        values = _python_cascade(base, engagement, weights, segments, ticks, n, seed, noise_sigma)
    keys = [f"{metric}_{suffix}" for metric in _METRICS for suffix in ("mean", "p10", "p50", "p90")]
    return {
        "n_simulations": n, "seed": seed, **dict(zip(keys, values, strict=True)),
        "elapsed_ms": (time.perf_counter() - start) * 1000, "backend": "c" if native else "python",
    }


def tunable_keys(include_struct):
    return (*WEIGHT_KEYS[:11], "skip_exp", *(WEIGHT_KEYS[12:15] if include_struct else ()))


def _starts(base, keys, seed, count):
    """Use the legacy restart sequence for the original fit and all resamples."""
    rng = random.Random(seed)
    yield base.copy()
    for _ in range(1, count):
        w = base.copy()
        for key in keys:
            if key == "skip_exp":
                w[key] = rng.choice([0.0, 0.25, 0.5, 1.0])
            elif key in ("w_dunk", "w_article"):
                w[key] = rng.uniform(-4.0, 4.0)
            else:
                w[key] = max(0.0, base[key] * rng.uniform(0.3, 2.2) + rng.uniform(-0.2, 0.6))
        yield w


def _scores(features, weights, structural):
    return [cal.compute_x_algo_score(f, weights, include_struct=structural)["raw_score"] for f in features]


def objective(features, weights, base, lv_ranks, lbm_ranks, include_struct):
    preds = _scores(features, weights, include_struct)
    ranks = cal.average_ranks(preds)
    penalty = 0.0015 * sum((weights[k] - base[k])**2 for k in tunable_keys(include_struct))
    return (0.55 * cal.pearson_corr(preds, lv_ranks) + 0.25 * cal.pearson_corr(ranks, lv_ranks)
            + 0.15 * cal.pearson_corr(ranks, lbm_ranks) + 0.05 * cal.pearson_corr(preds, lbm_ranks) - penalty)


def _python_fit(features, vr, br, base, structural, starts):
    def evaluate(w):
        return objective(features, w, base, vr, br, structural)

    keys = tunable_keys(structural)
    best, score = base, evaluate(base)
    for start in starts:
        cur = start.copy()
        current = evaluate(cur)
        for scale in (0.5, 0.2, 0.08):
            for _ in range(2):
                for k in keys:
                    step = scale * max(1.0, abs(cur[k]))
                    for delta in (-step, step):
                        old = cur[k]
                        cur[k] += delta
                        if k == "skip_exp":
                            cur[k] = min(2.0, max(0.0, cur[k]))
                        elif k not in ("w_dunk", "w_article"):
                            cur[k] = max(0.0, cur[k])
                        candidate = evaluate(cur)
                        if candidate > current:
                            current = candidate
                        else:
                            cur[k] = old
        if current > score:
            best, score = cur, current
    return best, score


def _rows(features):
    rows = []
    for row in features:
        vals = [row.get(k, 0.0) for k in FEATURE_KEYS] if isinstance(row, Mapping) else row
        rows.append(dict(zip(FEATURE_KEYS, vals, strict=True)))
    return rows


def calibrate_weights_fast(
    features, tr_lv, tr_lbm, lv_ranks=None, lbm_ranks=None, baseline_weights=None, *,
    include_struct=True, n_restarts=20, seed=20261208, n_bootstrap=0, n_threads=None,
    backend="auto", backend_mode=WINDSIM_BACKEND_NEON, holdout_features=(), holdout_lv=(),
):
    """Fit weights on train only. Optional CIs evaluate each fit on fixed, original splits."""
    native = _native(backend, backend_mode)
    rows = _rows(features)
    n, threads = _count(len(rows)), _threads(n_threads)
    _count(n_bootstrap, 0)
    _count(n_restarts)
    vr = cal.average_ranks(tr_lv) if lv_ranks is None else lv_ranks
    br = cal.average_ranks(tr_lbm) if lbm_ranks is None else lbm_ranks
    if any(len(a) != n for a in (tr_lv, tr_lbm, vr, br)) or len(holdout_features) != len(holdout_lv):
        raise ValueError("Feature and target lengths must match")
    base = cal.DEFAULT_ALGO_WEIGHTS.copy()
    if baseline_weights is not None:
        base.update(baseline_weights if isinstance(baseline_weights, Mapping)
                    else dict(zip(WEIGHT_KEYS, baseline_weights, strict=True)))
    keys = tunable_keys(include_struct)
    if not all(math.isfinite(x) for row in rows for x in row.values()) or not all(
        math.isfinite(x) for column in (tr_lv, tr_lbm, vr, br, base.values(), holdout_lv) for x in column
    ):
        raise ValueError("Calibration inputs must be finite")
    starts = list(_starts(base, keys, seed, n_restarts))
    if native:
        scores = (ct.c_double * n)()
        fits = (ct.c_double * (18 * (1 + n_bootstrap)))()
        error = _LIB.windsim_calibrate_weights(
            n, _doubles([x for row in rows for x in row.values()]),
            *map(_doubles, (tr_lv, tr_lbm, vr, br, [base[k] for k in WEIGHT_KEYS])),
            include_struct, n_restarts, _doubles([w[k] for w in starts for k in WEIGHT_KEYS]),
            seed, n_bootstrap, threads, backend_mode, fits, scores,
        )
        if error:
            raise OSError(error, os.strerror(error))
        best, score = dict(zip(WEIGHT_KEYS, fits[:17])), fits[17]
        draws = [dict(zip(WEIGHT_KEYS, fits[i:i + 17])) for i in range(18, len(fits), 18)]
    else:
        best, score = _python_fit(rows, vr, br, base, include_struct, starts)
        scores = _scores(rows, best, include_struct)
        draws = []
        for sample in range(1, n_bootstrap + 1):
            rng = _stream(seed, sample)
            ids = [next(rng) % n for _ in range(n)]
            w, _ = _python_fit(
                [rows[i] for i in ids], cal.average_ranks([tr_lv[i] for i in ids]),
                cal.average_ranks([tr_lbm[i] for i in ids]), base, include_struct, starts,
            )
            draws.append(w)
    result = {"algo_weights": best, "objective": score, "raw_scores": list(scores),
              "backend": "c" if native else "python"}
    if draws:
        ci = {k: _percentiles([w[k] for w in draws]) for k in keys}
        for split, fs, lv in (("train", rows, tr_lv), ("holdout", _rows(holdout_features), holdout_lv)):
            if fs:
                ci[f"{split}_spearman"] = _percentiles([
                    cal.spearman_rank_corr(_scores(fs, w, include_struct), lv) for w in draws
                ])
        result["bootstrap_ci"] = ci
    return result


def bootstrap_calibrate_weights(*args, n_bootstrap=1000, **kwargs):
    """Return 95% percentile intervals for tuned weights and Spearman against log views."""
    return calibrate_weights_fast(*args, n_bootstrap=_count(n_bootstrap), **kwargs)["bootstrap_ci"]
