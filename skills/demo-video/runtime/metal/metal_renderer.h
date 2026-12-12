#ifndef DEMO_METAL_RENDERER_H
#define DEMO_METAL_RENDERER_H

#include "scene.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct DmMetalRenderer DmMetalRenderer;

typedef enum {
    DM_PIX_RGBA8 = 0,
    DM_PIX_RGBA16 = 1,
    DM_PIX_NV12 = 2
} DmReadbackFormat;

DmMetalRenderer *dm_renderer_create(
    int width,
    int height,
    DmReadbackFormat readback_fmt,
    const DmSceneConfig *cfg,
    char *err_buf,
    size_t err_buf_len
);

void dm_renderer_destroy(DmMetalRenderer *r);

/* Load (or reuse cached) 2D screen image PNG/JPEG onto GPU with mipmaps */
bool dm_renderer_set_screen_image(
    DmMetalRenderer *r,
    const char *image_path,
    char *err_buf,
    size_t err_buf_len
);

/* Render a single frame into slot (0 or 1 for double-buffering).
 * Returns true if command buffer was encoded & committed. */
bool dm_renderer_submit_frame(
    DmMetalRenderer *r,
    const DmSceneConfig *cfg,
    const DmFrameState *state,
    bool debug_passes,
    int slot,
    char *err_buf,
    size_t err_buf_len
);

/* Wait for slot to finish GPU execution and return read-only pointer to
 * tightly packed RGBA8 (4 Bpp), RGBA16Unorm (8 Bpp), or NV12 pixels. */
const void *dm_renderer_wait_slot(DmMetalRenderer *r, int slot, size_t *out_bytes);

/* Interactive MTKView presentation hooks (Objective-C callers pass id<MTLTexture>/id<MTLDrawable>) */
void *dm_renderer_mtl_device(DmMetalRenderer *r);
bool dm_renderer_present_frame(
    DmMetalRenderer *r,
    const DmSceneConfig *cfg,
    const DmFrameState *state,
    bool debug_passes,
    void *mtl_target_texture,
    void *mtl_drawable,
    char *err_buf,
    size_t err_buf_len
);

/* Write tightly packed RGBA8 pixels to a PNG file via ImageIO. */
bool dm_write_png_rgba8(
    const char *path,
    int width,
    int height,
    const uint8_t *rgba,
    char *err_buf,
    size_t err_buf_len
);

#endif /* DEMO_METAL_RENDERER_H */
