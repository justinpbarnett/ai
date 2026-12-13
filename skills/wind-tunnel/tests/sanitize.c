/* Run with make -C scripts/csrc sanitize. */
#include "windsim.h"

#include <assert.h>
#include <float.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static double draw(uint64_t *x) {
    *x = *x * UINT64_C(6364136223846793005) + 1;
    return (*x >> 11) * 0x1p-53;
}

static void cascade_bounds(uint64_t seed) {
    uint64_t state = seed;
    double base[12], eng[12], weights[12], graph[144], scalar[16], neon[16], out[16];
    int segment[12];
    for (int i = 0; i < 12; ++i) {
        base[i] = seed % 13 == 0 ? 0 : seed % 13 == 1 ? 1 : 1.4 * draw(&state) - 0.2;
        weights[i] = seed % 11 == 0 ? 0 : pow(10, 15 * draw(&state) - 8);
        eng[i] = draw(&state);
        segment[i] = (int)(6 * draw(&state));
    }
    if (seed % 17 == 0) weights[1] = weights[3] = DBL_MAX;
    for (int i = 0; i < 144; ++i)
        graph[i] = draw(&state) < 0.3 ? draw(&state) : 0;
    int n = seed % 19 == 0 ? 1 : 33 + seed % 37;
    if (seed == 2) n = 100003;
    double sigma = seed % 7 == 0 ? 0 : draw(&state);
    assert(!windsim_monte_carlo_cascade(base, eng, weights, segment, graph, seed % 3,
                                        n, seed, sigma, 1, WINDSIM_BACKEND_SCALAR, scalar));
    for (int threads = 1; threads <= 8; threads *= 2) {
        assert(!windsim_monte_carlo_cascade(base, eng, weights, segment, graph, seed % 3,
                                            n, seed, sigma, threads, WINDSIM_BACKEND_NEON, out));
        if (threads == 1) memcpy(neon, out, sizeof(neon));
        assert(!memcmp(neon, out, sizeof(neon)));
        for (int i = 0; i < 16; ++i) {
            assert(isfinite(out[i]) && out[i] >= 0 && out[i] <= 1);
            assert(fabs(scalar[i] - out[i]) < 1e-6);
        }
        for (int i = 1; i < 16; i += 4)
            assert(out[i] <= out[i + 1] && out[i + 1] <= out[i + 2]);
    }
    assert(windsim_monte_carlo_cascade(base, eng, weights, segment, graph, 0, 0,
                                       seed, sigma, 1, 0, out) != 0);
}

static void calibration_bounds(uint64_t seed) {
    uint64_t state = seed;
    int n = seed % 53 + 1;
    double f[53 * 16], y[53], ranks[53], w[17], scalar[8 * 18], out[8 * 18];
    for (int i = 0; i < n * 16; ++i) f[i] = draw(&state);
    for (int i = 0; i < n; ++i) y[i] = ranks[i] = i + 1;
    for (int i = 0; i < 17; ++i) w[i] = draw(&state);
    for (int threads = 1; threads <= 8; threads *= 2) {
        assert(!windsim_calibrate_weights(n, f, y, y, ranks, ranks, w, seed % 2, 1, w,
                                          seed, 7, threads, threads != 1, out, NULL));
        if (threads == 1) memcpy(scalar, out, sizeof(scalar));
        for (int i = 0; i < 8 * 18; ++i) {
            assert(isfinite(out[i]));
            assert(fabs(out[i] - scalar[i]) < 1e-6);
        }
    }
}

int main(void) {
    for (uint64_t seed = 0; seed < 4096; ++seed) {
        cascade_bounds(seed);
        if (seed < 64) calibration_bounds(seed);
    }
    puts("4096 cascade and 64 calibration seeds passed IEEE-754 bounds and determinism checks");
    return 0;
}
