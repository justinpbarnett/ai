#include "windsim.h"

#include <errno.h>
#include <math.h>
#include <pthread.h>
#if defined(__APPLE__)
#include <pthread/qos.h>
#endif
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

#if defined(__aarch64__) && defined(__ARM_NEON)
#include <arm_neon.h>
#endif

#pragma STDC FP_CONTRACT OFF

typedef struct { uint64_t s[4]; } Random;

static uint64_t splitmix64(uint64_t *state) {
    uint64_t z = (*state += UINT64_C(0x9e3779b97f4a7c15));
    z = (z ^ (z >> 30)) * UINT64_C(0xbf58476d1ce4e5b9);
    z = (z ^ (z >> 27)) * UINT64_C(0x94d049bb133111eb);
    return z ^ (z >> 31);
}

static Random stream(uint64_t seed, size_t index) {
    uint64_t x = seed + index;
    Random r;
    for (int i = 0; i < 4; ++i) r.s[i] = splitmix64(&x);
    return r;
}

static inline uint64_t rotl(uint64_t x, int k) {
    return (x << k) | (x >> (64 - k));
}

/* Use xoshiro256+ for the upper 53 bits of a uniform double, and
 * xoshiro256** for bootstrap indices, which also use the low bits. */
static inline uint64_t next64(Random *r, int full_width) {
    uint64_t *s = r->s;
    uint64_t result = full_width ? rotl(s[1] * 5, 7) * 9 : s[0] + s[3];
    uint64_t t = s[1] << 17;
    s[2] ^= s[0];
    s[3] ^= s[1];
    s[1] ^= s[2];
    s[0] ^= s[3];
    s[2] ^= t;
    s[3] = rotl(s[3], 45);
    return result;
}

typedef int (*Work)(void *, size_t, size_t);
typedef struct {
    Work work;
    void *data;
    size_t begin, end;
    int error;
} Task;

static void *run(void *arg) {
    Task *t = arg;
    t->error = t->work(t->data, t->begin, t->end);
    return NULL;
}

static int parallel(Work work, void *data, size_t count, int threads, const pthread_attr_t *attr) {
    Task tasks[64];
    pthread_t ids[64];
    if (threads > 64) threads = 64;
    if ((size_t)threads > count) threads = (int)count;
    int started = 0;
    for (int i = 0; i < threads; ++i) {
        tasks[i] = (Task){work, data, count * i / threads, count * (i + 1) / threads, 0};
        if ((attr || i + 1 < threads) && !pthread_create(&ids[i], attr, run, &tasks[i])) {
            ++started;
        } else {
            tasks[i].end = count;
            run(&tasks[i]);
            break;
        }
    }
    for (int i = 0; i < started; ++i) pthread_join(ids[i], NULL);
    for (int i = 0; i < threads && i <= started; ++i)
        if (tasks[i].error) return tasks[i].error;
    return 0;
}

/* Python round(x, 4) rounds the actual binary value. Multiplication alone
 * can erase which side of a decimal midpoint x was on. */
static double round4(double x) {
    double y = x * 10000.0;
    double z = nearbyint(y);
    if (fabs(y - z) == 0.5) {
        double error = fma(x, 10000.0, -y);
        if (error > 0) z = ceil(y);
        if (error < 0) z = floor(y);
    }
    return z / 10000.0;
}

/* Compensated sums for Python's deterministic gate. A one-ulp reduction
 * difference at a rounded decimal midpoint changes the reported metric. */
static double accurate_sum(const double *values, int n) {
    double sum = 0, correction = 0;
    for (int i = 0; i < n; ++i) {
        double x = values[i], t = sum + x;
        correction += fabs(sum) >= fabs(x) ? (sum - t) + x : (x - t) + sum;
        sum = t;
    }
    return sum + correction;
}

static inline double unit(double x) { return fmin(1, fmax(0, x)); }

typedef struct { int src, dst; double factor; } Edge;
typedef struct {
    double base[WS_ARCH], eng[WS_ARCH], w[WS_ARCH], total, amplitude;
    const int *segment;
    Edge edges[WS_ARCH * WS_ARCH];
    int n_edges, ticks, mode;
    size_t n;
    uint64_t seed;
    double *samples, *summary;
} Cascade;

/* Uniform relative noise with standard deviation sigma before clipping. */
static inline double jitter(Random *rng, double amplitude) {
    return fmax(0, 1 + amplitude * ((next64(rng, 0) >> 11) * 0x1p-52 - 1));
}

static void record(const Cascade *c, size_t i, double initial, const double *p) {
    double seg[WS_SEG] = {0}, reach = 0;
    for (int k = 0; k < WS_ARCH; ++k) {
        if (c->segment[k] < 0) continue;
        double exposure = c->w[k] * p[k];
        reach += exposure;
        seg[c->segment[k]] += exposure;
    }
    double hhi = 0, seen = reach;
    if (!c->amplitude) {
        double values[WS_ARCH];
        for (int k = 0; k < WS_ARCH; ++k) values[k] = c->base[k] * c->w[k];
        initial = accurate_sum(values, WS_ARCH);
        for (int k = 0; k < WS_ARCH; ++k) values[k] = p[k] * c->w[k];
        reach = accurate_sum(values, WS_ARCH);
        seen = accurate_sum(seg, WS_SEG);
    }
    if (seen > 1e-9) {
        for (int k = 0; k < WS_SEG; ++k) {
            double share = seg[k] / seen;
            seg[k] = share * share;
            hhi += seg[k];
        }
        if (!c->amplitude) hhi = accurate_sum(seg, WS_SEG);
    } else hhi = 1;
    reach /= c->total;
    double metrics[] = {unit(reach), unit(1 - reach), unit((hhi - 1.0 / WS_SEG) / (1 - 1.0 / WS_SEG)),
                        unit(reach - initial / c->total)};
    for (int k = 0; k < 4; ++k)
        c->samples[k * c->n + i] = c->amplitude ? metrics[k] : round4(metrics[k]);
}

static void scalar_sim(const Cascade *c, size_t i) {
    Random rng = stream(c->seed, i);
    double p[WS_ARCH], initial = 0;
    for (int k = 0; k < WS_ARCH; ++k) {
        double x = c->base[k];
        if (c->amplitude) x = unit(x * jitter(&rng, c->amplitude));
        initial += x * c->w[k];
        p[k] = c->amplitude ? x : round4(x);
    }
    for (int tick = 0; tick < c->ticks; ++tick) {
        double survive[WS_ARCH];
        for (int k = 0; k < WS_ARCH; ++k) survive[k] = 1;
        for (int j = 0; j < c->n_edges; ++j) {
            Edge e = c->edges[j];
            double spill = c->amplitude
                ? p[e.src] * e.factor * jitter(&rng, c->amplitude)
                : p[e.src] * c->eng[e.src] * e.factor * 0.65;
            if (p[e.src] > 1e-6 && spill > 1e-6)
                survive[e.dst] *= 1 - fmin(0.95, spill);
        }
        for (int k = 0; k < WS_ARCH; ++k) {
            double x = unit(p[k] + (1 - p[k]) * (1 - survive[k]));
            p[k] = c->amplitude ? x : round4(x);
        }
    }
    record(c, i, initial, p);
}

#if defined(__aarch64__) && defined(__ARM_NEON)
typedef struct { uint64x2_t a, b, c, d; } Streams;

static Streams pair(uint64_t seed, size_t i) {
    Random x = stream(seed, i), y = stream(seed, i + 1);
    return (Streams){{x.s[0], y.s[0]}, {x.s[1], y.s[1]},
                     {x.s[2], y.s[2]}, {x.s[3], y.s[3]}};
}

static inline float64x2_t noise2(Streams *r, double amplitude) {
    uint64x2_t v = r->a + r->d;
    uint64x2_t t = vshlq_n_u64(r->b, 17);
    r->c ^= r->a;
    r->d ^= r->b;
    r->b ^= r->c;
    r->a ^= r->d;
    r->c ^= t;
    r->d = vsriq_n_u64(vshlq_n_u64(r->d, 45), r->d, 19);
    float64x2_t one = vdupq_n_f64(1);
    float64x2_t u = vcvtq_n_f64_u64(vshrq_n_u64(v, 11), 52);
    return vmaxq_f64(vdupq_n_f64(0), one + vmulq_n_f64(u - one, amplitude));
}

/* Two pairs of independent streams. No horizontal reductions or shared RNG. */
static void four_sims(const Cascade *c, size_t i) {
    Streams rng[2] = {pair(c->seed, i), pair(c->seed, i + 2)};
    float64x2_t p[WS_ARCH][2], initial[2] = {{0, 0}, {0, 0}};
    const float64x2_t one = vdupq_n_f64(1), eps = vdupq_n_f64(1e-6);
    for (int k = 0; k < WS_ARCH; ++k) {
        for (int j = 0; j < 2; ++j) {
            float64x2_t noise = noise2(&rng[j], c->amplitude);
            p[k][j] = vminq_f64(one, vmulq_n_f64(noise, c->base[k]));
            initial[j] += vmulq_n_f64(p[k][j], c->w[k]);
        }
    }
    for (int tick = 0; tick < c->ticks; ++tick) {
        float64x2_t survive[WS_ARCH][2];
        for (int k = 0; k < WS_ARCH; ++k) survive[k][0] = survive[k][1] = one;
        for (int k = 0; k < c->n_edges; ++k) {
            Edge e = c->edges[k];
            for (int j = 0; j < 2; ++j) {
                float64x2_t x = p[e.src][j];
                float64x2_t spill = vmulq_n_f64(x, e.factor);
                spill *= noise2(&rng[j], c->amplitude);
                uint64x2_t active = vandq_u64(vcgtq_f64(x, eps), vcgtq_f64(spill, eps));
                spill = vminq_f64(spill, vdupq_n_f64(0.95));
                survive[e.dst][j] *= vbslq_f64(active, one - spill, one);
            }
        }
        for (int k = 0; k < WS_ARCH; ++k)
            for (int j = 0; j < 2; ++j)
                p[k][j] = vminq_f64(one, p[k][j] + (one - p[k][j]) * (one - survive[k][j]));
    }
    const float64x2_t zero = vdupq_n_f64(0);
    for (int j = 0; j < 2; ++j) {
        float64x2_t seg[WS_SEG] = {{0}}, reach = zero, hhi = zero;
        for (int k = 0; k < WS_ARCH; ++k) {
            if (c->segment[k] < 0) continue;
            float64x2_t mass = vmulq_n_f64(p[k][j], c->w[k]);
            reach += mass;
            seg[c->segment[k]] += mass;
        }
        uint64x2_t visible = vcgtq_f64(reach, vdupq_n_f64(1e-9));
        float64x2_t denom = vbslq_f64(visible, reach, one);
        for (int k = 0; k < WS_SEG; ++k) {
            float64x2_t share = vdivq_f64(seg[k], denom);
            hhi += share * share;
        }
        float64x2_t floor_hhi = vdupq_n_f64(1.0 / WS_SEG);
        float64x2_t risk = (hhi - floor_hhi) / (one - floor_hhi);
        risk = vbslq_f64(visible, vminq_f64(one, vmaxq_f64(zero, risk)), one);
        reach = vminq_f64(one, reach / vdupq_n_f64(c->total));
        float64x2_t lift = vmaxq_f64(zero, reach - initial[j] / vdupq_n_f64(c->total));
        double *out = c->samples + i + j * 2;
        vst1q_f64(out, reach);
        vst1q_f64(out + c->n, one - reach);
        vst1q_f64(out + 2 * c->n, risk);
        vst1q_f64(out + 3 * c->n, lift);
    }
}
#endif

static int simulate(void *data, size_t begin, size_t end) {
    Cascade *c = data;
#if defined(__aarch64__) && defined(__ARM_NEON)
    if (c->mode == WINDSIM_BACKEND_NEON && c->amplitude)
        for (; begin + 4 <= end; begin += 4) four_sims(c, begin);
#endif
    for (; begin < end; ++begin) scalar_sim(c, begin);
    return 0;
}

/* Three-way quickselect also handles the point masses at zero and one. */
static double select_k(double *a, size_t n, size_t k) {
    size_t lo = 0, hi = n;
    for (;;) {
        double pivot = a[lo + (hi - lo) / 2];
        size_t left = lo, right = hi, i = lo;
        while (i < right) {
            double v = a[i];
            if (v < pivot) { a[i++] = a[left]; a[left++] = v; }
            else if (v > pivot) { a[i] = a[--right]; a[right] = v; }
            else ++i;
        }
        if (k < left) hi = left;
        else if (k >= right) lo = right;
        else return pivot;
    }
}

/* Reuse the two partitions around the median for the outer deciles.
 * The adjacent order statistic is the minimum of the upper partition. */
static double percentile(double *a, size_t begin, size_t end, double pos) {
    size_t k = (size_t)pos;
    double x = select_k(a + begin, end - begin, k - begin);
    if (pos == k) return x;
    double y = a[k + 1];
    for (size_t i = k + 2; i < end; ++i) y = fmin(y, a[i]);
    return x + (pos - k) * (y - x);
}

static int summarize(void *data, size_t begin, size_t end) {
    Cascade *c = data;
    for (size_t j = begin; j < end; ++j) {
        double *a = c->samples + j * c->n, sum = 0;
        for (size_t i = 0; i < c->n; ++i) sum += a[i];
        c->summary[4 * j] = unit(sum / c->n);
        size_t mid = (c->n - 1) / 2;
        c->summary[4 * j + 2] = percentile(a, 0, c->n, (c->n - 1) * 0.5);
        c->summary[4 * j + 1] = percentile(a, 0, c->n == 2 ? 2 : mid + 1, (c->n - 1) * 0.1);
        c->summary[4 * j + 3] = percentile(a, mid, c->n, (c->n - 1) * 0.9);
    }
    return 0;
}

int windsim_monte_carlo_cascade(
    const double *base, const double *engagement, const double *weights,
    const int *segment, const double *bridge, int ticks, int n_simulations,
    uint64_t seed, double noise_sigma, int n_threads, int backend_mode,
    double *summary) {
    if (!base || !engagement || !weights || !segment || !bridge || !summary ||
        n_simulations < 1 || ticks < 0 || ticks > 2 || n_threads < 1 ||
        backend_mode < 0 || backend_mode > 1 || noise_sigma < 0 || !isfinite(noise_sigma))
        return EINVAL;
    Cascade c = {.ticks = ticks, .seed = seed, .segment = segment,
                 .n = noise_sigma ? (size_t)n_simulations : 1,
                 .amplitude = noise_sigma * sqrt(3), .mode = backend_mode};
    if (!isfinite(c.amplitude)) return EINVAL;
    double scale = 1;
    for (int k = 0; k < WS_ARCH; ++k) {
        if (segment[k] < -1 || segment[k] >= WS_SEG || !isfinite(weights[k])) return EINVAL;
        if (weights[k] > 1e300 && segment[k] >= 0) scale = fmax(scale, weights[k]);
    }
    for (int k = 0; k < WS_ARCH; ++k) {
        if (segment[k] < 0) continue;
        c.base[k] = unit(base[k]);
        c.w[k] = fmax(1e-6, weights[k]) / scale;
        c.total += c.w[k];
        c.eng[k] = fmax(0, engagement[k] - 0.1) / 0.9;
        if (c.eng[k] <= 1e-6) continue;
        for (int j = 0; j < WS_ARCH; ++j) {
            double w = bridge[k * WS_ARCH + j];
            if (segment[j] >= 0 && w > 0) {
                /* Keep Python's multiplication order for deterministic tick rounding. */
                double factor = noise_sigma ? c.eng[k] * w * 0.65 : w;
                c.edges[c.n_edges++] = (Edge){k, j, factor};
            }
        }
    }
    if (!noise_sigma) c.total = accurate_sum(c.w, WS_ARCH);
    if (!c.total) return EINVAL;
    c.samples = calloc(c.n, 4 * sizeof(double));
    if (!c.samples) return ENOMEM;
    pthread_attr_t *attr = NULL;
#if defined(__APPLE__)
    /* A synchronous draft evaluation waits for every worker. Keep scheduling
     * local to these threads without changing the embedding application's QoS. */
    pthread_attr_t interactive;
    if (c.n >= 50000 && n_threads > 1 && pthread_attr_init(&interactive) == 0) {
        pthread_attr_set_qos_class_np(&interactive, QOS_CLASS_USER_INITIATED, 0);
        attr = &interactive;
    }
#endif
    int error = parallel(simulate, &c, c.n, n_threads, attr);
    c.summary = summary;
    if (!error) error = parallel(summarize, &c, 4, c.n > 4096 ? n_threads : 1, attr);
    if (attr) pthread_attr_destroy(attr);
    free(c.samples);
    return error;
}

enum { DUNK = 9, NEG = 10, AI = 11, MEDIA = 12, ARTICLE = 13, URL = 14, SKIP = 15 };
static const int tunable[] = {0, 1, 2, 3, 4, 5, 6, 7, 8, DUNK, NEG, SKIP, MEDIA, ARTICLE, URL};

typedef struct {
    size_t n;
    const double *features, *views, *bookmarks, *vrank, *brank, *base, *starts;
    int structural, restarts, mode;
    uint64_t seed;
    double *fits, *scores;
} Calibration;

typedef struct { double value; size_t index; } Ranked;
typedef struct {
    double *columns, *vrank, *brank, *pred, *ranks;
    Ranked *order;
} Scratch;

static int compare(const void *a, const void *b) {
    double x = ((const Ranked *)a)->value, y = ((const Ranked *)b)->value;
    return (x > y) - (x < y);
}

static void average_ranks(Ranked *order, const double *values, double *out, size_t n) {
    for (size_t i = 0; i < n; ++i) order[i] = (Ranked){values[i], i};
    if (n > 48) qsort(order, n, sizeof(*order), compare);
    else {
        for (size_t i = 1; i < n; ++i) {
            Ranked item = order[i];
            size_t j = i;
            while (j && order[j - 1].value > item.value) {
                order[j] = order[j - 1];
                --j;
            }
            order[j] = item;
        }
    }
    for (size_t i = 0; i < n;) {
        size_t j = i + 1;
        while (j < n && order[j].value == order[i].value) ++j;
        double rank = (i + j + 1) * 0.5;
        while (i < j) out[order[i++].index] = rank;
    }
}

static double pearson(const double *a, const double *b, size_t n) {
    double x = 0, y = 0, xx = 0, yy = 0, xy = 0;
    for (size_t i = 0; i < n; ++i) { x += a[i]; y += b[i]; }
    x /= n;
    y /= n;
    for (size_t i = 0; i < n; ++i) {
        double dx = a[i] - x, dy = b[i] - y;
        xx += dx * dx;
        yy += dy * dy;
        xy += dx * dy;
    }
    if (xx < 1e-24 || yy < 1e-24) return 0;
    return xy / (sqrt(xx) * sqrt(yy));
}

/* Column-major scratch keeps the same addition order across posts and backends.
 * Negative, AI and external URL features are negated when transposing. */
static void predict(const Calibration *c, Scratch *s, const double *w) {
    size_t i = 0, n = c->n;
    const double *x = s->columns;
#if defined(__aarch64__) && defined(__ARM_NEON)
    if (c->mode == WINDSIM_BACKEND_NEON) {
        for (; i + 2 <= n; i += 2) {
            float64x2_t e = vmulq_n_f64(vld1q_f64(x + i), w[0]);
            for (int k = 1; k <= AI; ++k)
                e += vmulq_n_f64(vld1q_f64(x + k * n + i), w[k]);
            e += vld1q_f64(x + 15 * n + i);
            if (c->structural) {
                float64x2_t a = vmulq_n_f64(vld1q_f64(x + MEDIA * n + i), w[MEDIA]);
                a += vmulq_n_f64(vld1q_f64(x + ARTICLE * n + i), w[ARTICLE]);
                a += vmulq_n_f64(vld1q_f64(x + URL * n + i), w[URL]);
                e += a;
            }
            vst1q_f64(s->pred + i, e);
        }
    }
#endif
    for (; i < n; ++i) {
        double e = x[i] * w[0];
        for (int k = 1; k <= AI; ++k) e += x[k * n + i] * w[k];
        e += x[15 * n + i];
        if (c->structural)
            e += x[MEDIA * n + i] * w[MEDIA] + x[ARTICLE * n + i] * w[ARTICLE]
                 + x[URL * n + i] * w[URL];
        s->pred[i] = e;
    }
    double exponent = fmax(0, w[SKIP]);
    for (i = 0; i < n; ++i) {
        double e = s->pred[i];
        if (e >= 0) e *= pow(0.15 + 0.85 * unit(x[i]), exponent);
        s->pred[i] = round4(e);
    }
}

static double objective(const Calibration *c, Scratch *s, const double *w) {
    predict(c, s, w);
    average_ranks(s->order, s->pred, s->ranks, c->n);
    double l2 = 0;
    for (int i = 0; i < (c->structural ? 15 : 12); ++i) {
        int k = tunable[i];
        double d = w[k] - c->base[k];
        l2 += d * d;
    }
    return 0.55 * pearson(s->pred, s->vrank, c->n)
         + 0.25 * pearson(s->ranks, s->vrank, c->n)
         + 0.15 * pearson(s->ranks, s->brank, c->n)
         + 0.05 * pearson(s->pred, s->brank, c->n) - 0.0015 * l2;
}

static void search(const Calibration *c, Scratch *s, double *best) {
    const double scales[] = {0.5, 0.2, 0.08};
    for (int restart = 0; restart < c->restarts; ++restart) {
        double w[WS_WEIGHTS];
        memcpy(w, c->starts + (size_t)restart * WS_WEIGHTS, sizeof(w));
        double score = objective(c, s, w);
        for (int pass = 0; pass < 6; ++pass) {
            for (int j = 0; j < (c->structural ? 15 : 12); ++j) {
                int k = tunable[j];
                double step = scales[pass / 2] * fmax(1, fabs(w[k]));
                for (int direction = -1; direction <= 1; direction += 2) {
                    double old = w[k];
                    w[k] += direction * step;
                    if (k == SKIP) w[k] = fmin(2, w[k]);
                    if (k != DUNK && k != ARTICLE) w[k] = fmax(0, w[k]);
                    if (w[k] == old) continue;
                    double candidate = objective(c, s, w);
                    if (candidate > score) score = candidate;
                    else w[k] = old;
                }
            }
        }
        if (!restart || score > best[WS_WEIGHTS]) {
            memcpy(best, w, sizeof(w));
            best[WS_WEIGHTS] = score;
        }
    }
}

static int calibrate_range(void *data, size_t begin, size_t end) {
    Calibration *c = data;
    size_t n = c->n;
    double *buf = calloc(n, (WS_FEATURES + 4) * sizeof(double));
    Ranked *order = calloc(n, sizeof(Ranked));
    if (!buf || !order) { free(buf); free(order); return ENOMEM; }
    double *v = buf + WS_FEATURES * n;
    Scratch s = {buf, v, v + n, v + 2 * n, v + 3 * n, order};
    for (size_t sample = begin; sample < end; ++sample) {
        Random rng = stream(c->seed, sample);
        for (size_t i = 0; i < n; ++i) {
            size_t row = sample ? next64(&rng, 1) % n : i;
            for (int k = 0; k < WS_FEATURES; ++k) {
                double x = c->features[row * WS_FEATURES + k];
                buf[k * n + i] = (k == NEG || k == AI || k == URL) ? -x : x;
            }
            s.vrank[i] = sample ? c->views[row] : c->vrank[row];
            s.brank[i] = sample ? c->bookmarks[row] : c->brank[row];
        }
        if (sample) {
            average_ranks(order, s.vrank, s.vrank, n);
            average_ranks(order, s.brank, s.brank, n);
        }
        double *fit = c->fits + sample * (WS_WEIGHTS + 1);
        search(c, &s, fit);
        if (!sample && c->scores) {
            predict(c, &s, fit);
            memcpy(c->scores, s.pred, n * sizeof(double));
        }
    }
    free(order);
    free(buf);
    return 0;
}

int windsim_calibrate_weights(
    int n, const double *features, const double *tr_lv, const double *tr_lbm,
    const double *lv_ranks, const double *lbm_ranks, const double *baseline,
    int include_struct, int n_restarts, const double *starts, uint64_t seed,
    int n_bootstrap, int n_threads, int backend_mode, double *fits, double *scores) {
    if (n < 1 || !features || !tr_lv || !tr_lbm || !lv_ranks || !lbm_ranks ||
        !baseline || n_restarts < 1 || !starts || n_bootstrap < 0 || n_threads < 1 ||
        backend_mode < 0 || backend_mode > 1 || !fits) return EINVAL;
    Calibration c = {(size_t)n, features, tr_lv, tr_lbm, lv_ranks, lbm_ranks, baseline,
                     starts, include_struct, n_restarts, backend_mode, seed, fits, scores};
    return parallel(calibrate_range, &c, (size_t)n_bootstrap + 1, n_threads, NULL);
}
