#ifndef DEMO_METAL_SCENE_H
#define DEMO_METAL_SCENE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define DM_MAX_PATH 1024
#define DM_MAX_TEXT 512
#define DM_MAX_TAG  128
#define DM_MAX_ACTIVE_CLICKS 8

typedef enum {
    DM_THEME_LIGHT = 0,
    DM_THEME_DARK  = 1
} DmTheme;

typedef enum {
    DM_SURFACE_NONE = 0,
    DM_SURFACE_LCD  = 1,
    DM_SURFACE_OLED = 2
} DmSurface;

typedef struct {
    float t;
    float r, g, b;       /* linear RGB (sRGB decoded, matching THREE.Color) */
    float sr, sg, sb;    /* raw sRGB 0..1 */
} DmTint;

typedef struct {
    float end;
    float accent_srgb[3];
    char tag[DM_MAX_TAG];
    char text[DM_MAX_TEXT];
} DmChapter;

typedef struct {
    float t;
    float cam[3];
    float look[3];
    float aperture;
} DmKeyframe;

typedef struct {
    float t;
    float x;       /* 0..1920 pixel coordinates */
    float y;       /* 0..1080 pixel coordinates */
    float opacity; /* 0..1 */
} DmCursorKeyframe;

typedef struct {
    float t;
    float x;        /* 0..1920 pixel coordinates */
    float y;        /* 0..1080 pixel coordinates */
    float duration; /* ripple lifetime in seconds */
    float color_linear[3];
} DmClickEvent;

typedef struct {
    DmTheme theme;
    DmSurface surface;
    float duration;
    int fps;
    float fov;
    int width;
    int height;
    float bloom;     /* 0.0 (default, bit-exact SDR parity) .. 1.0 subtle highlight bloom */
    bool hdr;        /* false (default SDR) | true (HDR10 Rec.2020 PQ for hevc10) */
    char output[DM_MAX_PATH];
    char source_image[DM_MAX_PATH];

    DmTint *tints;
    size_t tint_count;

    DmChapter *chapters;
    size_t chapter_count;

    DmKeyframe *keyframes;
    size_t keyframe_count;

    float *preview_times;
    size_t preview_time_count;

    DmCursorKeyframe *cursor_keys;
    size_t cursor_key_count;

    DmClickEvent *clicks;
    size_t click_count;
} DmSceneConfig;

typedef struct {
    float x, y;         /* normalized UV (0..1, bottom-left origin) */
    float progress;     /* 0..1 */
    float color[3];     /* linear RGB */
} DmActiveClick;

typedef struct {
    float t;
    float cam_pos[3];
    float look_pos[3];
    float focus_dist;
    float aperture;
    float sheen_pos;
    float macro_blend;
    float tint_linear[3];
    float rim_light_color[3];
    float border_glow[3];
    int active_chapter; /* -1 if no chapters */

    bool has_cursor;
    float cursor_uv[2]; /* bottom-left UV 0..1 */
    float cursor_opacity;

    int active_click_count;
    DmActiveClick active_clicks[DM_MAX_ACTIVE_CLICKS];
} DmFrameState;

/* Color & math utilities */
float dm_clampf(float v, float lo, float hi);
float dm_smoothstep(float e0, float e1, float x);
float dm_srgb_to_linear(float c);
bool dm_parse_hex_color(const char *hex, float out_srgb[3], float out_linear[3]);

/* Matrix math (column-major 4x4, right-handed, Metal Z in [0, 1]) */
void dm_mat4_identity(float out[16]);
void dm_mat4_mul(const float a[16], const float b[16], float out[16]);
void dm_mat4_translate(float x, float y, float z, float out[16]);
void dm_mat4_perspective_metal(float fov_deg, float aspect, float near_z, float far_z, float out[16]);
void dm_mat4_look_at(const float eye[3], const float target[3], const float up[3], float out[16]);

/* Scene config lifecycle & evaluation */
void dm_scene_init_defaults(DmSceneConfig *cfg);
void dm_scene_free(DmSceneConfig *cfg);
bool dm_scene_parse_json(const char *json_text, DmSceneConfig *out_cfg, char *err_buf, size_t err_buf_len);
bool dm_scene_load_file(const char *path, DmSceneConfig *out_cfg, char *err_buf, size_t err_buf_len);

void dm_scene_eval_frame(
    const DmSceneConfig *cfg,
    float t,
    float tilt_scale,
    float aperture_scale,
    DmFrameState *out_state
);

size_t dm_compute_preview_indices(
    const DmSceneConfig *cfg,
    int fps,
    int total_frames,
    int *out_indices,
    size_t max_indices
);

#endif /* DEMO_METAL_SCENE_H */
