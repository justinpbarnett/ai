"""Run after make -C scripts/csrc. Times include Python dispatch and percentile CIs.

14-core M4 Max, Python 3.13, Apple clang 21 under concurrent load
    100,000 cascades, 2 ticks, 51 trials, 33.89 ms median (7.60 to 99.49 ms).
    36/51 trials below 50 ms. Median aggregate CPU time was 14.29 ms.
    1,000 bootstrap draws, 0.498 s native vs 384.961 s Python, same intervals.
"""

import platform
import random
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import windsim_kernel as kernel  # noqa: E402


def benchmark():
    if kernel._LIB is None:
        raise RuntimeError("Build libwindsim.so first")
    print(platform.platform(), flush=True)
    rng = random.Random(20261208)
    prior = [rng.uniform(0.1, 0.8) for _ in range(12)]
    engagement = [rng.uniform(0.2, 0.9) for _ in range(12)]
    times, cpu_times = [], []
    for i in range(51):
        cpu = time.process_time()
        summary = kernel.monte_carlo_cascade(
            prior, engagement, ticks=2, n_simulations=100_000, seed=i, backend="c",
        )
        cpu_times.append((time.process_time() - cpu) * 1000)
        times.append(summary["elapsed_ms"])
    print(f"100000 cascades, 2 ticks, median {statistics.median(times):.2f} ms, "
          f"range {min(times):.2f}..{max(times):.2f} ms, "
          f"{sum(t < 50 for t in times)}/{len(times)} below 50 ms, "
          f"median total CPU {statistics.median(cpu_times):.2f} ms", flush=True)
    if "--cascade-only" in sys.argv:
        return
    features = [[rng.random() for _ in kernel.FEATURE_KEYS] for _ in range(15)]
    views = [rng.random() for _ in features]
    bookmarks = [rng.randrange(6) for _ in features]
    durations = {}
    results = {}
    for backend in ("c", "python"):
        start = time.perf_counter()
        results[backend] = kernel.bootstrap_calibrate_weights(
            features[:9], views[:9], bookmarks[:9], holdout_features=features[9:],
            holdout_lv=views[9:], n_bootstrap=1000, backend=backend,
        )
        durations[backend] = time.perf_counter() - start
        print(f"1000 draws, 9 train, 6 holdout, 20 restarts, {backend} {durations[backend]:.3f} s", flush=True)
    delta = max(abs(x - y) for k in results["c"]
                for x, y in zip(results["c"][k], results["python"][k], strict=True))
    print(f"Speedup {durations['python'] / durations['c']:.1f}x, max CI delta {delta:.3g}")


if __name__ == "__main__":
    benchmark()
