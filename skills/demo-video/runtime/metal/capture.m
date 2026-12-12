#import <AppKit/AppKit.h>
#import <CoreGraphics/CoreGraphics.h>
#import <Foundation/Foundation.h>
#import <ImageIO/ImageIO.h>
#import <WebKit/WebKit.h>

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
    char tmp[1024];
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

static bool write_nsimage_png_exact(NSImage *image, int out_w, int out_h, NSString *outPath, NSError **outErr) {
    if (!image || out_w <= 0 || out_h <= 0) return false;

    size_t bpr = (size_t)out_w * 4;
    uint8_t *rgba = (uint8_t *)calloc((size_t)out_h, bpr);
    if (!rgba) return false;

    CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    CGContextRef ctx = CGBitmapContextCreate(
        rgba,
        (size_t)out_w,
        (size_t)out_h,
        8,
        bpr,
        cs,
        kCGImageAlphaNoneSkipLast | kCGBitmapByteOrder32Big
    );
    if (!ctx) {
        CGColorSpaceRelease(cs);
        free(rgba);
        return false;
    }

    /* Render NSImage cleanly into exact pixel dimensions (independent of monitor DPI) */
    NSGraphicsContext *ngc = [NSGraphicsContext graphicsContextWithCGContext:ctx flipped:NO];
    [NSGraphicsContext saveGraphicsState];
    [NSGraphicsContext setCurrentContext:ngc];
    [image drawInRect:NSMakeRect(0, 0, out_w, out_h)
             fromRect:NSZeroRect
            operation:NSCompositingOperationCopy
             fraction:1.0];
    [NSGraphicsContext restoreGraphicsState];

    CGImageRef cgImg = CGBitmapContextCreateImage(ctx);
    CGContextRelease(ctx);
    CGColorSpaceRelease(cs);
    free(rgba);

    if (!cgImg) return false;

    NSURL *url = [NSURL fileURLWithPath:outPath];
    CGImageDestinationRef dst = CGImageDestinationCreateWithURL((__bridge CFURLRef)url, CFSTR("public.png"), 1, NULL);
    if (!dst) {
        CGImageRelease(cgImg);
        if (outErr) {
            *outErr = [NSError errorWithDomain:@"DemoCapture"
                                          code:2
                                      userInfo:@{NSLocalizedDescriptionKey: @"CGImageDestinationCreateWithURL failed"}];
        }
        return false;
    }
    CGImageDestinationAddImage(dst, cgImg, NULL);
    bool ok = CGImageDestinationFinalize(dst);
    CFRelease(dst);
    CGImageRelease(cgImg);
    if (!ok && outErr) {
        *outErr = [NSError errorWithDomain:@"DemoCapture"
                                      code:3
                                  userInfo:@{NSLocalizedDescriptionKey: @"CGImageDestinationFinalize failed"}];
    }
    return ok;
}

@interface CaptureController : NSObject <WKNavigationDelegate>
@property (nonatomic, strong) NSWindow *window;
@property (nonatomic, strong) WKWebView *webView;
@property (nonatomic, strong) NSTimer *timeoutTimer;

@property (nonatomic, copy) NSString *urlString;
@property (nonatomic, copy) NSString *singleOutPath;
@property (nonatomic, copy) NSString *framesDir;
@property (nonatomic, strong) NSArray<NSNumber *> *frameIndices;
@property (nonatomic, assign) int width;
@property (nonatomic, assign) int height;
@property (nonatomic, assign) int scale;
@property (nonatomic, assign) int fps;
@property (nonatomic, assign) double timeoutSec;
@property (nonatomic, assign) bool isDark;
@property (nonatomic, assign) double startSec;

@property (nonatomic, assign) NSUInteger cursor;
@property (nonatomic, assign) int exitCode;
@property (nonatomic, assign) bool finished;
@property (nonatomic, copy) NSString *stage;
@end

@implementation CaptureController

- (void)finishWithCode:(int)code message:(NSString *)msg {
    if (self.finished) return;
    self.finished = true;
    self.exitCode = code;
    if (self.timeoutTimer) {
        [self.timeoutTimer invalidate];
        self.timeoutTimer = nil;
    }
    if (msg && code != 0) {
        fprintf(stderr, "demo-capture error (stage=%s): %s\n",
                self.stage ? self.stage.UTF8String : "init", msg.UTF8String);
    }
    self.webView.navigationDelegate = nil;
    [self.window orderOut:nil];
    [NSApp stop:nil];
    /* Post a benign event so [NSApp run] wakes up immediately */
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

- (void)start {
    self.startSec = now_sec();
    self.exitCode = 1;
    self.cursor = 0;
    self.stage = @"navigating";

    /* Offscreen window keeps WebKit layout/paint pipeline active without appearing on screen */
    NSRect rect = NSMakeRect(-20000, -20000, self.width, self.height);
    self.window = [[NSWindow alloc] initWithContentRect:rect
                                              styleMask:NSWindowStyleMaskBorderless
                                                backing:NSBackingStoreBuffered
                                                  defer:NO];
    self.window.backgroundColor = self.isDark
        ? [NSColor colorWithSRGBRed:4.0/255.0 green:6.0/255.0 blue:8.0/255.0 alpha:1.0]
        : [NSColor whiteColor];
    self.window.opaque = YES;
    self.window.hasShadow = NO;
    self.window.releasedWhenClosed = NO;

    WKWebViewConfiguration *cfg = [[WKWebViewConfiguration alloc] init];
    cfg.suppressesIncrementalRendering = NO;
    cfg.websiteDataStore = [WKWebsiteDataStore nonPersistentDataStore];

    self.webView = [[WKWebView alloc] initWithFrame:NSMakeRect(0, 0, self.width, self.height) configuration:cfg];
    self.webView.navigationDelegate = self;
    if (@available(macOS 12.0, *)) {
        self.webView.underPageBackgroundColor = self.window.backgroundColor;
    }
    self.window.contentView = self.webView;
    [self.window orderBack:nil];

    __weak typeof(self) weakSelf = self;
    self.timeoutTimer = [NSTimer scheduledTimerWithTimeInterval:self.timeoutSec
                                                        repeats:NO
                                                          block:^(NSTimer * _Nonnull t) {
        (void)t;
        [weakSelf finishWithCode:1 message:[NSString stringWithFormat:@"capture timed out after %.1fs", weakSelf.timeoutSec]];
    }];

    NSURL *url = [NSURL URLWithString:self.urlString];
    if (!url || !url.scheme) {
        url = [NSURL fileURLWithPath:self.urlString];
    }
    if (!url) {
        [self finishWithCode:1 message:@"invalid --url"];
        return;
    }

    if (url.isFileURL) {
        NSURL *dir = [url URLByDeletingLastPathComponent];
        [self.webView loadFileURL:url allowingReadAccessToURL:dir];
    } else {
        NSURLRequest *req = [NSURLRequest requestWithURL:url
                                             cachePolicy:NSURLRequestReloadIgnoringLocalCacheData
                                         timeoutInterval:self.timeoutSec];
        [self.webView loadRequest:req];
    }
}

- (void)webView:(WKWebView *)webView didFailNavigation:(WKNavigation *)navigation withError:(NSError *)error {
    (void)webView; (void)navigation;
    [self finishWithCode:1 message:[NSString stringWithFormat:@"navigation failed: %@", error.localizedDescription]];
}

- (void)webView:(WKWebView *)webView didFailProvisionalNavigation:(WKNavigation *)navigation withError:(NSError *)error {
    (void)webView; (void)navigation;
    [self finishWithCode:1 message:[NSString stringWithFormat:@"provisional navigation failed: %@", error.localizedDescription]];
}

- (void)webView:(WKWebView *)webView didFinishNavigation:(WKNavigation *)navigation {
    (void)webView; (void)navigation;
    self.stage = @"fonts_ready";
    /* Wait for webfonts + layout flush (avoid requestAnimationFrame which pauses on offscreen windows) */
    NSString *js =
        @"if (document.fonts && document.fonts.ready) { await document.fonts.ready; }\n"
        @"void document.body.offsetHeight;\n"
        @"await new Promise(r => setTimeout(r, 32));\n"
        @"return true;";

    __weak typeof(self) weakSelf = self;
    [self.webView callAsyncJavaScript:js
                            arguments:@{}
                              inFrame:nil
                       inContentWorld:WKContentWorld.pageWorld
                    completionHandler:^(id result, NSError *error) {
        (void)result;
        CaptureController *strongSelf = weakSelf;
        if (!strongSelf || strongSelf.finished) return;
        if (error) {
            [strongSelf finishWithCode:1 message:[NSString stringWithFormat:@"fonts/layout wait failed: %@", error.localizedDescription]];
            return;
        }
        if (strongSelf.singleOutPath) {
            strongSelf.stage = @"snapshot_single";
            [strongSelf captureToPath:strongSelf.singleOutPath completion:^(bool ok, NSError *err) {
                if (!ok) {
                    [strongSelf finishWithCode:1 message:err ? err.localizedDescription : @"snapshot failed"];
                } else {
                    double dt = now_sec() - strongSelf.startSec;
                    printf("WKWebView captured %dx%d -> %s (%.2fs)\n",
                           strongSelf.width * strongSelf.scale,
                           strongSelf.height * strongSelf.scale,
                           strongSelf.singleOutPath.UTF8String,
                           dt);
                    fflush(stdout);
                    [strongSelf finishWithCode:0 message:nil];
                }
            }];
        } else {
            [strongSelf captureNextFrame];
        }
    }];
}

- (void)captureToPath:(NSString *)outPath completion:(void (^)(bool ok, NSError *err))done {
    WKSnapshotConfiguration *snap = [[WKSnapshotConfiguration alloc] init];
    snap.rect = CGRectMake(0, 0, self.width, self.height);
    snap.snapshotWidth = @(self.width * self.scale);
    snap.afterScreenUpdates = YES;

    __weak typeof(self) weakSelf = self;
    [self.webView takeSnapshotWithConfiguration:snap completionHandler:^(NSImage *img, NSError *err) {
        CaptureController *strongSelf = weakSelf;
        if (!strongSelf || strongSelf.finished) return;
        if (err || !img) {
            done(false, err);
            return;
        }
        NSError *writeErr = nil;
        bool ok = write_nsimage_png_exact(
            img,
            strongSelf.width * strongSelf.scale,
            strongSelf.height * strongSelf.scale,
            outPath,
            &writeErr
        );
        done(ok, writeErr);
    }];
}

- (void)captureNextFrame {
    if (self.finished) return;
    if (self.cursor >= self.frameIndices.count) {
        double dt = now_sec() - self.startSec;
        printf("WKWebView captured %lu frames -> %s (%.2fs, %.1f fps)\n",
               (unsigned long)self.frameIndices.count,
               self.framesDir.UTF8String,
               dt,
               (double)self.frameIndices.count / (dt > 1e-6 ? dt : 1e-6));
        fflush(stdout);
        [self finishWithCode:0 message:nil];
        return;
    }

    int idx = self.frameIndices[self.cursor].intValue;
    double t = (double)idx / (double)self.fps;
    self.stage = [NSString stringWithFormat:@"frame_%04d", idx];
    NSString *js =
        @"if (typeof window.setTime === 'function') { await window.setTime(t); }\n"
        @"void document.body.offsetHeight;\n"
        @"await new Promise(r => setTimeout(r, 16));\n"
        @"return true;";

    __weak typeof(self) weakSelf = self;
    [self.webView callAsyncJavaScript:js
                            arguments:@{@"t": @(t)}
                              inFrame:nil
                       inContentWorld:WKContentWorld.pageWorld
                    completionHandler:^(id result, NSError *error) {
        (void)result;
        CaptureController *strongSelf = weakSelf;
        if (!strongSelf || strongSelf.finished) return;
        if (error) {
            [strongSelf finishWithCode:1 message:[NSString stringWithFormat:@"window.setTime(%.3f) failed: %@", t, error.localizedDescription]];
            return;
        }
        NSString *outPath = [NSString stringWithFormat:@"%@/frame_%04d.png", strongSelf.framesDir, idx];
        [strongSelf captureToPath:outPath completion:^(bool ok, NSError *err) {
            if (!ok) {
                [strongSelf finishWithCode:1 message:err ? err.localizedDescription : @"frame snapshot failed"];
                return;
            }
            strongSelf.cursor++;
            if (strongSelf.cursor % 60 == 0 || strongSelf.cursor == strongSelf.frameIndices.count) {
                printf("  2D (WKWebView): %lu/%lu (%.1fs)\n",
                       (unsigned long)strongSelf.cursor,
                       (unsigned long)strongSelf.frameIndices.count,
                       now_sec() - strongSelf.startSec);
                fflush(stdout);
            }
            [strongSelf captureNextFrame];
        }];
    }];
}

@end

static void print_usage(const char *prog) {
    fprintf(stderr,
        "Usage:\n"
        "  %s --url <url> --out <out.png> [--width 1920] [--height 1080] [--scale 1] [--timeout 30] [--theme dark|light]\n"
        "  %s --url <url> --frames-dir <dir> --fps <n> (--indices <i0,i1,...> | --total-frames <n>) [options]\n",
        prog, prog
    );
}

static NSArray<NSNumber *> *parse_indices_csv(const char *csv) {
    NSMutableArray<NSNumber *> *arr = [NSMutableArray array];
    const char *p = csv;
    while (*p) {
        while (*p == ' ' || *p == ',') p++;
        if (!*p) break;
        char *end = NULL;
        long val = strtol(p, &end, 10);
        if (end == p) break;
        [arr addObject:@((int)val)];
        p = end;
    }
    return arr;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        const char *url_arg = NULL;
        const char *out_arg = NULL;
        const char *frames_dir_arg = NULL;
        const char *indices_arg = NULL;
        int width = 1920;
        int height = 1080;
        int scale = 1;
        int fps = 30;
        int total_frames = 0;
        double timeout_sec = 120.0;
        bool is_dark = true;

        for (int i = 1; i < argc; i++) {
            const char *a = argv[i];
            if (strcmp(a, "--url") == 0 && i + 1 < argc) {
                url_arg = argv[++i];
            } else if (strcmp(a, "--out") == 0 && i + 1 < argc) {
                out_arg = argv[++i];
            } else if (strcmp(a, "--frames-dir") == 0 && i + 1 < argc) {
                frames_dir_arg = argv[++i];
            } else if (strcmp(a, "--indices") == 0 && i + 1 < argc) {
                indices_arg = argv[++i];
            } else if (strcmp(a, "--total-frames") == 0 && i + 1 < argc) {
                total_frames = atoi(argv[++i]);
            } else if (strcmp(a, "--width") == 0 && i + 1 < argc) {
                width = atoi(argv[++i]);
            } else if (strcmp(a, "--height") == 0 && i + 1 < argc) {
                height = atoi(argv[++i]);
            } else if (strcmp(a, "--scale") == 0 && i + 1 < argc) {
                scale = atoi(argv[++i]);
            } else if (strcmp(a, "--fps") == 0 && i + 1 < argc) {
                fps = atoi(argv[++i]);
            } else if (strcmp(a, "--timeout") == 0 && i + 1 < argc) {
                timeout_sec = atof(argv[++i]);
            } else if (strcmp(a, "--theme") == 0 && i + 1 < argc) {
                const char *th = argv[++i];
                is_dark = (strcmp(th, "light") != 0);
            } else if (strcmp(a, "-h") == 0 || strcmp(a, "--help") == 0) {
                print_usage(argv[0]);
                return 0;
            } else {
                fprintf(stderr, "Unknown argument: %s\n", a);
                print_usage(argv[0]);
                return 2;
            }
        }

        if (!url_arg || (!out_arg && !frames_dir_arg)) {
            print_usage(argv[0]);
            return 2;
        }
        if (width < 16 || height < 16 || scale < 1 || scale > 4 || fps < 1) {
            fprintf(stderr, "Invalid capture geometry/fps\n");
            return 2;
        }

        NSArray<NSNumber *> *indices = nil;
        if (frames_dir_arg) {
            if (!mkdir_p(frames_dir_arg)) {
                fprintf(stderr, "Failed to create frames directory: %s\n", frames_dir_arg);
                return 1;
            }
            if (indices_arg) {
                indices = parse_indices_csv(indices_arg);
            } else if (total_frames > 0) {
                NSMutableArray<NSNumber *> *arr = [NSMutableArray arrayWithCapacity:(NSUInteger)total_frames];
                for (int k = 0; k < total_frames; k++) {
                    [arr addObject:@(k)];
                }
                indices = arr;
            } else {
                fprintf(stderr, "--frames-dir requires --indices or --total-frames\n");
                return 2;
            }
        }

        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyProhibited];

        CaptureController *ctrl = [[CaptureController alloc] init];
        ctrl.urlString = [NSString stringWithUTF8String:url_arg];
        ctrl.singleOutPath = out_arg ? [NSString stringWithUTF8String:out_arg] : nil;
        ctrl.framesDir = frames_dir_arg ? [NSString stringWithUTF8String:frames_dir_arg] : nil;
        ctrl.frameIndices = indices;
        ctrl.width = width;
        ctrl.height = height;
        ctrl.scale = scale;
        ctrl.fps = fps;
        ctrl.timeoutSec = timeout_sec > 1.0 ? timeout_sec : 30.0;
        ctrl.isDark = is_dark;

        dispatch_async(dispatch_get_main_queue(), ^{
            [ctrl start];
        });

        [app run];
        return ctrl.exitCode;
    }
}
