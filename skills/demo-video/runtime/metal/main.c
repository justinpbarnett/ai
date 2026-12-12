#include "ffmpeg_pipe.h"
#include "metal_preview.h"
#include "metal_renderer.h"
#include "scene.h"

#include <errno.h>
#include <math.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static bool mkdir_p(const char *path) {
    char tmp[DM_MAX_PATH];
    size_t len = strlen(path);
    if (len == 0 || len >= sizeof(tmp)) return false;
    memcpy(tmp, path, len + 1);
    for (size_t i = 1; i < len; i++) {
        if (tmp[i] == '/') {
            tmp[i] = '\0';
            if (mkdir(tmp, 0755) != 0 && errno != EEXIST) return false;
            tmp[i] = '/';
        }
    }
    if (mkdir(tmp, 0755) != 0 && errno != EEXIST) return false;
    return true;
}

static void join_path(char *dst, size_t dst_len, const char *base, const char *rel) {
    if (!rel || rel[0] == '\0') {
        snprintf(dst, dst_len, "%s", base ? base : "");
        return;
    }
    if (rel[0] == '/') {
        snprintf(dst, dst_len, "%s", rel);
        return;
    }
    size_t blen = base ? strlen(base) : 0;
    if (blen > 0 && base[blen - 1] == '/') {
        snprintf(dst, dst_len, "%s%s", base, rel);
    } else if (blen > 0) {
        snprintf(dst, dst_len, "%s/%s", base, rel);
    } else {
        snprintf(dst, dst_len, "%s", rel);
    }
}

static void resolve_frame_image(
    const char *project_dir,
    const DmSceneConfig *cfg,
    const char *override_image,
    int frame_idx,
    char *out_path,
    size_t out_len
) {
    if (override_image && override_image[0] != '\0') {
        snprintf(out_path, out_len, "%s", override_image);
        return;
    }
    if (cfg->source_image[0] != '\0') {
        join_path(out_path, out_len, project_dir, cfg->source_image);
        return;
    }
    char rel[128];
    snprintf(rel, sizeof(rel), "frames2d/frame_%04d.png", frame_idx);
    join_path(out_path, out_len, project_dir, rel);
}

static void print_usage(const char *prog) {
    fprintf(stderr,
        "Usage: %s --dir <project_dir> [options]\n"
        "Options:\n"
        "  --scene <path>          Path to scene.json (default: <dir>/scene.json)\n"
        "  --image <path>          Override static 2D screen texture\n"
        "  --4k                    Render at 3840x2160\n"
        "  --width <px>            Override output width\n"
        "  --height <px>           Override output height\n"
        "  --fps <n>               Override frame rate\n"
        "  --codec <c>             h264 (default) | hevc10 | prores4444\n"
        "  --out <path>            Output video path (default: <dir>/<scene.output>)\n"
        "  --audio <wav>           Optional 48 kHz WAV audio to mux\n"
        "  --debug-passes          Render 2x2 Scene/Depth/CoC/Final breakdown\n"
        "  --preview               Render preview keyframe PNGs to <dir>/frames3d/\n"
        "  --serve                 Open native macOS NSWindow + MTKView live studio\n"
        "  --serve-test-frames <n> Headless smoke test for --serve (renders n frames & exits)\n"
        "  --bloom <amt>           Subtle highlight bloom intensity (default 0.0)\n"
        "  --hdr                   Enable HDR10 Rec.2020 PQ transfer (for --codec hevc10)\n"
        "  --out-frames-dir <dir>  Output directory for PNG frames\n"
        "  --keep-3d               Also save PNG frames during video render\n"
        "  --still <t_sec>         Render a single timestamp to --still-out\n"
        "  --still-out <path.png>  Output PNG path for --still\n"
        "  --benchmark             Benchmark raw GPU+readback FPS (no ffmpeg)\n",
        prog
    );
}

int main(int argc, char **argv) {
    const char *project_dir = NULL;
    const char *scene_path_arg = NULL;
    const char *override_image = NULL;
    const char *out_arg = NULL;
    const char *audio_path = NULL;
    const char *out_frames_dir_arg = NULL;
    const char *still_out = NULL;

    bool four_k = false;
    bool debug_passes = false;
    bool preview = false;
    bool serve = false;
    int serve_test_frames = 0;
    bool keep_3d = false;
    bool benchmark = false;
    bool has_still = false;
    bool has_bloom_arg = false;
    float bloom_arg = 0.0f;
    bool hdr_arg = false;
    float still_t = 0.0f;
    int width_arg = 0;
    int height_arg = 0;
    int fps_arg = 0;
    DmCodec codec = DM_CODEC_H264;

    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (strcmp(a, "--dir") == 0 && i + 1 < argc) {
            project_dir = argv[++i];
        } else if (strcmp(a, "--scene") == 0 && i + 1 < argc) {
            scene_path_arg = argv[++i];
        } else if (strcmp(a, "--image") == 0 && i + 1 < argc) {
            override_image = argv[++i];
        } else if (strcmp(a, "--out") == 0 && i + 1 < argc) {
            out_arg = argv[++i];
        } else if (strcmp(a, "--audio") == 0 && i + 1 < argc) {
            audio_path = argv[++i];
        } else if (strcmp(a, "--out-frames-dir") == 0 && i + 1 < argc) {
            out_frames_dir_arg = argv[++i];
        } else if (strcmp(a, "--still") == 0 && i + 1 < argc) {
            has_still = true;
            still_t = (float)atof(argv[++i]);
        } else if (strcmp(a, "--still-out") == 0 && i + 1 < argc) {
            still_out = argv[++i];
        } else if (strcmp(a, "--width") == 0 && i + 1 < argc) {
            width_arg = atoi(argv[++i]);
        } else if (strcmp(a, "--height") == 0 && i + 1 < argc) {
            height_arg = atoi(argv[++i]);
        } else if (strcmp(a, "--fps") == 0 && i + 1 < argc) {
            fps_arg = atoi(argv[++i]);
        } else if (strcmp(a, "--codec") == 0 && i + 1 < argc) {
            const char *c = argv[++i];
            if (strcmp(c, "h264") == 0) codec = DM_CODEC_H264;
            else if (strcmp(c, "hevc10") == 0) codec = DM_CODEC_HEVC10;
            else if (strcmp(c, "prores4444") == 0) codec = DM_CODEC_PRORES4444;
            else {
                fprintf(stderr, "Unknown codec: %s\n", c);
                return 2;
            }
        } else if (strcmp(a, "--4k") == 0) {
            four_k = true;
        } else if (strcmp(a, "--debug-passes") == 0) {
            debug_passes = true;
        } else if (strcmp(a, "--preview") == 0) {
            preview = true;
        } else if (strcmp(a, "--serve") == 0) {
            serve = true;
        } else if (strcmp(a, "--serve-test-frames") == 0 && i + 1 < argc) {
            serve = true;
            serve_test_frames = atoi(argv[++i]);
        } else if (strcmp(a, "--bloom") == 0 && i + 1 < argc) {
            has_bloom_arg = true;
            bloom_arg = (float)atof(argv[++i]);
        } else if (strcmp(a, "--hdr") == 0) {
            hdr_arg = true;
        } else if (strcmp(a, "--keep-3d") == 0) {
            keep_3d = true;
        } else if (strcmp(a, "--benchmark") == 0) {
            benchmark = true;
        } else if (strcmp(a, "-h") == 0 || strcmp(a, "--help") == 0) {
            print_usage(argv[0]);
            return 0;
        } else {
            fprintf(stderr, "Unknown argument: %s\n", a);
            print_usage(argv[0]);
            return 2;
        }
    }

    if (!project_dir && !scene_path_arg) {
        print_usage(argv[0]);
        return 2;
    }

    char scene_path[DM_MAX_PATH];
    if (scene_path_arg) {
        snprintf(scene_path, sizeof(scene_path), "%s", scene_path_arg);
    } else {
        join_path(scene_path, sizeof(scene_path), project_dir, "scene.json");
    }

    DmSceneConfig cfg;
    char err_buf[512] = {0};
    if (!dm_scene_load_file(scene_path, &cfg, err_buf, sizeof(err_buf))) {
        fprintf(stderr, "Failed to load scene: %s\n", err_buf);
        return 1;
    }

    if (has_bloom_arg) {
        cfg.bloom = dm_clampf(bloom_arg, 0.0f, 2.0f);
    }
    if (hdr_arg) {
        cfg.hdr = true;
    }

    int width = four_k ? 3840 : (width_arg > 0 ? width_arg : cfg.width);
    int height = four_k ? 2160 : (height_arg > 0 ? height_arg : cfg.height);
    int fps = fps_arg > 0 ? fps_arg : cfg.fps;
    int total_frames = (int)llround((double)fps * (double)cfg.duration);
    if (total_frames < 1) total_frames = 1;

    bool want_png_only = preview || has_still || serve;
    bool is_16bit = (!want_png_only && !keep_3d && !benchmark && (codec == DM_CODEC_HEVC10 || codec == DM_CODEC_PRORES4444));
    bool use_nv12 = (!want_png_only && !keep_3d && !benchmark && codec == DM_CODEC_H264 && (width % 2 == 0) && (height % 2 == 0));
    DmReadbackFormat rb_fmt = is_16bit ? DM_PIX_RGBA16 : (use_nv12 ? DM_PIX_NV12 : DM_PIX_RGBA8);

    double t_start = now_sec();
    DmMetalRenderer *renderer = dm_renderer_create(width, height, rb_fmt, &cfg, err_buf, sizeof(err_buf));
    if (!renderer) {
        fprintf(stderr, "Metal renderer init failed: %s\n", err_buf);
        dm_scene_free(&cfg);
        return 1;
    }

    /* Mode 0: Native Interactive Preview (--serve -> NSWindow + MTKView) */
    if (serve) {
        int rc = dm_run_native_preview(
            renderer, &cfg, project_dir, override_image, fps, total_frames, debug_passes, serve_test_frames
        );
        dm_renderer_destroy(renderer);
        dm_scene_free(&cfg);
        return rc;
    }

    /* Mode 1: Single still render */
    if (has_still) {
        int idx = (int)llround((double)still_t * (double)fps);
        if (idx < 0) idx = 0;
        if (idx >= total_frames) idx = total_frames - 1;
        char img_path[DM_MAX_PATH];
        resolve_frame_image(project_dir, &cfg, override_image, idx, img_path, sizeof(img_path));
        if (!dm_renderer_set_screen_image(renderer, img_path, err_buf, sizeof(err_buf))) {
            fprintf(stderr, "Error: %s\n", err_buf);
            dm_renderer_destroy(renderer);
            dm_scene_free(&cfg);
            return 1;
        }
        DmFrameState st;
        dm_scene_eval_frame(&cfg, still_t, 1.0f, 1.0f, &st);
        if (!dm_renderer_submit_frame(renderer, &cfg, &st, debug_passes, 0, err_buf, sizeof(err_buf))) {
            fprintf(stderr, "Render failed: %s\n", err_buf);
            dm_renderer_destroy(renderer);
            dm_scene_free(&cfg);
            return 1;
        }
        size_t bytes = 0;
        const uint8_t *px = (const uint8_t *)dm_renderer_wait_slot(renderer, 0, &bytes);
        char out_png[DM_MAX_PATH];
        if (still_out) {
            snprintf(out_png, sizeof(out_png), "%s", still_out);
        } else {
            join_path(out_png, sizeof(out_png), project_dir, "still.png");
        }
        if (!dm_write_png_rgba8(out_png, width, height, px, err_buf, sizeof(err_buf))) {
            fprintf(stderr, "PNG write failed: %s\n", err_buf);
            dm_renderer_destroy(renderer);
            dm_scene_free(&cfg);
            return 1;
        }
        printf("Metal still written to %s (%dx%d, %.3fs)\n", out_png, width, height, now_sec() - t_start);
        dm_renderer_destroy(renderer);
        dm_scene_free(&cfg);
        return 0;
    }

    /* Mode 2: Preview keyframes */
    if (preview) {
        char frames_dir[DM_MAX_PATH];
        if (out_frames_dir_arg) {
            snprintf(frames_dir, sizeof(frames_dir), "%s", out_frames_dir_arg);
        } else {
            join_path(frames_dir, sizeof(frames_dir), project_dir, "frames3d");
        }
        mkdir_p(frames_dir);

        int indices[256];
        size_t n_idx = dm_compute_preview_indices(&cfg, fps, total_frames, indices, 256);
        for (size_t k = 0; k < n_idx; k++) {
            int idx = indices[k];
            float t = (float)idx / (float)fps;
            char img_path[DM_MAX_PATH];
            resolve_frame_image(project_dir, &cfg, override_image, idx, img_path, sizeof(img_path));
            if (!dm_renderer_set_screen_image(renderer, img_path, err_buf, sizeof(err_buf))) {
                fprintf(stderr, "Error: %s\n", err_buf);
                dm_renderer_destroy(renderer);
                dm_scene_free(&cfg);
                return 1;
            }
            DmFrameState st;
            dm_scene_eval_frame(&cfg, t, 1.0f, 1.0f, &st);
            if (!dm_renderer_submit_frame(renderer, &cfg, &st, debug_passes, 0, err_buf, sizeof(err_buf))) {
                fprintf(stderr, "Render failed: %s\n", err_buf);
                dm_renderer_destroy(renderer);
                dm_scene_free(&cfg);
                return 1;
            }
            size_t bytes = 0;
            const uint8_t *px = (const uint8_t *)dm_renderer_wait_slot(renderer, 0, &bytes);
            char out_png[DM_MAX_PATH];
            snprintf(out_png, sizeof(out_png), "%s/frame_%04d.png", frames_dir, idx);
            if (!dm_write_png_rgba8(out_png, width, height, px, err_buf, sizeof(err_buf))) {
                fprintf(stderr, "PNG write failed: %s\n", err_buf);
                dm_renderer_destroy(renderer);
                dm_scene_free(&cfg);
                return 1;
            }
        }
        double elapsed = now_sec() - t_start;
        printf("Metal preview frames written to %s (%zu frames, %dx%d in %.3fs, %.1f fps)\n",
               frames_dir, n_idx, width, height, elapsed, (double)n_idx / (elapsed > 1e-6 ? elapsed : 1e-6));
        dm_renderer_destroy(renderer);
        dm_scene_free(&cfg);
        return 0;
    }

    /* Mode 3: Raw Metal GPU + Unified-Memory Readback Benchmark */
    if (benchmark) {
        double t_gpu0 = now_sec();
        for (int idx = 0; idx < total_frames; idx++) {
            float t = (float)idx / (float)fps;
            char img_path[DM_MAX_PATH];
            resolve_frame_image(project_dir, &cfg, override_image, idx, img_path, sizeof(img_path));
            if (!dm_renderer_set_screen_image(renderer, img_path, err_buf, sizeof(err_buf))) {
                fprintf(stderr, "Error: %s\n", err_buf);
                dm_renderer_destroy(renderer);
                dm_scene_free(&cfg);
                return 1;
            }
            DmFrameState st;
            dm_scene_eval_frame(&cfg, t, 1.0f, 1.0f, &st);
            int slot = idx & 1;
            if (!dm_renderer_submit_frame(renderer, &cfg, &st, debug_passes, slot, err_buf, sizeof(err_buf))) {
                fprintf(stderr, "Render failed: %s\n", err_buf);
                dm_renderer_destroy(renderer);
                dm_scene_free(&cfg);
                return 1;
            }
            if (idx > 0) {
                size_t prev_bytes = 0;
                (void)dm_renderer_wait_slot(renderer, (idx - 1) & 1, &prev_bytes);
            }
        }
        if (total_frames > 0) {
            size_t last_bytes = 0;
            (void)dm_renderer_wait_slot(renderer, (total_frames - 1) & 1, &last_bytes);
        }
        double dt = now_sec() - t_gpu0;
        printf("BENCHMARK %dx%d %d frames in %.4fs (%.2f FPS)\n",
               width, height, total_frames, dt, (double)total_frames / (dt > 1e-6 ? dt : 1e-6));
        dm_renderer_destroy(renderer);
        dm_scene_free(&cfg);
        return 0;
    }

    /* Mode 4: Full Video Render piped directly to ffmpeg (double-buffered GPU/CPU overlap) */
    char out_video[DM_MAX_PATH];
    if (out_arg) {
        join_path(out_video, sizeof(out_video), project_dir, out_arg);
    } else {
        join_path(out_video, sizeof(out_video), project_dir, cfg.output);
    }

    char frames_dir[DM_MAX_PATH] = {0};
    if (keep_3d) {
        if (out_frames_dir_arg) snprintf(frames_dir, sizeof(frames_dir), "%s", out_frames_dir_arg);
        else join_path(frames_dir, sizeof(frames_dir), project_dir, "frames3d");
        mkdir_p(frames_dir);
    }

    DmFfmpegPipe ff;
    bool hdr_pq = (cfg.hdr && codec == DM_CODEC_HEVC10);
    if (!dm_ffmpeg_open(&ff, width, height, fps, codec, use_nv12, hdr_pq, out_video, audio_path, err_buf, sizeof(err_buf))) {
        fprintf(stderr, "Failed to open ffmpeg pipe: %s\n", err_buf);
        dm_renderer_destroy(renderer);
        dm_scene_free(&cfg);
        return 1;
    }

    double t_render0 = now_sec();
    int prev_idx = -1;
    for (int idx = 0; idx < total_frames; idx++) {
        float t = (float)idx / (float)fps;
        char img_path[DM_MAX_PATH];
        resolve_frame_image(project_dir, &cfg, override_image, idx, img_path, sizeof(img_path));
        if (!dm_renderer_set_screen_image(renderer, img_path, err_buf, sizeof(err_buf))) {
            fprintf(stderr, "Error: %s\n", err_buf);
            dm_ffmpeg_close(&ff);
            dm_renderer_destroy(renderer);
            dm_scene_free(&cfg);
            return 1;
        }

        DmFrameState st;
        dm_scene_eval_frame(&cfg, t, 1.0f, 1.0f, &st);
        int slot = idx & 1;
        if (!dm_renderer_submit_frame(renderer, &cfg, &st, debug_passes, slot, err_buf, sizeof(err_buf))) {
            fprintf(stderr, "Render failed at frame %d: %s\n", idx, err_buf);
            dm_ffmpeg_close(&ff);
            dm_renderer_destroy(renderer);
            dm_scene_free(&cfg);
            return 1;
        }

        /* While GPU renders current frame, flush previous frame to ffmpeg pipe */
        if (prev_idx >= 0) {
            size_t bytes = 0;
            const void *px = dm_renderer_wait_slot(renderer, prev_idx & 1, &bytes);
            if (!dm_ffmpeg_write_frame(&ff, px, bytes)) {
                fprintf(stderr, "ffmpeg pipe write failed at frame %d\n", prev_idx);
                dm_ffmpeg_close(&ff);
                dm_renderer_destroy(renderer);
                dm_scene_free(&cfg);
                return 1;
            }
            if (keep_3d && !is_16bit) {
                char out_png[DM_MAX_PATH];
                snprintf(out_png, sizeof(out_png), "%s/frame_%04d.png", frames_dir, prev_idx);
                (void)dm_write_png_rgba8(out_png, width, height, (const uint8_t *)px, err_buf, sizeof(err_buf));
            }
        }
        prev_idx = idx;

        if ((idx + 1) % 60 == 0 || idx + 1 == total_frames) {
            double dt = now_sec() - t_render0;
            printf("  Metal: %d/%d frames (%.2fs, %.1f fps)\n",
                   idx + 1, total_frames, dt, (double)(idx + 1) / (dt > 1e-6 ? dt : 1e-6));
            fflush(stdout);
        }
    }

    /* Flush final frame */
    if (prev_idx >= 0) {
        size_t bytes = 0;
        const void *px = dm_renderer_wait_slot(renderer, prev_idx & 1, &bytes);
        if (!dm_ffmpeg_write_frame(&ff, px, bytes)) {
            fprintf(stderr, "ffmpeg pipe write failed at final frame %d\n", prev_idx);
            dm_ffmpeg_close(&ff);
            dm_renderer_destroy(renderer);
            dm_scene_free(&cfg);
            return 1;
        }
        if (keep_3d && !is_16bit) {
            char out_png[DM_MAX_PATH];
            snprintf(out_png, sizeof(out_png), "%s/frame_%04d.png", frames_dir, prev_idx);
            (void)dm_write_png_rgba8(out_png, width, height, (const uint8_t *)px, err_buf, sizeof(err_buf));
        }
    }

    int ff_rc = dm_ffmpeg_close(&ff);
    dm_renderer_destroy(renderer);
    dm_scene_free(&cfg);

    if (ff_rc != 0) {
        fprintf(stderr, "ffmpeg exited with status %d\n", ff_rc);
        return 1;
    }

    double total_dt = now_sec() - t_start;
    printf("Done: %s (%dx%d @ %dfps, %d frames in %.2fs, %.1f fps)\n",
           out_video, width, height, fps, total_frames, total_dt,
           (double)total_frames / (total_dt > 1e-6 ? total_dt : 1e-6));
    return 0;
}
