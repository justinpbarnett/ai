#ifndef WINDSIM_H
#define WINDSIM_H

#include <stdint.h>

enum { WINDSIM_BACKEND_SCALAR = 0, WINDSIM_BACKEND_NEON = 1 };
enum { WS_ARCH = 12, WS_SEG = 6, WS_FEATURES = 16, WS_WEIGHTS = 17 };

/* All buffers are caller-owned. Return zero on success or an errno value.
 * Matrices are row-major. NEON mode uses scalar arithmetic on other CPUs.
 * segment = -1 pads missing archetypes on small panels. Summary rows are
 * reach, drop, normalized HHI, lift. Columns are mean, p10, p50, p90. */
int windsim_monte_carlo_cascade(
    const double *base, const double *engagement, const double *weights,
    const int *segment, const double *bridge, int ticks, int n_simulations,
    uint64_t seed, double noise_sigma, int n_threads, int backend_mode,
    double *summary);

/* Features follow FEATURE_KEYS, weights follow DEFAULT_ALGO_WEIGHTS.
 * starts contains n_restarts x 17 values, including the baseline first.
 * fits has (1 + n_bootstrap) rows of 17 weights followed by the objective.
 * Row zero is the original fit. Each subsequent row uses a fresh train draw.
 * scores (optional) receives the original fit's raw scores for diagnostics. */
int windsim_calibrate_weights(
    int n, const double *features, const double *tr_lv, const double *tr_lbm,
    const double *lv_ranks, const double *lbm_ranks, const double *baseline,
    int include_struct, int n_restarts, const double *starts, uint64_t seed,
    int n_bootstrap, int n_threads, int backend_mode, double *fits, double *scores);

#endif
