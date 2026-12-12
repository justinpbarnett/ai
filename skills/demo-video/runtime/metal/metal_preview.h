#ifndef DEMO_METAL_PREVIEW_H
#define DEMO_METAL_PREVIEW_H

#include "metal_renderer.h"
#include "scene.h"

#include <stdbool.h>

/* Launch native macOS NSWindow + MTKView interactive studio preview.
 * If test_frames > 0, runs an offscreen headless smoke pass rendering
 * test_frames frames via the MTKView/Metal path and returns cleanly. */
int dm_run_native_preview(
    DmMetalRenderer *renderer,
    const DmSceneConfig *cfg,
    const char *project_dir,
    const char *override_image,
    int fps,
    int total_frames,
    bool initial_debug_passes,
    int test_frames
);

#endif /* DEMO_METAL_PREVIEW_H */
