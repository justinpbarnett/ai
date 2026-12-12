#include "scene.h"

#include <ctype.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

/* -------------------------------------------------------------------------- */
/* Math & Color Helpers                                                       */
/* -------------------------------------------------------------------------- */

float dm_clampf(float v, float lo, float hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

float dm_smoothstep(float e0, float e1, float x) {
    float denom = e1 - e0;
    if (fabsf(denom) < 1e-8f) return x < e0 ? 0.0f : 1.0f;
    float k = dm_clampf((x - e0) / denom, 0.0f, 1.0f);
    return k * k * (3.0f - 2.0f * k);
}

/* Matches Three.js ColorManagement SRGBToLinear */
float dm_srgb_to_linear(float c) {
    if (c < 0.04045f) {
        return c * 0.0773993808f;
    }
    return powf(c * 0.9478672986f + 0.0521327014f, 2.4f);
}

static int hex_val(char ch) {
    if (ch >= '0' && ch <= '9') return ch - '0';
    if (ch >= 'a' && ch <= 'f') return 10 + (ch - 'a');
    if (ch >= 'A' && ch <= 'F') return 10 + (ch - 'A');
    return -1;
}

bool dm_parse_hex_color(const char *hex, float out_srgb[3], float out_linear[3]) {
    if (!hex) return false;
    while (*hex == ' ' || *hex == '\t') hex++;
    if (*hex == '#') hex++;
    size_t len = strlen(hex);
    float r = 0.0f, g = 0.0f, b = 0.0f;
    if (len == 6) {
        int r0 = hex_val(hex[0]), r1 = hex_val(hex[1]);
        int g0 = hex_val(hex[2]), g1 = hex_val(hex[3]);
        int b0 = hex_val(hex[4]), b1 = hex_val(hex[5]);
        if (r0 < 0 || r1 < 0 || g0 < 0 || g1 < 0 || b0 < 0 || b1 < 0) return false;
        r = (float)((r0 << 4) | r1) / 255.0f;
        g = (float)((g0 << 4) | g1) / 255.0f;
        b = (float)((b0 << 4) | b1) / 255.0f;
    } else if (len == 3) {
        int r0 = hex_val(hex[0]), g0 = hex_val(hex[1]), b0 = hex_val(hex[2]);
        if (r0 < 0 || g0 < 0 || b0 < 0) return false;
        r = (float)((r0 << 4) | r0) / 255.0f;
        g = (float)((g0 << 4) | g0) / 255.0f;
        b = (float)((b0 << 4) | b0) / 255.0f;
    } else {
        return false;
    }
    if (out_srgb) {
        out_srgb[0] = r;
        out_srgb[1] = g;
        out_srgb[2] = b;
    }
    if (out_linear) {
        out_linear[0] = dm_srgb_to_linear(r);
        out_linear[1] = dm_srgb_to_linear(g);
        out_linear[2] = dm_srgb_to_linear(b);
    }
    return true;
}

/* -------------------------------------------------------------------------- */
/* Column-Major 4x4 Matrices (Right-Handed, Metal clip Z in [0, 1])           */
/* -------------------------------------------------------------------------- */

void dm_mat4_identity(float out[16]) {
    memset(out, 0, sizeof(float) * 16);
    out[0] = 1.0f;
    out[5] = 1.0f;
    out[10] = 1.0f;
    out[15] = 1.0f;
}

void dm_mat4_mul(const float a[16], const float b[16], float out[16]) {
    float tmp[16];
    for (int col = 0; col < 4; col++) {
        for (int row = 0; row < 4; row++) {
            float sum = 0.0f;
            for (int k = 0; k < 4; k++) {
                sum += a[k * 4 + row] * b[col * 4 + k];
            }
            tmp[col * 4 + row] = sum;
        }
    }
    memcpy(out, tmp, sizeof(tmp));
}

void dm_mat4_translate(float x, float y, float z, float out[16]) {
    dm_mat4_identity(out);
    out[12] = x;
    out[13] = y;
    out[14] = z;
}

void dm_mat4_perspective_metal(float fov_deg, float aspect, float near_z, float far_z, float out[16]) {
    memset(out, 0, sizeof(float) * 16);
    float fov_rad = fov_deg * (float)(M_PI / 180.0);
    float f = 1.0f / tanf(fov_rad * 0.5f);
    out[0] = f / aspect;
    out[5] = f;
    out[10] = far_z / (near_z - far_z);
    out[11] = -1.0f;
    out[14] = (far_z * near_z) / (near_z - far_z);
}

void dm_mat4_look_at(const float eye[3], const float target[3], const float up[3], float out[16]) {
    float zx = eye[0] - target[0];
    float zy = eye[1] - target[1];
    float zz = eye[2] - target[2];
    float zlen = sqrtf(zx * zx + zy * zy + zz * zz);
    if (zlen < 1e-6f) {
        zz = 1.0f;
        zlen = 1.0f;
    }
    zx /= zlen; zy /= zlen; zz /= zlen;

    float xx = up[1] * zz - up[2] * zy;
    float xy = up[2] * zx - up[0] * zz;
    float xz = up[0] * zy - up[1] * zx;
    float xlen = sqrtf(xx * xx + xy * xy + xz * xz);
    if (xlen < 1e-6f) {
        xx = 1.0f; xy = 0.0f; xz = 0.0f;
        xlen = 1.0f;
    }
    xx /= xlen; xy /= xlen; xz /= xlen;

    float yx = zy * xz - zz * xy;
    float yy = zz * xx - zx * xz;
    float yz = zx * xy - zy * xx;

    out[0] = xx;  out[4] = xy;  out[8]  = xz;  out[12] = -(xx * eye[0] + xy * eye[1] + xz * eye[2]);
    out[1] = yx;  out[5] = yy;  out[9]  = yz;  out[13] = -(yx * eye[0] + yy * eye[1] + yz * eye[2]);
    out[2] = zx;  out[6] = zy;  out[10] = zz;  out[14] = -(zx * eye[0] + zy * eye[1] + zz * eye[2]);
    out[3] = 0.0f; out[7] = 0.0f; out[11] = 0.0f; out[15] = 1.0f;
}

/* -------------------------------------------------------------------------- */
/* Minimal Zero-Dependency Recursive-Descent JSON Parser (C99)                */
/* -------------------------------------------------------------------------- */

typedef enum {
    J_NULL,
    J_BOOL,
    J_NUM,
    J_STR,
    J_ARR,
    J_OBJ
} JsonType;

typedef struct JsonVal JsonVal;

typedef struct {
    char *key;
    JsonVal *val;
} JsonPair;

struct JsonVal {
    JsonType type;
    union {
        bool b;
        double num;
        char *str;
        struct {
            JsonVal **items;
            size_t len;
            size_t cap;
        } arr;
        struct {
            JsonPair *pairs;
            size_t len;
            size_t cap;
        } obj;
    } u;
};

typedef struct {
    const char *src;
    size_t pos;
    size_t len;
    int depth;
    char *err;
    size_t err_len;
} JsonParser;

static void json_free(JsonVal *v) {
    if (!v) return;
    if (v->type == J_STR) {
        free(v->u.str);
    } else if (v->type == J_ARR) {
        for (size_t i = 0; i < v->u.arr.len; i++) {
            json_free(v->u.arr.items[i]);
        }
        free(v->u.arr.items);
    } else if (v->type == J_OBJ) {
        for (size_t i = 0; i < v->u.obj.len; i++) {
            free(v->u.obj.pairs[i].key);
            json_free(v->u.obj.pairs[i].val);
        }
        free(v->u.obj.pairs);
    }
    free(v);
}

static void jp_set_err(JsonParser *p, const char *msg) {
    if (p->err && p->err_len > 0 && p->err[0] == '\0') {
        snprintf(p->err, p->err_len, "JSON parse error at byte %zu: %s", p->pos, msg);
    }
}

static void jp_skip_ws(JsonParser *p) {
    while (p->pos < p->len) {
        unsigned char c = (unsigned char)p->src[p->pos];
        if (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
            p->pos++;
        } else {
            break;
        }
    }
}

static char *jp_parse_string_raw(JsonParser *p) {
    if (p->pos >= p->len || p->src[p->pos] != '"') {
        jp_set_err(p, "expected '\"'");
        return NULL;
    }
    p->pos++;
    size_t cap = 64;
    size_t out_len = 0;
    char *buf = (char *)malloc(cap);
    if (!buf) return NULL;

    while (p->pos < p->len) {
        unsigned char c = (unsigned char)p->src[p->pos++];
        if (c == '"') {
            buf[out_len] = '\0';
            return buf;
        }
        if (c < 0x20) {
            jp_set_err(p, "unescaped control character in string");
            free(buf);
            return NULL;
        }
        if (out_len + 8 >= cap) {
            cap *= 2;
            char *nb = (char *)realloc(buf, cap);
            if (!nb) { free(buf); return NULL; }
            buf = nb;
        }
        if (c == '\\') {
            if (p->pos >= p->len) {
                jp_set_err(p, "unterminated escape");
                free(buf);
                return NULL;
            }
            char esc = p->src[p->pos++];
            switch (esc) {
                case '"':  buf[out_len++] = '"';  break;
                case '\\': buf[out_len++] = '\\'; break;
                case '/':  buf[out_len++] = '/';  break;
                case 'b':  buf[out_len++] = '\b'; break;
                case 'f':  buf[out_len++] = '\f'; break;
                case 'n':  buf[out_len++] = '\n'; break;
                case 'r':  buf[out_len++] = '\r'; break;
                case 't':  buf[out_len++] = '\t'; break;
                case 'u': {
                    if (p->pos + 4 > p->len) {
                        jp_set_err(p, "truncated \\u escape");
                        free(buf);
                        return NULL;
                    }
                    int d0 = hex_val(p->src[p->pos]);
                    int d1 = hex_val(p->src[p->pos + 1]);
                    int d2 = hex_val(p->src[p->pos + 2]);
                    int d3 = hex_val(p->src[p->pos + 3]);
                    if (d0 < 0 || d1 < 0 || d2 < 0 || d3 < 0) {
                        jp_set_err(p, "invalid \\u hex escape");
                        free(buf);
                        return NULL;
                    }
                    p->pos += 4;
                    uint32_t cp = (uint32_t)((d0 << 12) | (d1 << 8) | (d2 << 4) | d3);
                    /* Encode UTF-8 */
                    if (cp < 0x80) {
                        buf[out_len++] = (char)cp;
                    } else if (cp < 0x800) {
                        buf[out_len++] = (char)(0xC0 | (cp >> 6));
                        buf[out_len++] = (char)(0x80 | (cp & 0x3F));
                    } else {
                        buf[out_len++] = (char)(0xE0 | (cp >> 12));
                        buf[out_len++] = (char)(0x80 | ((cp >> 6) & 0x3F));
                        buf[out_len++] = (char)(0x80 | (cp & 0x3F));
                    }
                    break;
                }
                default:
                    jp_set_err(p, "invalid escape character");
                    free(buf);
                    return NULL;
            }
        } else {
            buf[out_len++] = (char)c;
        }
    }
    jp_set_err(p, "unterminated string");
    free(buf);
    return NULL;
}

static JsonVal *jp_parse_value(JsonParser *p);

static JsonVal *jp_parse_array(JsonParser *p) {
    p->pos++; /* '[' */
    JsonVal *v = (JsonVal *)calloc(1, sizeof(JsonVal));
    if (!v) return NULL;
    v->type = J_ARR;

    jp_skip_ws(p);
    if (p->pos < p->len && p->src[p->pos] == ']') {
        p->pos++;
        return v;
    }

    while (p->pos < p->len) {
        jp_skip_ws(p);
        JsonVal *elem = jp_parse_value(p);
        if (!elem) { json_free(v); return NULL; }
        if (v->u.arr.len == v->u.arr.cap) {
            size_t ncap = v->u.arr.cap ? v->u.arr.cap * 2 : 8;
            JsonVal **ni = (JsonVal **)realloc(v->u.arr.items, ncap * sizeof(JsonVal *));
            if (!ni) { json_free(elem); json_free(v); return NULL; }
            v->u.arr.items = ni;
            v->u.arr.cap = ncap;
        }
        v->u.arr.items[v->u.arr.len++] = elem;

        jp_skip_ws(p);
        if (p->pos < p->len && p->src[p->pos] == ',') {
            p->pos++;
            continue;
        }
        if (p->pos < p->len && p->src[p->pos] == ']') {
            p->pos++;
            return v;
        }
        jp_set_err(p, "expected ',' or ']' in array");
        json_free(v);
        return NULL;
    }
    jp_set_err(p, "unterminated array");
    json_free(v);
    return NULL;
}

static JsonVal *jp_parse_object(JsonParser *p) {
    p->pos++; /* '{' */
    JsonVal *v = (JsonVal *)calloc(1, sizeof(JsonVal));
    if (!v) return NULL;
    v->type = J_OBJ;

    jp_skip_ws(p);
    if (p->pos < p->len && p->src[p->pos] == '}') {
        p->pos++;
        return v;
    }

    while (p->pos < p->len) {
        jp_skip_ws(p);
        char *key = jp_parse_string_raw(p);
        if (!key) { json_free(v); return NULL; }
        jp_skip_ws(p);
        if (p->pos >= p->len || p->src[p->pos] != ':') {
            jp_set_err(p, "expected ':' after object key");
            free(key);
            json_free(v);
            return NULL;
        }
        p->pos++;
        jp_skip_ws(p);
        JsonVal *val = jp_parse_value(p);
        if (!val) {
            free(key);
            json_free(v);
            return NULL;
        }
        if (v->u.obj.len == v->u.obj.cap) {
            size_t ncap = v->u.obj.cap ? v->u.obj.cap * 2 : 8;
            JsonPair *np = (JsonPair *)realloc(v->u.obj.pairs, ncap * sizeof(JsonPair));
            if (!np) { free(key); json_free(val); json_free(v); return NULL; }
            v->u.obj.pairs = np;
            v->u.obj.cap = ncap;
        }
        v->u.obj.pairs[v->u.obj.len].key = key;
        v->u.obj.pairs[v->u.obj.len].val = val;
        v->u.obj.len++;

        jp_skip_ws(p);
        if (p->pos < p->len && p->src[p->pos] == ',') {
            p->pos++;
            continue;
        }
        if (p->pos < p->len && p->src[p->pos] == '}') {
            p->pos++;
            return v;
        }
        jp_set_err(p, "expected ',' or '}' in object");
        json_free(v);
        return NULL;
    }
    jp_set_err(p, "unterminated object");
    json_free(v);
    return NULL;
}

static JsonVal *jp_parse_number(JsonParser *p) {
    const char *start = p->src + p->pos;
    char *end = NULL;
    double num = strtod(start, &end);
    if (end == start || !isfinite(num)) {
        jp_set_err(p, "invalid number");
        return NULL;
    }
    p->pos = (size_t)(end - p->src);
    JsonVal *v = (JsonVal *)calloc(1, sizeof(JsonVal));
    if (!v) return NULL;
    v->type = J_NUM;
    v->u.num = num;
    return v;
}

static JsonVal *jp_parse_value(JsonParser *p) {
    jp_skip_ws(p);
    if (p->pos >= p->len) {
        jp_set_err(p, "unexpected end of input");
        return NULL;
    }
    if (p->depth > 64) {
        jp_set_err(p, "maximum JSON nesting depth exceeded");
        return NULL;
    }
    char c = p->src[p->pos];
    if (c == '{') {
        p->depth++;
        JsonVal *v = jp_parse_object(p);
        p->depth--;
        return v;
    }
    if (c == '[') {
        p->depth++;
        JsonVal *v = jp_parse_array(p);
        p->depth--;
        return v;
    }
    if (c == '"') {
        char *s = jp_parse_string_raw(p);
        if (!s) return NULL;
        JsonVal *v = (JsonVal *)calloc(1, sizeof(JsonVal));
        if (!v) { free(s); return NULL; }
        v->type = J_STR;
        v->u.str = s;
        return v;
    }
    if (c == '-' || (c >= '0' && c <= '9')) {
        return jp_parse_number(p);
    }
    if (p->pos + 4 <= p->len && memcmp(p->src + p->pos, "true", 4) == 0) {
        p->pos += 4;
        JsonVal *v = (JsonVal *)calloc(1, sizeof(JsonVal));
        if (!v) return NULL;
        v->type = J_BOOL;
        v->u.b = true;
        return v;
    }
    if (p->pos + 5 <= p->len && memcmp(p->src + p->pos, "false", 5) == 0) {
        p->pos += 5;
        JsonVal *v = (JsonVal *)calloc(1, sizeof(JsonVal));
        if (!v) return NULL;
        v->type = J_BOOL;
        v->u.b = false;
        return v;
    }
    if (p->pos + 4 <= p->len && memcmp(p->src + p->pos, "null", 4) == 0) {
        p->pos += 4;
        JsonVal *v = (JsonVal *)calloc(1, sizeof(JsonVal));
        if (!v) return NULL;
        v->type = J_NULL;
        return v;
    }
    jp_set_err(p, "unexpected token");
    return NULL;
}

static const JsonVal *jobj_get(const JsonVal *obj, const char *key) {
    if (!obj || obj->type != J_OBJ) return NULL;
    for (size_t i = 0; i < obj->u.obj.len; i++) {
        if (strcmp(obj->u.obj.pairs[i].key, key) == 0) {
            return obj->u.obj.pairs[i].val;
        }
    }
    return NULL;
}

static bool jval_to_float(const JsonVal *v, float *out) {
    if (!v || v->type != J_NUM) return false;
    *out = (float)v->u.num;
    return true;
}

static bool jval_to_vec3(const JsonVal *v, float out[3]) {
    if (!v || v->type != J_ARR || v->u.arr.len < 3) return false;
    for (int i = 0; i < 3; i++) {
        if (v->u.arr.items[i]->type != J_NUM) return false;
        out[i] = (float)v->u.arr.items[i]->u.num;
    }
    return true;
}

static void copy_str_safe(char *dst, size_t dst_len, const char *src) {
    if (!dst || dst_len == 0) return;
    if (!src) { dst[0] = '\0'; return; }
    size_t n = strlen(src);
    if (n >= dst_len) n = dst_len - 1;
    memcpy(dst, src, n);
    dst[n] = '\0';
}

/* -------------------------------------------------------------------------- */
/* Scene Config Parsing & Evaluation                                          */
/* -------------------------------------------------------------------------- */

void dm_scene_init_defaults(DmSceneConfig *cfg) {
    memset(cfg, 0, sizeof(*cfg));
    cfg->theme = DM_THEME_LIGHT;
    cfg->surface = DM_SURFACE_NONE;
    cfg->duration = 10.0f;
    cfg->fps = 30;
    cfg->fov = 34.0f;
    cfg->width = 1920;
    cfg->height = 1080;
    copy_str_safe(cfg->output, sizeof(cfg->output), "demo.mp4");
}

void dm_scene_free(DmSceneConfig *cfg) {
    if (!cfg) return;
    free(cfg->tints);
    free(cfg->chapters);
    free(cfg->keyframes);
    free(cfg->preview_times);
    free(cfg->cursor_keys);
    free(cfg->clicks);
    memset(cfg, 0, sizeof(*cfg));
}

static bool str_eq_ci(const char *a, const char *b) {
    while (*a && *b) {
        if (tolower((unsigned char)*a) != tolower((unsigned char)*b)) return false;
        a++;
        b++;
    }
    return *a == '\0' && *b == '\0';
}

bool dm_scene_parse_json(const char *json_text, DmSceneConfig *out_cfg, char *err_buf, size_t err_buf_len) {
    if (err_buf && err_buf_len > 0) err_buf[0] = '\0';
    if (!json_text || !out_cfg) {
        if (err_buf && err_buf_len > 0) snprintf(err_buf, err_buf_len, "null input");
        return false;
    }

    dm_scene_init_defaults(out_cfg);

    JsonParser parser;
    memset(&parser, 0, sizeof(parser));
    parser.src = json_text;
    parser.len = strlen(json_text);
    parser.err = err_buf;
    parser.err_len = err_buf_len;

    JsonVal *root = jp_parse_value(&parser);
    if (!root) return false;
    jp_skip_ws(&parser);
    if (parser.pos != parser.len) {
        jp_set_err(&parser, "trailing data after JSON root");
        json_free(root);
        return false;
    }
    if (root->type != J_OBJ) {
        if (err_buf && err_buf_len > 0) snprintf(err_buf, err_buf_len, "scene.json root must be an object");
        json_free(root);
        return false;
    }

    const JsonVal *v = NULL;
    if ((v = jobj_get(root, "theme")) && v->type == J_STR) {
        out_cfg->theme = str_eq_ci(v->u.str, "dark") ? DM_THEME_DARK : DM_THEME_LIGHT;
    }
    if ((v = jobj_get(root, "surface")) && v->type == J_STR) {
        if (str_eq_ci(v->u.str, "oled")) out_cfg->surface = DM_SURFACE_OLED;
        else if (str_eq_ci(v->u.str, "lcd")) out_cfg->surface = DM_SURFACE_LCD;
        else out_cfg->surface = DM_SURFACE_NONE;
    }
    if ((v = jobj_get(root, "duration")) && v->type == J_NUM && v->u.num > 0.0) {
        out_cfg->duration = (float)v->u.num;
    }
    if ((v = jobj_get(root, "fps")) && v->type == J_NUM && v->u.num >= 1.0) {
        out_cfg->fps = (int)llround(v->u.num);
    }
    if ((v = jobj_get(root, "fov")) && v->type == J_NUM && v->u.num > 1.0 && v->u.num < 179.0) {
        out_cfg->fov = (float)v->u.num;
    }
    if ((v = jobj_get(root, "width")) && v->type == J_NUM && v->u.num >= 64.0) {
        out_cfg->width = (int)llround(v->u.num);
    }
    if ((v = jobj_get(root, "height")) && v->type == J_NUM && v->u.num >= 64.0) {
        out_cfg->height = (int)llround(v->u.num);
    }
    if ((v = jobj_get(root, "bloom")) && v->type == J_NUM && v->u.num >= 0.0) {
        out_cfg->bloom = dm_clampf((float)v->u.num, 0.0f, 2.0f);
    }
    if ((v = jobj_get(root, "hdr")) && v->type == J_BOOL) {
        out_cfg->hdr = v->u.b;
    }
    if ((v = jobj_get(root, "output")) && v->type == J_STR) {
        copy_str_safe(out_cfg->output, sizeof(out_cfg->output), v->u.str);
    }
    if ((v = jobj_get(root, "source_image")) && v->type == J_STR) {
        const char *s = v->u.str;
        while (*s == '/') s++;
        copy_str_safe(out_cfg->source_image, sizeof(out_cfg->source_image), s);
    }

    /* Tints */
    if ((v = jobj_get(root, "tints")) && v->type == J_ARR && v->u.arr.len > 0) {
        out_cfg->tints = (DmTint *)calloc(v->u.arr.len, sizeof(DmTint));
        if (!out_cfg->tints) { json_free(root); dm_scene_free(out_cfg); return false; }
        for (size_t i = 0; i < v->u.arr.len; i++) {
            const JsonVal *item = v->u.arr.items[i];
            if (item->type != J_OBJ) continue;
            DmTint tint;
            memset(&tint, 0, sizeof(tint));
            jval_to_float(jobj_get(item, "t"), &tint.t);
            const JsonVal *c = jobj_get(item, "color");
            float srgb[3] = {0.0f, 0.8078f, 1.0f};
            float lin[3]  = {0.0f, 0.6172f, 1.0f};
            if (c && c->type == J_STR) {
                dm_parse_hex_color(c->u.str, srgb, lin);
            }
            tint.sr = srgb[0]; tint.sg = srgb[1]; tint.sb = srgb[2];
            tint.r  = lin[0];  tint.g  = lin[1];  tint.b  = lin[2];
            out_cfg->tints[out_cfg->tint_count++] = tint;
        }
    }

    /* Chapters */
    if ((v = jobj_get(root, "chapters")) && v->type == J_ARR && v->u.arr.len > 0) {
        out_cfg->chapters = (DmChapter *)calloc(v->u.arr.len, sizeof(DmChapter));
        if (!out_cfg->chapters) { json_free(root); dm_scene_free(out_cfg); return false; }
        for (size_t i = 0; i < v->u.arr.len; i++) {
            const JsonVal *item = v->u.arr.items[i];
            if (item->type != J_OBJ) continue;
            DmChapter ch;
            memset(&ch, 0, sizeof(ch));
            ch.end = out_cfg->duration;
            jval_to_float(jobj_get(item, "end"), &ch.end);
            ch.accent_srgb[0] = 56.0f / 255.0f;
            ch.accent_srgb[1] = 189.0f / 255.0f;
            ch.accent_srgb[2] = 248.0f / 255.0f;
            const JsonVal *col = jobj_get(item, "color");
            if (col && col->type == J_STR) {
                dm_parse_hex_color(col->u.str, ch.accent_srgb, NULL);
            }
            const JsonVal *tag = jobj_get(item, "tag");
            if (tag && tag->type == J_STR) copy_str_safe(ch.tag, sizeof(ch.tag), tag->u.str);
            const JsonVal *txt = jobj_get(item, "text");
            if (txt && txt->type == J_STR) copy_str_safe(ch.text, sizeof(ch.text), txt->u.str);
            out_cfg->chapters[out_cfg->chapter_count++] = ch;
        }
    }

    /* Keyframes */
    if ((v = jobj_get(root, "keyframes")) && v->type == J_ARR && v->u.arr.len > 0) {
        out_cfg->keyframes = (DmKeyframe *)calloc(v->u.arr.len, sizeof(DmKeyframe));
        if (!out_cfg->keyframes) { json_free(root); dm_scene_free(out_cfg); return false; }
        for (size_t i = 0; i < v->u.arr.len; i++) {
            const JsonVal *item = v->u.arr.items[i];
            if (item->type != J_OBJ) continue;
            DmKeyframe kf;
            memset(&kf, 0, sizeof(kf));
            kf.aperture = 0.4f;
            jval_to_float(jobj_get(item, "t"), &kf.t);
            jval_to_vec3(jobj_get(item, "cam"), kf.cam);
            jval_to_vec3(jobj_get(item, "look"), kf.look);
            jval_to_float(jobj_get(item, "aperture"), &kf.aperture);
            out_cfg->keyframes[out_cfg->keyframe_count++] = kf;
        }
    }
    if (out_cfg->keyframe_count == 0) {
        /* Default 2 keyframes matching studio.html */
        out_cfg->keyframes = (DmKeyframe *)calloc(2, sizeof(DmKeyframe));
        if (!out_cfg->keyframes) { json_free(root); dm_scene_free(out_cfg); return false; }
        out_cfg->keyframes[0] = (DmKeyframe){ 0.0f, {-2.4f, 0.9f, 16.4f}, {0.0f, 0.0f, 0.0f}, 0.4f };
        out_cfg->keyframes[1] = (DmKeyframe){ out_cfg->duration, {1.8f, 0.8f, 16.4f}, {0.0f, 0.0f, 0.0f}, 0.4f };
        out_cfg->keyframe_count = 2;
    }

    /* Preview times */
    if ((v = jobj_get(root, "preview_times")) && v->type == J_ARR && v->u.arr.len > 0) {
        out_cfg->preview_times = (float *)calloc(v->u.arr.len, sizeof(float));
        if (!out_cfg->preview_times) { json_free(root); dm_scene_free(out_cfg); return false; }
        for (size_t i = 0; i < v->u.arr.len; i++) {
            if (v->u.arr.items[i]->type == J_NUM) {
                out_cfg->preview_times[out_cfg->preview_time_count++] = (float)v->u.arr.items[i]->u.num;
            }
        }
    }

    /* Optional procedural cursor keyframes */
    if ((v = jobj_get(root, "cursor")) && v->type == J_ARR && v->u.arr.len > 0) {
        out_cfg->cursor_keys = (DmCursorKeyframe *)calloc(v->u.arr.len, sizeof(DmCursorKeyframe));
        if (!out_cfg->cursor_keys) { json_free(root); dm_scene_free(out_cfg); return false; }
        for (size_t i = 0; i < v->u.arr.len; i++) {
            const JsonVal *item = v->u.arr.items[i];
            if (item->type != J_OBJ) continue;
            DmCursorKeyframe ck = {0.0f, 960.0f, 540.0f, 1.0f};
            jval_to_float(jobj_get(item, "t"), &ck.t);
            jval_to_float(jobj_get(item, "x"), &ck.x);
            jval_to_float(jobj_get(item, "y"), &ck.y);
            jval_to_float(jobj_get(item, "opacity"), &ck.opacity);
            out_cfg->cursor_keys[out_cfg->cursor_key_count++] = ck;
        }
    }

    /* Optional anchored click ripples */
    if ((v = jobj_get(root, "clicks")) && v->type == J_ARR && v->u.arr.len > 0) {
        out_cfg->clicks = (DmClickEvent *)calloc(v->u.arr.len, sizeof(DmClickEvent));
        if (!out_cfg->clicks) { json_free(root); dm_scene_free(out_cfg); return false; }
        for (size_t i = 0; i < v->u.arr.len; i++) {
            const JsonVal *item = v->u.arr.items[i];
            if (item->type != J_OBJ) continue;
            DmClickEvent ce;
            memset(&ce, 0, sizeof(ce));
            ce.duration = 0.55f;
            dm_parse_hex_color("#38bdf8", NULL, ce.color_linear);
            jval_to_float(jobj_get(item, "t"), &ce.t);
            jval_to_float(jobj_get(item, "x"), &ce.x);
            jval_to_float(jobj_get(item, "y"), &ce.y);
            jval_to_float(jobj_get(item, "duration"), &ce.duration);
            const JsonVal *col = jobj_get(item, "color");
            if (col && col->type == J_STR) dm_parse_hex_color(col->u.str, NULL, ce.color_linear);
            out_cfg->clicks[out_cfg->click_count++] = ce;
        }
    }

    json_free(root);
    return true;
}

bool dm_scene_load_file(const char *path, DmSceneConfig *out_cfg, char *err_buf, size_t err_buf_len) {
    FILE *fp = fopen(path, "rb");
    if (!fp) {
        if (err_buf && err_buf_len > 0) snprintf(err_buf, err_buf_len, "could not open %s", path);
        return false;
    }
    if (fseek(fp, 0, SEEK_END) != 0) { fclose(fp); return false; }
    long sz = ftell(fp);
    if (sz < 0 || sz > 32 * 1024 * 1024) {
        fclose(fp);
        if (err_buf && err_buf_len > 0) snprintf(err_buf, err_buf_len, "invalid file size for %s", path);
        return false;
    }
    rewind(fp);
    char *buf = (char *)malloc((size_t)sz + 1);
    if (!buf) { fclose(fp); return false; }
    size_t nread = fread(buf, 1, (size_t)sz, fp);
    fclose(fp);
    buf[nread] = '\0';

    bool ok = dm_scene_parse_json(buf, out_cfg, err_buf, err_buf_len);
    free(buf);
    return ok;
}

/* Matches studio.html sampleTrack() Catmull-Rom with smoothstep parameter s */
static float catmull_rom(float p0, float p1, float p2, float p3, float s) {
    float s2 = s * s;
    float s3 = s2 * s;
    return 0.5f * (
        (2.0f * p1) +
        (-p0 + p2) * s +
        (2.0f * p0 - 5.0f * p1 + 4.0f * p2 - p3) * s2 +
        (-p0 + 3.0f * p1 - 3.0f * p2 + p3) * s3
    );
}

static void sample_keyframes(
    const DmKeyframe *pts,
    size_t n,
    float t,
    float out_cam[3],
    float out_look[3],
    float *out_aperture
) {
    if (n == 0) {
        out_cam[0] = 0.0f; out_cam[1] = 0.0f; out_cam[2] = 16.0f;
        out_look[0] = 0.0f; out_look[1] = 0.0f; out_look[2] = 0.0f;
        *out_aperture = 0.4f;
        return;
    }
    if (n == 1) {
        memcpy(out_cam, pts[0].cam, sizeof(float) * 3);
        memcpy(out_look, pts[0].look, sizeof(float) * 3);
        *out_aperture = pts[0].aperture;
        return;
    }
    size_t i = 0;
    while (i + 2 < n && t > pts[i + 1].t) {
        i++;
    }
    const DmKeyframe *k0 = &pts[i > 0 ? i - 1 : 0];
    const DmKeyframe *k1 = &pts[i];
    const DmKeyframe *k2 = &pts[(i + 1 < n) ? i + 1 : n - 1];
    const DmKeyframe *k3 = &pts[(i + 2 < n) ? i + 2 : n - 1];

    float dt = k2->t - k1->t;
    if (dt < 0.0001f) dt = 0.0001f;
    float u = dm_clampf((t - k1->t) / dt, 0.0f, 1.0f);
    float s = u * u * (3.0f - 2.0f * u);

    for (int c = 0; c < 3; c++) {
        out_cam[c]  = catmull_rom(k0->cam[c],  k1->cam[c],  k2->cam[c],  k3->cam[c],  s);
        out_look[c] = catmull_rom(k0->look[c], k1->look[c], k2->look[c], k3->look[c], s);
    }
    *out_aperture = catmull_rom(k0->aperture, k1->aperture, k2->aperture, k3->aperture, s);
}

void dm_scene_eval_frame(
    const DmSceneConfig *cfg,
    float t,
    float tilt_scale,
    float aperture_scale,
    DmFrameState *out
) {
    memset(out, 0, sizeof(*out));
    out->t = t;

    float ap = 0.4f;
    sample_keyframes(cfg->keyframes, cfg->keyframe_count, t, out->cam_pos, out->look_pos, &ap);
    out->cam_pos[0] *= tilt_scale;
    out->aperture = ap * aperture_scale;

    float dx = out->cam_pos[0] - out->look_pos[0];
    float dy = out->cam_pos[1] - out->look_pos[1];
    float dz = out->cam_pos[2] - out->look_pos[2];
    out->focus_dist = sqrtf(dx * dx + dy * dy + dz * dz);

    float dur = cfg->duration > 0.0001f ? cfg->duration : 10.0f;
    out->sheen_pos = 0.18f + (t / dur) * 0.78f;
    out->macro_blend = 1.0f - dm_smoothstep(5.5f, 11.5f, out->focus_dist);

    /* Default tints matching studio.html */
    if (cfg->theme == DM_THEME_DARK) {
        dm_parse_hex_color("#00ceff", NULL, out->tint_linear);
        memcpy(out->rim_light_color, out->tint_linear, sizeof(float) * 3);
        memcpy(out->border_glow, out->tint_linear, sizeof(float) * 3);
    } else {
        dm_parse_hex_color("#dbeafe", NULL, out->tint_linear);
        dm_parse_hex_color("#e0ecff", NULL, out->rim_light_color);
        dm_parse_hex_color("#94a3b8", NULL, out->border_glow);
    }

    if (cfg->tint_count > 0) {
        float cur[3] = { cfg->tints[0].r, cfg->tints[0].g, cfg->tints[0].b };
        for (size_t i = 1; i < cfg->tint_count; i++) {
            float w = dm_smoothstep(cfg->tints[i].t - 0.4f, cfg->tints[i].t + 0.4f, t);
            cur[0] = cur[0] + (cfg->tints[i].r - cur[0]) * w;
            cur[1] = cur[1] + (cfg->tints[i].g - cur[1]) * w;
            cur[2] = cur[2] + (cfg->tints[i].b - cur[2]) * w;
        }
        memcpy(out->tint_linear, cur, sizeof(float) * 3);
        if (cfg->theme == DM_THEME_DARK) {
            memcpy(out->rim_light_color, cur, sizeof(float) * 3);
            memcpy(out->border_glow, cur, sizeof(float) * 3);
        }
    }

    /* Active chapter */
    out->active_chapter = -1;
    if (cfg->chapter_count > 0) {
        out->active_chapter = (int)(cfg->chapter_count - 1);
        for (size_t i = 0; i < cfg->chapter_count; i++) {
            if (t < cfg->chapters[i].end) {
                out->active_chapter = (int)i;
                break;
            }
        }
    }

    /* Optional procedural cursor */
    if (cfg->cursor_key_count > 0) {
        out->has_cursor = true;
        const DmCursorKeyframe *ck = cfg->cursor_keys;
        size_t n = cfg->cursor_key_count;
        float cx = ck[0].x, cy = ck[0].y, cop = ck[0].opacity;
        if (n > 1) {
            size_t i = 0;
            while (i + 2 < n && t > ck[i + 1].t) i++;
            const DmCursorKeyframe *a = &ck[i];
            const DmCursorKeyframe *b = &ck[i + 1];
            float dt = b->t - a->t;
            float u = (dt > 1e-5f) ? dm_clampf((t - a->t) / dt, 0.0f, 1.0f) : 1.0f;
            float s = u * u * (3.0f - 2.0f * u);
            cx = a->x + (b->x - a->x) * s;
            cy = a->y + (b->y - a->y) * s;
            cop = a->opacity + (b->opacity - a->opacity) * s;
        }
        /* Convert 1920x1080 top-left px to bottom-left UV */
        out->cursor_uv[0] = cx / 1920.0f;
        out->cursor_uv[1] = 1.0f - (cy / 1080.0f);
        out->cursor_opacity = dm_clampf(cop, 0.0f, 1.0f);
    }

    /* Optional anchored click ripples */
    out->active_click_count = 0;
    for (size_t i = 0; i < cfg->click_count && out->active_click_count < DM_MAX_ACTIVE_CLICKS; i++) {
        const DmClickEvent *ce = &cfg->clicks[i];
        float dt = t - ce->t;
        if (dt >= 0.0f && dt <= ce->duration && ce->duration > 1e-4f) {
            DmActiveClick *ac = &out->active_clicks[out->active_click_count++];
            ac->x = ce->x / 1920.0f;
            ac->y = 1.0f - (ce->y / 1080.0f);
            ac->progress = dt / ce->duration;
            memcpy(ac->color, ce->color_linear, sizeof(float) * 3);
        }
    }
}

size_t dm_compute_preview_indices(
    const DmSceneConfig *cfg,
    int fps,
    int total_frames,
    int *out_indices,
    size_t max_indices
) {
    if (!cfg || !out_indices || max_indices == 0 || total_frames <= 0) return 0;
    size_t count = 0;

    if (cfg->preview_time_count > 0) {
        for (size_t i = 0; i < cfg->preview_time_count && count < max_indices; i++) {
            int idx = (int)llround((double)cfg->preview_times[i] * (double)fps);
            if (idx < 0) idx = 0;
            if (idx >= total_frames) idx = total_frames - 1;
            out_indices[count++] = idx;
        }
        return count;
    }

    if (cfg->chapter_count > 0) {
        float prev = 0.0f;
        for (size_t i = 0; i < cfg->chapter_count && count < max_indices; i++) {
            float end = cfg->chapters[i].end < cfg->duration ? cfg->chapters[i].end : cfg->duration;
            float mid = prev + (end - prev) * 0.65f;
            int idx = (int)llround((double)mid * (double)fps);
            if (idx < 0) idx = 0;
            if (idx >= total_frames) idx = total_frames - 1;
            out_indices[count++] = idx;
            prev = end;
        }
        return count;
    }

    static const float fracs[5] = { 0.0f, 0.25f, 0.5f, 0.75f, 0.95f };
    for (size_t i = 0; i < 5 && count < max_indices; i++) {
        int idx = (int)((float)total_frames * fracs[i]);
        if (idx < 0) idx = 0;
        if (idx >= total_frames) idx = total_frames - 1;
        out_indices[count++] = idx;
    }
    return count;
}
