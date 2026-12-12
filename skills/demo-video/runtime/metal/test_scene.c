#include "scene.h"

#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

static bool nearf(float a, float b, float eps) {
    return fabsf(a - b) <= eps;
}

static void test_color_and_math(void) {
    float srgb[3], lin[3];
    assert(dm_parse_hex_color("#00ceff", srgb, lin));
    assert(nearf(srgb[0], 0.0f, 1e-5f));
    assert(nearf(srgb[1], 206.0f / 255.0f, 1e-5f));
    assert(nearf(srgb[2], 1.0f, 1e-5f));
    assert(nearf(lin[0], 0.0f, 1e-5f));
    assert(nearf(lin[2], 1.0f, 1e-5f));
    assert(lin[1] < srgb[1] && lin[1] > 0.55f);

    /* Short hex */
    assert(dm_parse_hex_color("#fff", srgb, lin));
    assert(nearf(lin[0], 1.0f, 1e-5f) && nearf(lin[1], 1.0f, 1e-5f) && nearf(lin[2], 1.0f, 1e-5f));
    assert(!dm_parse_hex_color("#zzzzzz", srgb, lin));
    assert(!dm_parse_hex_color("invalid", srgb, lin));

    /* Perspective projection Metal Z bounds: z_view = -near -> 0.0, z_view = -far -> 1.0 */
    float proj[16];
    dm_mat4_perspective_metal(34.0f, 16.0f / 9.0f, 0.5f, 65.0f, proj);
    float z_near = (proj[10] * (-0.5f) + proj[14]) / (proj[11] * (-0.5f));
    float z_far  = (proj[10] * (-65.0f) + proj[14]) / (proj[11] * (-65.0f));
    assert(nearf(z_near, 0.0f, 1e-5f));
    assert(nearf(z_far, 1.0f, 1e-5f));
}

static void test_json_and_spline(void) {
    const char *json =
        "{"
        "  \"theme\": \"dark\","
        "  \"surface\": \"oled\","
        "  \"duration\": 12.0,"
        "  \"fps\": 60,"
        "  \"fov\": 34,"
        "  \"output\": \"clip.mp4\","
        "  \"source_image\": \"/frames2d/source.png\","
        "  \"tints\": ["
        "    {\"t\": 0.0, \"color\": \"#00ceff\"},"
        "    {\"t\": 6.0, \"color\": \"#f59e0b\"}"
        "  ],"
        "  \"chapters\": ["
        "    {\"end\": 5.0, \"color\": \"#38bdf8\", \"tag\": \"APP-1\", \"text\": \"Intro \\u00b7 Start\"},"
        "    {\"end\": 12.0, \"color\": \"#f59e0b\", \"tag\": \"APP-2\", \"text\": \"Finale\"}"
        "  ],"
        "  \"keyframes\": ["
        "    {\"t\": 0.0, \"cam\": [-2.0, 0.5, 16.0], \"look\": [0.0, 0.0, 0.0], \"aperture\": 0.35},"
        "    {\"t\": 6.0, \"cam\": [1.5, 0.0, 8.0], \"look\": [0.5, -0.2, 0.0], \"aperture\": 1.10},"
        "    {\"t\": 12.0, \"cam\": [2.0, 0.5, 16.0], \"look\": [0.0, 0.0, 0.0], \"aperture\": 0.40}"
        "  ],"
        "  \"cursor\": ["
        "    {\"t\": 0.0, \"x\": 100, \"y\": 200, \"opacity\": 1.0},"
        "    {\"t\": 6.0, \"x\": 960, \"y\": 540, \"opacity\": 1.0}"
        "  ],"
        "  \"clicks\": ["
        "    {\"t\": 5.9, \"x\": 960, \"y\": 540, \"duration\": 0.5, \"color\": \"#38bdf8\"}"
        "  ]"
        "}";

    DmSceneConfig cfg;
    char err[256] = {0};
    assert(dm_scene_parse_json(json, &cfg, err, sizeof(err)));
    assert(cfg.theme == DM_THEME_DARK);
    assert(cfg.surface == DM_SURFACE_OLED);
    assert(nearf(cfg.duration, 12.0f, 1e-5f));
    assert(cfg.fps == 60);
    assert(strcmp(cfg.source_image, "frames2d/source.png") == 0);
    assert(cfg.keyframe_count == 3);
    assert(cfg.chapter_count == 2);
    assert(cfg.tint_count == 2);
    assert(cfg.cursor_key_count == 2);
    assert(cfg.click_count == 1);

    /* Endpoint exactness */
    DmFrameState st0, st_mid, st_end;
    dm_scene_eval_frame(&cfg, 0.0f, 1.0f, 1.0f, &st0);
    assert(nearf(st0.cam_pos[0], -2.0f, 1e-4f));
    assert(nearf(st0.cam_pos[2], 16.0f, 1e-4f));
    assert(nearf(st0.aperture, 0.35f, 1e-4f));
    assert(st0.active_chapter == 0);
    assert(nearf(st0.macro_blend, 0.0f, 1e-4f));
    assert(st0.has_cursor);
    assert(st0.active_click_count == 0);

    /* Midpoint at t = 6.0 */
    dm_scene_eval_frame(&cfg, 6.0f, 1.0f, 1.0f, &st_mid);
    assert(nearf(st_mid.cam_pos[0], 1.5f, 1e-4f));
    assert(nearf(st_mid.cam_pos[2], 8.0f, 1e-4f));
    assert(nearf(st_mid.aperture, 1.10f, 1e-4f));
    assert(st_mid.active_chapter == 1);
    assert(st_mid.macro_blend > 0.3f && st_mid.macro_blend < 0.8f);
    assert(st_mid.active_click_count == 1);
    assert(nearf(st_mid.active_clicks[0].progress, 0.2f, 1e-4f));
    assert(nearf(st_mid.cursor_uv[0], 0.5f, 1e-4f));
    assert(nearf(st_mid.cursor_uv[1], 0.5f, 1e-4f));

    /* End at t = 12.0 */
    dm_scene_eval_frame(&cfg, 12.0f, 1.0f, 1.0f, &st_end);
    assert(nearf(st_end.cam_pos[0], 2.0f, 1e-4f));
    assert(nearf(st_end.cam_pos[2], 16.0f, 1e-4f));
    assert(nearf(st_end.sheen_pos, 0.18f + 0.78f, 1e-4f));

    /* Preview indices */
    int idxs[8];
    size_t n = dm_compute_preview_indices(&cfg, 60, 720, idxs, 8);
    assert(n == 2);
    assert(idxs[0] == (int)llround(5.0 * 0.65 * 60.0));
    assert(idxs[1] == (int)llround((5.0 + 7.0 * 0.65) * 60.0));

    dm_scene_free(&cfg);
}

static void test_malformed_json_no_leaks(void) {
    const char *bad_inputs[] = {
        "",
        "{",
        "{\"a\": [1, 2,}",
        "{\"a\": \"unterminated",
        "[]",
        "{\"a\": 1} trailing",
        "{\"s\": \"\\u12\"}",
        "{\"x\": -}",
    };
    for (size_t i = 0; i < sizeof(bad_inputs) / sizeof(bad_inputs[0]); i++) {
        DmSceneConfig cfg;
        char err[256] = {0};
        bool ok = dm_scene_parse_json(bad_inputs[i], &cfg, err, sizeof(err));
        assert(!ok);
        assert(err[0] != '\0');
        dm_scene_free(&cfg);
    }
}

int main(void) {
    test_color_and_math();
    test_json_and_spline();
    test_malformed_json_no_leaks();
    printf("All C99 scene/math/JSON unit tests passed!\n");
    return 0;
}
