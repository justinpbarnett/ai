#import <AppKit/AppKit.h>
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <MetalKit/MetalKit.h>

#include "metal_preview.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static double preview_now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static void preview_resolve_image(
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
        if (cfg->source_image[0] == '/') {
            snprintf(out_path, out_len, "%s", cfg->source_image);
        } else {
            snprintf(out_path, out_len, "%s/%s", project_dir ? project_dir : ".", cfg->source_image);
        }
        return;
    }
    snprintf(out_path, out_len, "%s/frames2d/frame_%04d.png", project_dir ? project_dir : ".", frame_idx);
}

@class PreviewController;

@interface PreviewKeyWindow : NSWindow
@property (nonatomic, weak) PreviewController *controller;
@end

@interface PreviewController : NSObject <MTKViewDelegate, NSWindowDelegate>
@property (nonatomic, assign) DmMetalRenderer *renderer;
@property (nonatomic, assign) const DmSceneConfig *cfg;
@property (nonatomic, copy) NSString *projectDir;
@property (nonatomic, copy) NSString *overrideImage;
@property (nonatomic, assign) int fps;
@property (nonatomic, assign) int totalFrames;
@property (nonatomic, assign) int currentFrame;
@property (nonatomic, assign) bool playing;
@property (nonatomic, assign) bool debugPasses;
@property (nonatomic, assign) float apertureScale;
@property (nonatomic, assign) float tiltScale;
@property (nonatomic, assign) double lastTickSec;
@property (nonatomic, assign) int testFramesRemaining;
@property (nonatomic, assign) int exitCode;

@property (nonatomic, strong) PreviewKeyWindow *window;
@property (nonatomic, strong) MTKView *mtkView;
@property (nonatomic, strong) NSButton *playBtn;
@property (nonatomic, strong) NSButton *passesBtn;
@property (nonatomic, strong) NSSlider *scrubSlider;
@property (nonatomic, strong) NSSlider *apSlider;
@property (nonatomic, strong) NSSlider *tiltSlider;
@property (nonatomic, strong) NSTextField *statusLabel;

- (BOOL)handleKeyEvent:(NSEvent *)event;
@end

@implementation PreviewKeyWindow
- (BOOL)canBecomeKeyWindow { return YES; }
- (void)keyDown:(NSEvent *)event {
    if (![self.controller handleKeyEvent:event]) {
        [super keyDown:event];
    }
}
@end

@implementation PreviewController

- (void)stopLoopWithCode:(int)code {
    self.exitCode = code;
    self.mtkView.paused = YES;
    [self.window orderOut:nil];
    [NSApp stop:nil];
    NSEvent *ev = [NSEvent otherEventWithType:NSEventTypeApplicationDefined
                                     location:NSZeroPoint
                                modifierFlags:0
                                    timestamp:0
                                 windowNumber:0
                                      context:nil
                                      subtype:0
                                        data1:0
                                        data2:0];
    [NSApp postEvent:ev atStart:YES];
}

- (void)updateHudLabel:(const DmFrameState *)st {
    if (!self.statusLabel || !st) return;
    const char *ch_tag = "";
    if (st->active_chapter >= 0 && (size_t)st->active_chapter < self.cfg->chapter_count) {
        ch_tag = self.cfg->chapters[st->active_chapter].tag[0]
            ? self.cfg->chapters[st->active_chapter].tag
            : self.cfg->chapters[st->active_chapter].text;
    }
    NSString *txt = [NSString stringWithFormat:@"%.2fs / %.2fs  |  f%04d  |  ap=%.2f  focus=%.1f  |  %s%s%s",
                     st->t,
                     self.cfg->duration,
                     self.currentFrame,
                     st->aperture,
                     st->focus_dist,
                     self.debugPasses ? "PASSES" : "FILM",
                     ch_tag[0] ? "  |  " : "",
                     ch_tag];
    self.statusLabel.stringValue = txt;
}

- (void)onPlayToggle:(id)sender {
    (void)sender;
    self.playing = !self.playing;
    self.playBtn.title = self.playing ? @"Pause" : @"Play";
    self.lastTickSec = preview_now_sec();
}

- (void)onPassesToggle:(id)sender {
    (void)sender;
    self.debugPasses = !self.debugPasses;
    self.passesBtn.title = self.debugPasses ? @"Film (P)" : @"Passes (P)";
}

- (void)onScrubChanged:(id)sender {
    (void)sender;
    self.playing = false;
    self.playBtn.title = @"Play";
    self.currentFrame = (int)llround(self.scrubSlider.doubleValue);
}

- (void)onApChanged:(id)sender {
    (void)sender;
    self.apertureScale = (float)self.apSlider.doubleValue;
}

- (void)onTiltChanged:(id)sender {
    (void)sender;
    self.tiltScale = (float)self.tiltSlider.doubleValue;
}

- (BOOL)handleKeyEvent:(NSEvent *)event {
    unsigned short kc = event.keyCode;
    bool shift = (event.modifierFlags & NSEventModifierFlagShift) != 0;
    NSString *chars = event.charactersIgnoringModifiers.lowercaseString;

    if (kc == 49) { /* Space */
        [self onPlayToggle:nil];
        return YES;
    }
    if (kc == 123) { /* Left */
        self.playing = false;
        self.playBtn.title = @"Play";
        int step = shift ? self.fps : 1;
        self.currentFrame = (self.currentFrame - step + self.totalFrames) % self.totalFrames;
        self.scrubSlider.doubleValue = self.currentFrame;
        return YES;
    }
    if (kc == 124) { /* Right */
        self.playing = false;
        self.playBtn.title = @"Play";
        int step = shift ? self.fps : 1;
        self.currentFrame = (self.currentFrame + step) % self.totalFrames;
        self.scrubSlider.doubleValue = self.currentFrame;
        return YES;
    }
    if (kc == 126) { /* Up: aperture +0.1 */
        self.apertureScale = dm_clampf(self.apertureScale + 0.1f, 0.0f, 2.5f);
        self.apSlider.doubleValue = self.apertureScale;
        return YES;
    }
    if (kc == 125) { /* Down: aperture -0.1 */
        self.apertureScale = dm_clampf(self.apertureScale - 0.1f, 0.0f, 2.5f);
        self.apSlider.doubleValue = self.apertureScale;
        return YES;
    }
    if ([chars isEqualToString:@"p"]) {
        [self onPassesToggle:nil];
        return YES;
    }
    if ([chars isEqualToString:@"["]) {
        self.tiltScale = dm_clampf(self.tiltScale - 0.05f, 0.5f, 1.6f);
        self.tiltSlider.doubleValue = self.tiltScale;
        return YES;
    }
    if ([chars isEqualToString:@"]"]) {
        self.tiltScale = dm_clampf(self.tiltScale + 0.05f, 0.5f, 1.6f);
        self.tiltSlider.doubleValue = self.tiltScale;
        return YES;
    }
    if (kc == 53 || [chars isEqualToString:@"q"]) { /* Esc or Q */
        [self stopLoopWithCode:0];
        return YES;
    }
    return NO;
}

- (void)windowWillClose:(NSNotification *)notification {
    (void)notification;
    [self stopLoopWithCode:0];
}

- (void)mtkView:(MTKView *)view drawableSizeWillChange:(CGSize)size {
    (void)view; (void)size;
}

- (void)drawInMTKView:(MTKView *)view {
    if (self.playing) {
        double now = preview_now_sec();
        double frame_dt = 1.0 / (double)(self.fps > 0 ? self.fps : 30);
        if (now - self.lastTickSec >= frame_dt) {
            self.lastTickSec = now;
            self.currentFrame = (self.currentFrame + 1) % self.totalFrames;
            self.scrubSlider.doubleValue = self.currentFrame;
        }
    }

    char img_path[DM_MAX_PATH];
    char err_buf[256] = {0};
    preview_resolve_image(
        self.projectDir ? self.projectDir.UTF8String : NULL,
        self.cfg,
        self.overrideImage ? self.overrideImage.UTF8String : NULL,
        self.currentFrame,
        img_path,
        sizeof(img_path)
    );
    (void)dm_renderer_set_screen_image(self.renderer, img_path, err_buf, sizeof(err_buf));

    float t = (float)self.currentFrame / (float)(self.fps > 0 ? self.fps : 30);
    DmFrameState st;
    dm_scene_eval_frame(self.cfg, t, self.tiltScale, self.apertureScale, &st);
    [self updateHudLabel:&st];

    id<CAMetalDrawable> drawable = view.currentDrawable;
    if (drawable && drawable.texture) {
        dm_renderer_present_frame(
            self.renderer,
            self.cfg,
            &st,
            self.debugPasses,
            (__bridge void *)drawable.texture,
            (__bridge void *)drawable,
            err_buf,
            sizeof(err_buf)
        );
    }

    if (self.testFramesRemaining > 0) {
        self.testFramesRemaining--;
        self.currentFrame = (self.currentFrame + 1) % self.totalFrames;
        if (self.testFramesRemaining == 0) {
            [self stopLoopWithCode:0];
        }
    }
}

@end

int dm_run_native_preview(
    DmMetalRenderer *renderer,
    const DmSceneConfig *cfg,
    const char *project_dir,
    const char *override_image,
    int fps,
    int total_frames,
    bool initial_debug_passes,
    int test_frames
) {
    @autoreleasepool {
        if (!renderer || !cfg) return 1;
        id<MTLDevice> device = (__bridge id<MTLDevice>)dm_renderer_mtl_device(renderer);
        if (!device) return 1;

        NSApplication *app = [NSApplication sharedApplication];
        bool headless_test = (test_frames > 0);
        [app setActivationPolicy:(headless_test ? NSApplicationActivationPolicyProhibited
                                                : NSApplicationActivationPolicyRegular)];

        CGFloat win_w = 1280.0;
        CGFloat hud_h = 54.0;
        CGFloat canvas_h = 720.0;
        CGFloat win_h = canvas_h + hud_h;
        NSRect win_rect = headless_test
            ? NSMakeRect(-20000, -20000, win_w, win_h)
            : NSMakeRect(120, 120, win_w, win_h);

        NSWindowStyleMask mask = headless_test
            ? NSWindowStyleMaskBorderless
            : (NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable);

        PreviewKeyWindow *window = [[PreviewKeyWindow alloc] initWithContentRect:win_rect
                                                                       styleMask:mask
                                                                         backing:NSBackingStoreBuffered
                                                                           defer:NO];
        window.title = @"Demo Video — Native Metal Studio (Space: Play | Left/Right: Step | P: Passes | Q: Quit)";
        window.backgroundColor = [NSColor colorWithSRGBRed:0.06 green:0.08 blue:0.12 alpha:1.0];
        window.releasedWhenClosed = NO;

        PreviewController *ctrl = [[PreviewController alloc] init];
        ctrl.renderer = renderer;
        ctrl.cfg = cfg;
        ctrl.projectDir = project_dir ? [NSString stringWithUTF8String:project_dir] : nil;
        ctrl.overrideImage = override_image ? [NSString stringWithUTF8String:override_image] : nil;
        ctrl.fps = fps > 0 ? fps : 30;
        ctrl.totalFrames = total_frames > 0 ? total_frames : 1;
        ctrl.currentFrame = 0;
        ctrl.playing = false;
        ctrl.debugPasses = initial_debug_passes;
        ctrl.apertureScale = 1.0f;
        ctrl.tiltScale = 1.0f;
        ctrl.lastTickSec = preview_now_sec();
        ctrl.testFramesRemaining = test_frames;
        ctrl.exitCode = 0;
        ctrl.window = window;
        window.controller = ctrl;
        window.delegate = ctrl;

        NSView *root = window.contentView;
        root.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;

        MTKView *mtk = [[MTKView alloc] initWithFrame:NSMakeRect(0, hud_h, win_w, canvas_h) device:device];
        mtk.colorPixelFormat = MTLPixelFormatRGBA8Unorm;
        mtk.framebufferOnly = NO;
        mtk.preferredFramesPerSecond = 60;
        mtk.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
        mtk.delegate = ctrl;
        ctrl.mtkView = mtk;
        [root addSubview:mtk];

        /* Native bottom scrubber HUD */
        NSView *hud = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, win_w, hud_h)];
        hud.autoresizingMask = NSViewWidthSizable | NSViewMaxYMargin;
        [root addSubview:hud];

        NSButton *playBtn = [[NSButton alloc] initWithFrame:NSMakeRect(12, 13, 66, 28)];
        playBtn.bezelStyle = NSBezelStyleRounded;
        playBtn.title = @"Play";
        playBtn.target = ctrl;
        playBtn.action = @selector(onPlayToggle:);
        ctrl.playBtn = playBtn;
        [hud addSubview:playBtn];

        NSButton *passesBtn = [[NSButton alloc] initWithFrame:NSMakeRect(84, 13, 86, 28)];
        passesBtn.bezelStyle = NSBezelStyleRounded;
        passesBtn.title = initial_debug_passes ? @"Film (P)" : @"Passes (P)";
        passesBtn.target = ctrl;
        passesBtn.action = @selector(onPassesToggle:);
        ctrl.passesBtn = passesBtn;
        [hud addSubview:passesBtn];

        NSSlider *scrub = [[NSSlider alloc] initWithFrame:NSMakeRect(180, 17, 460, 20)];
        scrub.minValue = 0;
        scrub.maxValue = (double)(ctrl.totalFrames > 1 ? ctrl.totalFrames - 1 : 1);
        scrub.doubleValue = 0;
        scrub.continuous = YES;
        scrub.target = ctrl;
        scrub.action = @selector(onScrubChanged:);
        scrub.autoresizingMask = NSViewWidthSizable;
        ctrl.scrubSlider = scrub;
        [hud addSubview:scrub];

        NSSlider *apSlider = [[NSSlider alloc] initWithFrame:NSMakeRect(652, 17, 90, 20)];
        apSlider.minValue = 0.0;
        apSlider.maxValue = 2.2;
        apSlider.doubleValue = 1.0;
        apSlider.continuous = YES;
        apSlider.target = ctrl;
        apSlider.action = @selector(onApChanged:);
        apSlider.autoresizingMask = NSViewMinXMargin;
        ctrl.apSlider = apSlider;
        [hud addSubview:apSlider];

        NSSlider *tiltSlider = [[NSSlider alloc] initWithFrame:NSMakeRect(752, 17, 90, 20)];
        tiltSlider.minValue = 0.5;
        tiltSlider.maxValue = 1.6;
        tiltSlider.doubleValue = 1.0;
        tiltSlider.continuous = YES;
        tiltSlider.target = ctrl;
        tiltSlider.action = @selector(onTiltChanged:);
        tiltSlider.autoresizingMask = NSViewMinXMargin;
        ctrl.tiltSlider = tiltSlider;
        [hud addSubview:tiltSlider];

        NSTextField *label = [NSTextField labelWithString:@"0.00s"];
        label.frame = NSMakeRect(854, 17, 414, 20);
        label.textColor = [NSColor colorWithSRGBRed:0.88 green:0.91 blue:0.96 alpha:1.0];
        label.font = [NSFont monospacedSystemFontOfSize:11.5 weight:NSFontWeightMedium];
        label.alignment = NSTextAlignmentRight;
        label.autoresizingMask = NSViewMinXMargin;
        ctrl.statusLabel = label;
        [hud addSubview:label];

        if (headless_test) {
            /* Headless smoke mode: drive N exact draws cleanly without blocking on DisplayLink */
            mtk.paused = YES;
            mtk.enableSetNeedsDisplay = NO;
            [window orderBack:nil];
            char err_buf[256] = {0};
            for (int i = 0; i < test_frames; i++) {
                char img_path[DM_MAX_PATH];
                int fidx = i % ctrl.totalFrames;
                preview_resolve_image(project_dir, cfg, override_image, fidx, img_path, sizeof(img_path));
                if (!dm_renderer_set_screen_image(renderer, img_path, err_buf, sizeof(err_buf))) {
                    fprintf(stderr, "Preview headless smoke image error: %s\n", err_buf);
                    return 1;
                }
                DmFrameState st;
                dm_scene_eval_frame(cfg, (float)fidx / (float)ctrl.fps, 1.0f, 1.0f, &st);
                [ctrl updateHudLabel:&st];
                if (!dm_renderer_submit_frame(renderer, cfg, &st, initial_debug_passes, 0, err_buf, sizeof(err_buf))) {
                    fprintf(stderr, "Preview headless smoke render error: %s\n", err_buf);
                    return 1;
                }
                (void)dm_renderer_wait_slot(renderer, 0, NULL);
            }
            printf("Native Metal preview smoke OK (%d frames, MTKView + NSWindow initialized)\n", test_frames);
            fflush(stdout);
            [window orderOut:nil];
            return 0;
        }

        [window makeKeyAndOrderFront:nil];
        [app activateIgnoringOtherApps:YES];
        printf("Native Metal Studio open (Space: Play/Pause, Left/Right: Step, P: Passes, Q/Esc: Quit)\n");
        fflush(stdout);
        [app run];
        return ctrl.exitCode;
    }
}
