#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <CoreGraphics/CoreGraphics.h>
#import <CoreText/CoreText.h>
#import <ImageIO/ImageIO.h>
#import <simd/simd.h>

#include "metal_renderer.h"
#include "shaders.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Must match MSL structs in shaders.h */
typedef struct {
    simd_float3 position;
    simd_float3 normal;
    simd_float2 uv;
} MetalSceneVertex;

typedef struct {
    simd_float4x4 mvp;
    simd_float4x4 model;
    simd_float4 camPos;
    simd_float4 tint;
    simd_float4 borderGlow;
    simd_float4 keyLightDir;
    simd_float4 keyLightColor;
    simd_float4 rimLightDir;
    simd_float4 rimLightColor;
    simd_float4 ambientColor;
    simd_float4 materialColor;
    simd_float4 params0;
    simd_float4 params1;
    simd_float4 cursorInfo;
    simd_float4 clicksPos[8];
    simd_float4 clicksColor[8];
} MetalDrawUniforms;

typedef struct {
    simd_float2 resolution;
    float cameraNear;
    float cameraFar;
    float focusDist;
    float aperture;
    float time;
    float vigAmt;
    float grainAmt;
    float passesView;
    float bloomAmt;
    float hdrMode;
} MetalPostUniforms;

typedef struct {
    simd_float2 texelDir;
    float threshold;
    float pad;
} MetalBloomUniforms;

typedef struct {
    simd_float4 rect;
} MetalOverlayUniforms;

typedef struct {
    id<MTLTexture> tex;
    int px_w;
    int px_h;
} ChapterOverlay;

typedef struct {
    uint32_t width;
    uint32_t height;
} MetalNv12Params;

struct DmMetalRenderer {
    int width;
    int height;
    DmReadbackFormat readback_fmt;
    size_t frame_bytes;
    size_t bytes_per_row;

    id<MTLDevice> device;
    id<MTLCommandQueue> queue;

    /* Pipelines */
    id<MTLRenderPipelineState> pipe_bg_dark;
    id<MTLRenderPipelineState> pipe_bg_light;
    id<MTLRenderPipelineState> pipe_shadow;
    id<MTLRenderPipelineState> pipe_bezel;
    id<MTLRenderPipelineState> pipe_screen;
    id<MTLRenderPipelineState> pipe_post;
    id<MTLRenderPipelineState> pipe_overlay;
    id<MTLRenderPipelineState> pipe_bloom_extract;
    id<MTLRenderPipelineState> pipe_bloom_blur;
    id<MTLComputePipelineState> pipe_nv12;

    id<MTLDepthStencilState> ds_write;
    id<MTLDepthStencilState> ds_nowrite;
    id<MTLDepthStencilState> ds_none;

    id<MTLSamplerState> samp_screen;
    id<MTLSamplerState> samp_linear;
    id<MTLSamplerState> samp_point;

    /* Geometry buffers */
    id<MTLBuffer> vb_bg;
    id<MTLBuffer> vb_shadow;
    id<MTLBuffer> vb_bezel;
    id<MTLBuffer> vb_screen;

    /* Render targets */
    id<MTLTexture> msaa_color;
    id<MTLTexture> msaa_depth;
    id<MTLTexture> resolve_color;
    id<MTLTexture> resolve_depth;
    id<MTLTexture> bloom_a;
    id<MTLTexture> bloom_b;
    int bloom_w;
    int bloom_h;
    id<MTLTexture> final_tex[2];
    id<MTLBuffer> readback_buf[2];
    id<MTLCommandBuffer> pending_cb[2];

    /* Cached screen image */
    char cached_img_path[DM_MAX_PATH];
    id<MTLTexture> screen_tex;

    /* Cached lower-third chapter overlays */
    ChapterOverlay *chapter_overlays;
    size_t chapter_overlay_count;
};

static void set_err(char *buf, size_t len, const char *fmt, ...) {
    if (!buf || len == 0) return;
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, len, fmt, ap);
    va_end(ap);
}

static simd_float4x4 mat4_from_floats(const float m[16]) {
    simd_float4x4 out;
    out.columns[0] = simd_make_float4(m[0],  m[1],  m[2],  m[3]);
    out.columns[1] = simd_make_float4(m[4],  m[5],  m[6],  m[7]);
    out.columns[2] = simd_make_float4(m[8],  m[9],  m[10], m[11]);
    out.columns[3] = simd_make_float4(m[12], m[13], m[14], m[15]);
    return out;
}

static id<MTLBuffer> make_plane_vb(id<MTLDevice> dev, float w, float h) {
    float hw = w * 0.5f;
    float hh = h * 0.5f;
    simd_float3 n = simd_make_float3(0.0f, 0.0f, 1.0f);
    MetalSceneVertex verts[6] = {
        { simd_make_float3(-hw, -hh, 0.0f), n, simd_make_float2(0.0f, 0.0f) },
        { simd_make_float3( hw, -hh, 0.0f), n, simd_make_float2(1.0f, 0.0f) },
        { simd_make_float3(-hw,  hh, 0.0f), n, simd_make_float2(0.0f, 1.0f) },
        { simd_make_float3( hw, -hh, 0.0f), n, simd_make_float2(1.0f, 0.0f) },
        { simd_make_float3( hw,  hh, 0.0f), n, simd_make_float2(1.0f, 1.0f) },
        { simd_make_float3(-hw,  hh, 0.0f), n, simd_make_float2(0.0f, 1.0f) },
    };
    return [dev newBufferWithBytes:verts length:sizeof(verts) options:MTLResourceStorageModeShared];
}

static void add_quad(
    MetalSceneVertex *out,
    int *idx,
    simd_float3 p0, simd_float3 p1, simd_float3 p2, simd_float3 p3,
    simd_float3 n
) {
    out[(*idx)++] = (MetalSceneVertex){ p0, n, simd_make_float2(0.0f, 0.0f) };
    out[(*idx)++] = (MetalSceneVertex){ p1, n, simd_make_float2(1.0f, 0.0f) };
    out[(*idx)++] = (MetalSceneVertex){ p2, n, simd_make_float2(1.0f, 1.0f) };
    out[(*idx)++] = (MetalSceneVertex){ p0, n, simd_make_float2(0.0f, 0.0f) };
    out[(*idx)++] = (MetalSceneVertex){ p2, n, simd_make_float2(1.0f, 1.0f) };
    out[(*idx)++] = (MetalSceneVertex){ p3, n, simd_make_float2(0.0f, 1.0f) };
}

static id<MTLBuffer> make_box_vb(id<MTLDevice> dev, float w, float h, float d) {
    float hx = w * 0.5f, hy = h * 0.5f, hz = d * 0.5f;
    MetalSceneVertex verts[36];
    int idx = 0;
    /* +Z front */
    add_quad(verts, &idx,
        simd_make_float3(-hx, -hy,  hz), simd_make_float3( hx, -hy,  hz),
        simd_make_float3( hx,  hy,  hz), simd_make_float3(-hx,  hy,  hz),
        simd_make_float3(0, 0, 1));
    /* -Z back */
    add_quad(verts, &idx,
        simd_make_float3( hx, -hy, -hz), simd_make_float3(-hx, -hy, -hz),
        simd_make_float3(-hx,  hy, -hz), simd_make_float3( hx,  hy, -hz),
        simd_make_float3(0, 0, -1));
    /* +X right */
    add_quad(verts, &idx,
        simd_make_float3( hx, -hy,  hz), simd_make_float3( hx, -hy, -hz),
        simd_make_float3( hx,  hy, -hz), simd_make_float3( hx,  hy,  hz),
        simd_make_float3(1, 0, 0));
    /* -X left */
    add_quad(verts, &idx,
        simd_make_float3(-hx, -hy, -hz), simd_make_float3(-hx, -hy,  hz),
        simd_make_float3(-hx,  hy,  hz), simd_make_float3(-hx,  hy, -hz),
        simd_make_float3(-1, 0, 0));
    /* +Y top */
    add_quad(verts, &idx,
        simd_make_float3(-hx,  hy,  hz), simd_make_float3( hx,  hy,  hz),
        simd_make_float3( hx,  hy, -hz), simd_make_float3(-hx,  hy, -hz),
        simd_make_float3(0, 1, 0));
    /* -Y bottom */
    add_quad(verts, &idx,
        simd_make_float3(-hx, -hy, -hz), simd_make_float3( hx, -hy, -hz),
        simd_make_float3( hx, -hy,  hz), simd_make_float3(-hx, -hy,  hz),
        simd_make_float3(0, -1, 0));
    return [dev newBufferWithBytes:verts length:sizeof(verts) options:MTLResourceStorageModeShared];
}

/* -------------------------------------------------------------------------- */
/* CoreGraphics + CoreText Lower-Third Chapter Pill Rasterizer                */
/* -------------------------------------------------------------------------- */

static void add_rounded_rect(CGContextRef ctx, CGRect rect, CGFloat radius) {
    CGPathRef path = CGPathCreateWithRoundedRect(rect, radius, radius, NULL);
    CGContextAddPath(ctx, path);
    CGPathRelease(path);
}

static ChapterOverlay build_chapter_overlay(
    id<MTLDevice> device,
    const DmSceneConfig *cfg,
    size_t active_idx,
    int out_height
) {
    ChapterOverlay res;
    res.tex = nil;
    res.px_w = 0;
    res.px_h = 0;
    if (!cfg || active_idx >= cfg->chapter_count) return res;

    CGFloat scale = (CGFloat)out_height / 1080.0;
    const DmChapter *ch = &cfg->chapters[active_idx];
    if (ch->text[0] == '\0' && ch->tag[0] == '\0') {
        return res;
    }
    bool show_dots = cfg->chapter_count > 1;
    bool show_tag  = ch->tag[0] != '\0';

    /* Fonts matching studio.html CSS: 16px SemiBold system UI, 13px Menlo */
    CTFontRef font_text = CTFontCreateUIFontForLanguage(kCTFontUIFontSystem, 16.0 * scale, NULL);
    CTFontDescriptorRef base_desc = CTFontCopyFontDescriptor(font_text);
    NSDictionary *traits = @{ (id)kCTFontWeightTrait: @(0.30) }; /* SemiBold */
    NSDictionary *attrs_desc = @{ (id)kCTFontTraitsAttribute: traits };
    CTFontDescriptorRef semi_desc = CTFontDescriptorCreateCopyWithAttributes(base_desc, (__bridge CFDictionaryRef)attrs_desc);
    CTFontRef font_semi = CTFontCreateWithFontDescriptor(semi_desc, 16.0 * scale, NULL);
    CFRelease(semi_desc);
    CFRelease(base_desc);
    CFRelease(font_text);

    CTFontRef font_tag = CTFontCreateWithName(CFSTR("Menlo-Regular"), 13.0 * scale, NULL);
    if (!font_tag) {
        font_tag = CTFontCreateUIFontForLanguage(kCTFontUIFontUserFixedPitch, 13.0 * scale, NULL);
    }

    CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    CGFloat white_c[4] = {1.0, 1.0, 1.0, 1.0};
    CGFloat tag_c[4]   = {148.0 / 255.0, 163.0 / 255.0, 184.0 / 255.0, 1.0};
    CGColorRef cg_white = CGColorCreate(cs, white_c);
    CGColorRef cg_tag   = CGColorCreate(cs, tag_c);

    NSString *ns_text = [NSString stringWithUTF8String:ch->text];
    if (!ns_text) ns_text = @"";
    NSDictionary *text_attr = @{
        (id)kCTFontAttributeName: (__bridge id)font_semi,
        (id)kCTForegroundColorAttributeName: (__bridge id)cg_white,
    };
    NSAttributedString *as_text = [[NSAttributedString alloc] initWithString:ns_text attributes:text_attr];
    CTLineRef line_text = CTLineCreateWithAttributedString((__bridge CFAttributedStringRef)as_text);
    CGFloat text_asc = 0, text_desc = 0, text_lead = 0;
    double text_w = CTLineGetTypographicBounds(line_text, &text_asc, &text_desc, &text_lead);

    CTLineRef line_tag = NULL;
    CGFloat tag_asc = 0, tag_desc = 0, tag_lead = 0;
    double tag_w = 0.0;
    if (show_tag) {
        NSString *ns_tag = [NSString stringWithUTF8String:ch->tag];
        if (!ns_tag) ns_tag = @"";
        NSDictionary *tag_attr = @{
            (id)kCTFontAttributeName: (__bridge id)font_tag,
            (id)kCTForegroundColorAttributeName: (__bridge id)cg_tag,
        };
        NSAttributedString *as_tag = [[NSAttributedString alloc] initWithString:ns_tag attributes:tag_attr];
        line_tag = CTLineCreateWithAttributedString((__bridge CFAttributedStringRef)as_tag);
        tag_w = CTLineGetTypographicBounds(line_tag, &tag_asc, &tag_desc, &tag_lead);
    }

    /* Layout geometry matching studio.html CSS */
    CGFloat pad_x = 22.0 * scale;
    CGFloat pad_y = 12.0 * scale;
    CGFloat gap   = 14.0 * scale;
    CGFloat dot_sz = 7.0 * scale;
    CGFloat dot_active_w = 22.0 * scale;
    CGFloat dot_gap = 5.0 * scale;
    CGFloat dots_pad_r = 12.0 * scale;
    CGFloat accent_sz = 9.0 * scale;
    CGFloat tag_pad_l = 12.0 * scale;

    CGFloat dots_w = 0.0;
    if (show_dots) {
        for (size_t i = 0; i < cfg->chapter_count; i++) {
            dots_w += (i == active_idx) ? dot_active_w : dot_sz;
            if (i + 1 < cfg->chapter_count) dots_w += dot_gap;
        }
        dots_w += dots_pad_r + 1.0 * scale; /* border-right */
    }

    CGFloat inner_w = 0.0;
    if (show_dots) inner_w += dots_w + gap;
    inner_w += accent_sz + gap + (CGFloat)text_w;
    if (show_tag) inner_w += gap + 1.0 * scale + tag_pad_l + (CGFloat)tag_w;

    CGFloat pill_w = ceil(inner_w + 2.0 * pad_x);
    CGFloat pill_h = ceil(fmax(text_asc + text_desc, 20.0 * scale) + 2.0 * pad_y);

    /* Generous margin for drop shadow */
    CGFloat margin_x = ceil(56.0 * scale);
    CGFloat margin_top = ceil(32.0 * scale);
    CGFloat margin_bot = ceil(64.0 * scale);
    int tex_w = (int)ceil(pill_w + 2.0 * margin_x);
    int tex_h = (int)ceil(pill_h + margin_top + margin_bot);
    if (tex_w < 16) tex_w = 16;
    if (tex_h < 16) tex_h = 16;

    size_t row_bytes = (size_t)tex_w * 4;
    uint8_t *pixels = (uint8_t *)calloc((size_t)tex_h, row_bytes);
    if (pixels) {
        CGContextRef ctx = CGBitmapContextCreate(
            pixels,
            (size_t)tex_w,
            (size_t)tex_h,
            8,
            row_bytes,
            cs,
            kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big
        );
        if (ctx) {
            CGContextSetAllowsAntialiasing(ctx, true);
            CGContextSetShouldAntialias(ctx, true);
            CGContextSetAllowsFontSmoothing(ctx, true);
            CGContextSetShouldSmoothFonts(ctx, true);

            /* CoreGraphics Y=0 is bottom */
            CGRect pill_rect = CGRectMake(margin_x, margin_bot, pill_w, pill_h);
            CGFloat pill_r = pill_h * 0.5;

            /* Drop shadow + pill fill */
            CGContextSaveGState(ctx);
            CGFloat shadow_c[4] = {15.0 / 255.0, 23.0 / 255.0, 42.0 / 255.0, 0.30};
            CGColorRef cg_shadow = CGColorCreate(cs, shadow_c);
            CGContextSetShadowWithColor(ctx, CGSizeMake(0.0, -18.0 * scale), 44.0 * scale, cg_shadow);
            CGColorRelease(cg_shadow);

            add_rounded_rect(ctx, pill_rect, pill_r);
            CGContextSetRGBFillColor(ctx, 15.0 / 255.0, 23.0 / 255.0, 42.0 / 255.0, 0.88);
            CGContextFillPath(ctx);
            CGContextRestoreGState(ctx);

            /* Subtle border */
            CGRect border_rect = CGRectInset(pill_rect, 0.5 * scale, 0.5 * scale);
            add_rounded_rect(ctx, border_rect, (border_rect.size.height) * 0.5);
            CGContextSetRGBStrokeColor(ctx, 1.0, 1.0, 1.0, 0.14);
            CGContextSetLineWidth(ctx, 1.0 * scale);
            CGContextStrokePath(ctx);

            CGFloat cy = margin_bot + pill_h * 0.5;
            CGFloat x = margin_x + pad_x;

            /* Progress dots */
            if (show_dots) {
                for (size_t i = 0; i < cfg->chapter_count; i++) {
                    CGFloat dw = (i == active_idx) ? dot_active_w : dot_sz;
                    CGRect dr = CGRectMake(x, cy - dot_sz * 0.5, dw, dot_sz);
                    add_rounded_rect(ctx, dr, dot_sz * 0.5);
                    if (i == active_idx) {
                        CGContextSetRGBFillColor(ctx, 1.0, 1.0, 1.0, 1.0);
                    } else if (i < active_idx) {
                        CGContextSetRGBFillColor(ctx, 1.0, 1.0, 1.0, 0.58);
                    } else {
                        CGContextSetRGBFillColor(ctx, 1.0, 1.0, 1.0, 0.28);
                    }
                    CGContextFillPath(ctx);
                    x += dw + ((i + 1 < cfg->chapter_count) ? dot_gap : 0.0);
                }
                x += dots_pad_r;
                /* Divider line */
                CGContextSetRGBFillColor(ctx, 1.0, 1.0, 1.0, 0.18);
                CGContextFillRect(ctx, CGRectMake(x, cy - 8.0 * scale, 1.0 * scale, 16.0 * scale));
                x += 1.0 * scale + gap;
            }

            /* Accent dot */
            CGRect ar = CGRectMake(x, cy - accent_sz * 0.5, accent_sz, accent_sz);
            CGContextSetRGBFillColor(ctx, ch->accent_srgb[0], ch->accent_srgb[1], ch->accent_srgb[2], 1.0);
            CGContextFillEllipseInRect(ctx, ar);
            x += accent_sz + gap;

            /* Chapter text */
            CGFloat text_baseline = cy - (text_asc - text_desc) * 0.5;
            CGContextSetTextMatrix(ctx, CGAffineTransformIdentity);
            CGContextSetTextPosition(ctx, x, text_baseline);
            CTLineDraw(line_text, ctx);
            x += (CGFloat)text_w;

            /* Tag */
            if (show_tag && line_tag) {
                x += gap;
                CGContextSetRGBFillColor(ctx, 1.0, 1.0, 1.0, 0.18);
                CGContextFillRect(ctx, CGRectMake(x, cy - 8.0 * scale, 1.0 * scale, 16.0 * scale));
                x += 1.0 * scale + tag_pad_l;
                CGFloat tag_baseline = cy - (tag_asc - tag_desc) * 0.5;
                CGContextSetTextPosition(ctx, x, tag_baseline);
                CTLineDraw(line_tag, ctx);
            }

            CGContextRelease(ctx);

            MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                                          width:(NSUInteger)tex_w
                                                                                         height:(NSUInteger)tex_h
                                                                                      mipmapped:NO];
            td.usage = MTLTextureUsageShaderRead;
            td.storageMode = MTLStorageModeShared;
            id<MTLTexture> tex = [device newTextureWithDescriptor:td];
            if (tex) {
                [tex replaceRegion:MTLRegionMake2D(0, 0, (NSUInteger)tex_w, (NSUInteger)tex_h)
                       mipmapLevel:0
                         withBytes:pixels
                       bytesPerRow:row_bytes];
                res.tex = tex;
                res.px_w = tex_w;
                res.px_h = tex_h;
            }
        }
        free(pixels);
    }

    if (line_tag) CFRelease(line_tag);
    CFRelease(line_text);
    CGColorRelease(cg_white);
    CGColorRelease(cg_tag);
    CGColorSpaceRelease(cs);
    CFRelease(font_semi);
    CFRelease(font_tag);
    return res;
}

/* -------------------------------------------------------------------------- */
/* Pipeline Helpers                                                           */
/* -------------------------------------------------------------------------- */

static id<MTLRenderPipelineState> make_scene_pipe(
    id<MTLDevice> dev,
    id<MTLLibrary> lib,
    NSString *vs_name,
    NSString *fs_name,
    bool alpha_blend,
    char *err_buf,
    size_t err_buf_len
) {
    id<MTLFunction> vs = [lib newFunctionWithName:vs_name];
    id<MTLFunction> fs = [lib newFunctionWithName:fs_name];
    if (!vs || !fs) {
        set_err(err_buf, err_buf_len, "missing Metal shader function %s/%s", vs_name.UTF8String, fs_name.UTF8String);
        return nil;
    }
    MTLRenderPipelineDescriptor *desc = [[MTLRenderPipelineDescriptor alloc] init];
    desc.vertexFunction = vs;
    desc.fragmentFunction = fs;
    desc.rasterSampleCount = 4;
    desc.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA16Float;
    desc.depthAttachmentPixelFormat = MTLPixelFormatDepth32Float;
    if (alpha_blend) {
        desc.colorAttachments[0].blendingEnabled = YES;
        desc.colorAttachments[0].rgbBlendOperation = MTLBlendOperationAdd;
        desc.colorAttachments[0].alphaBlendOperation = MTLBlendOperationAdd;
        desc.colorAttachments[0].sourceRGBBlendFactor = MTLBlendFactorSourceAlpha;
        desc.colorAttachments[0].destinationRGBBlendFactor = MTLBlendFactorOneMinusSourceAlpha;
        desc.colorAttachments[0].sourceAlphaBlendFactor = MTLBlendFactorOne;
        desc.colorAttachments[0].destinationAlphaBlendFactor = MTLBlendFactorOneMinusSourceAlpha;
    }
    NSError *err = nil;
    id<MTLRenderPipelineState> pso = [dev newRenderPipelineStateWithDescriptor:desc error:&err];
    if (!pso) {
        set_err(err_buf, err_buf_len, "pipeline %s failed: %s", fs_name.UTF8String, err.localizedDescription.UTF8String);
    }
    return pso;
}

/* -------------------------------------------------------------------------- */
/* Public Renderer Lifecycle                                                  */
/* -------------------------------------------------------------------------- */

DmMetalRenderer *dm_renderer_create(
    int width,
    int height,
    DmReadbackFormat readback_fmt,
    const DmSceneConfig *cfg,
    char *err_buf,
    size_t err_buf_len
) {
    @autoreleasepool {
        if (width <= 0 || height <= 0) {
            set_err(err_buf, err_buf_len, "invalid render dimensions %dx%d", width, height);
            return NULL;
        }
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (!dev) {
            set_err(err_buf, err_buf_len, "no Metal GPU device available");
            return NULL;
        }
        id<MTLCommandQueue> queue = [dev newCommandQueue];
        if (!queue) {
            set_err(err_buf, err_buf_len, "failed to create Metal command queue");
            return NULL;
        }

        NSError *err = nil;
        NSString *src = [NSString stringWithUTF8String:DM_METAL_SHADER_SOURCE];
        MTLCompileOptions *opts = [[MTLCompileOptions alloc] init];
        id<MTLLibrary> lib = [dev newLibraryWithSource:src options:opts error:&err];
        if (!lib) {
            set_err(err_buf, err_buf_len, "Metal shader compilation failed: %s",
                    err ? err.localizedDescription.UTF8String : "unknown");
            return NULL;
        }

        DmMetalRenderer *r = (DmMetalRenderer *)calloc(1, sizeof(DmMetalRenderer));
        if (!r) return NULL;
        r->width = width;
        r->height = height;
        r->readback_fmt = readback_fmt;
        if (readback_fmt == DM_PIX_NV12) {
            r->bytes_per_row = (size_t)width;
            r->frame_bytes = ((size_t)width * (size_t)height * 3) / 2;
        } else {
            size_t bpp = (readback_fmt == DM_PIX_RGBA16) ? 8 : 4;
            r->bytes_per_row = (size_t)width * bpp;
            r->frame_bytes = r->bytes_per_row * (size_t)height;
        }
        r->device = dev;
        r->queue = queue;

        /* Scene pipelines */
        r->pipe_bg_dark  = make_scene_pipe(dev, lib, @"scene_vertex", @"bg_dark_fragment", NO, err_buf, err_buf_len);
        r->pipe_bg_light = make_scene_pipe(dev, lib, @"scene_vertex", @"bg_light_fragment", NO, err_buf, err_buf_len);
        r->pipe_shadow   = make_scene_pipe(dev, lib, @"scene_vertex", @"shadow_fragment", YES, err_buf, err_buf_len);
        r->pipe_bezel    = make_scene_pipe(dev, lib, @"scene_vertex", @"bezel_fragment", NO, err_buf, err_buf_len);
        r->pipe_screen   = make_scene_pipe(dev, lib, @"scene_vertex", @"screen_fragment", NO, err_buf, err_buf_len);
        if (!r->pipe_bg_dark || !r->pipe_bg_light || !r->pipe_shadow || !r->pipe_bezel || !r->pipe_screen) {
            dm_renderer_destroy(r);
            return NULL;
        }

        MTLPixelFormat out_fmt = (readback_fmt == DM_PIX_RGBA16) ? MTLPixelFormatRGBA16Unorm : MTLPixelFormatRGBA8Unorm;

        /* Bloom extract & separable blur pipelines (RGBA16Float half-res) */
        {
            MTLRenderPipelineDescriptor *desc = [[MTLRenderPipelineDescriptor alloc] init];
            desc.vertexFunction = [lib newFunctionWithName:@"post_vertex"];
            desc.fragmentFunction = [lib newFunctionWithName:@"bloom_extract_fragment"];
            desc.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA16Float;
            r->pipe_bloom_extract = [dev newRenderPipelineStateWithDescriptor:desc error:&err];

            desc.fragmentFunction = [lib newFunctionWithName:@"bloom_blur_fragment"];
            r->pipe_bloom_blur = [dev newRenderPipelineStateWithDescriptor:desc error:&err];
            if (!r->pipe_bloom_extract || !r->pipe_bloom_blur) {
                set_err(err_buf, err_buf_len, "bloom pipeline failed: %s",
                        err ? err.localizedDescription.UTF8String : "unknown");
                dm_renderer_destroy(r);
                return NULL;
            }
        }

        /* Optional GPU RGBA -> NV12 compute pipeline */
        if (readback_fmt == DM_PIX_NV12) {
            id<MTLFunction> fn_nv12 = [lib newFunctionWithName:@"rgba_to_nv12"];
            r->pipe_nv12 = [dev newComputePipelineStateWithFunction:fn_nv12 error:&err];
            if (!r->pipe_nv12) {
                set_err(err_buf, err_buf_len, "nv12 compute pipeline failed: %s",
                        err ? err.localizedDescription.UTF8String : "unknown");
                dm_renderer_destroy(r);
                return NULL;
            }
        }

        /* Post-pass pipeline */
        {
            MTLRenderPipelineDescriptor *desc = [[MTLRenderPipelineDescriptor alloc] init];
            desc.vertexFunction = [lib newFunctionWithName:@"post_vertex"];
            desc.fragmentFunction = [lib newFunctionWithName:@"post_fragment"];
            desc.colorAttachments[0].pixelFormat = out_fmt;
            r->pipe_post = [dev newRenderPipelineStateWithDescriptor:desc error:&err];
            if (!r->pipe_post) {
                set_err(err_buf, err_buf_len, "post pipeline failed: %s", err.localizedDescription.UTF8String);
                dm_renderer_destroy(r);
                return NULL;
            }
        }

        /* Overlay pipeline (premultiplied alpha) */
        {
            MTLRenderPipelineDescriptor *desc = [[MTLRenderPipelineDescriptor alloc] init];
            desc.vertexFunction = [lib newFunctionWithName:@"overlay_vertex"];
            desc.fragmentFunction = [lib newFunctionWithName:@"overlay_fragment"];
            desc.colorAttachments[0].pixelFormat = out_fmt;
            desc.colorAttachments[0].blendingEnabled = YES;
            desc.colorAttachments[0].rgbBlendOperation = MTLBlendOperationAdd;
            desc.colorAttachments[0].alphaBlendOperation = MTLBlendOperationAdd;
            desc.colorAttachments[0].sourceRGBBlendFactor = MTLBlendFactorOne;
            desc.colorAttachments[0].destinationRGBBlendFactor = MTLBlendFactorOneMinusSourceAlpha;
            desc.colorAttachments[0].sourceAlphaBlendFactor = MTLBlendFactorOne;
            desc.colorAttachments[0].destinationAlphaBlendFactor = MTLBlendFactorOneMinusSourceAlpha;
            r->pipe_overlay = [dev newRenderPipelineStateWithDescriptor:desc error:&err];
            if (!r->pipe_overlay) {
                set_err(err_buf, err_buf_len, "overlay pipeline failed: %s", err.localizedDescription.UTF8String);
                dm_renderer_destroy(r);
                return NULL;
            }
        }

        /* Depth-stencil states */
        {
            MTLDepthStencilDescriptor *dsd = [[MTLDepthStencilDescriptor alloc] init];
            dsd.depthCompareFunction = MTLCompareFunctionLessEqual;
            dsd.depthWriteEnabled = YES;
            r->ds_write = [dev newDepthStencilStateWithDescriptor:dsd];

            dsd.depthCompareFunction = MTLCompareFunctionLessEqual;
            dsd.depthWriteEnabled = NO;
            r->ds_nowrite = [dev newDepthStencilStateWithDescriptor:dsd];

            dsd.depthCompareFunction = MTLCompareFunctionAlways;
            dsd.depthWriteEnabled = NO;
            r->ds_none = [dev newDepthStencilStateWithDescriptor:dsd];
        }

        /* Samplers */
        {
            MTLSamplerDescriptor *sd = [[MTLSamplerDescriptor alloc] init];
            sd.minFilter = MTLSamplerMinMagFilterLinear;
            sd.magFilter = MTLSamplerMinMagFilterLinear;
            sd.mipFilter = MTLSamplerMipFilterLinear;
            sd.maxAnisotropy = 16;
            sd.sAddressMode = MTLSamplerAddressModeClampToEdge;
            sd.tAddressMode = MTLSamplerAddressModeClampToEdge;
            r->samp_screen = [dev newSamplerStateWithDescriptor:sd];

            sd.mipFilter = MTLSamplerMipFilterNotMipmapped;
            sd.maxAnisotropy = 1;
            r->samp_linear = [dev newSamplerStateWithDescriptor:sd];

            sd.minFilter = MTLSamplerMinMagFilterNearest;
            sd.magFilter = MTLSamplerMinMagFilterNearest;
            r->samp_point = [dev newSamplerStateWithDescriptor:sd];
        }

        /* Geometry matching studio.html */
        r->vb_bg     = make_plane_vb(dev, 58.0f, 36.0f);
        r->vb_shadow = make_plane_vb(dev, 16.0f + 4.4f, 9.0f + 4.4f);
        r->vb_bezel  = make_box_vb(dev, 16.0f + 0.24f, 9.0f + 0.24f, 0.16f);
        r->vb_screen = make_plane_vb(dev, 16.0f, 9.0f);

        /* Render targets (4x MSAA scene + resolve + double-buffered final output & readback) */
        {
            MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA16Float
                                                                                          width:(NSUInteger)width
                                                                                         height:(NSUInteger)height
                                                                                      mipmapped:NO];
            td.textureType = MTLTextureType2DMultisample;
            td.sampleCount = 4;
            td.storageMode = MTLStorageModePrivate;
            td.usage = MTLTextureUsageRenderTarget;
            r->msaa_color = [dev newTextureWithDescriptor:td];

            td.pixelFormat = MTLPixelFormatDepth32Float;
            r->msaa_depth = [dev newTextureWithDescriptor:td];

            td.textureType = MTLTextureType2D;
            td.sampleCount = 1;
            td.pixelFormat = MTLPixelFormatRGBA16Float;
            td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
            r->resolve_color = [dev newTextureWithDescriptor:td];

            td.pixelFormat = MTLPixelFormatDepth32Float;
            r->resolve_depth = [dev newTextureWithDescriptor:td];

            /* Half-resolution bloom ping-pong targets */
            r->bloom_w = width / 2 > 1 ? width / 2 : 1;
            r->bloom_h = height / 2 > 1 ? height / 2 : 1;
            MTLTextureDescriptor *btd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA16Float
                                                                                           width:(NSUInteger)r->bloom_w
                                                                                          height:(NSUInteger)r->bloom_h
                                                                                       mipmapped:NO];
            btd.storageMode = MTLStorageModePrivate;
            btd.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
            r->bloom_a = [dev newTextureWithDescriptor:btd];
            r->bloom_b = [dev newTextureWithDescriptor:btd];

            td.pixelFormat = out_fmt;
            td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
            for (int i = 0; i < 2; i++) {
                r->final_tex[i] = [dev newTextureWithDescriptor:td];
                r->readback_buf[i] = [dev newBufferWithLength:r->frame_bytes options:MTLResourceStorageModeShared];
            }
        }

        /* Pre-rasterize lower-third chapter overlays once */
        if (cfg && cfg->chapter_count > 0) {
            r->chapter_overlays = (ChapterOverlay *)calloc(cfg->chapter_count, sizeof(ChapterOverlay));
            if (r->chapter_overlays) {
                r->chapter_overlay_count = cfg->chapter_count;
                for (size_t i = 0; i < cfg->chapter_count; i++) {
                    r->chapter_overlays[i] = build_chapter_overlay(dev, cfg, i, height);
                }
            }
        }

        return r;
    }
}

void dm_renderer_destroy(DmMetalRenderer *r) {
    if (!r) return;
    @autoreleasepool {
        for (int i = 0; i < 2; i++) {
            if (r->pending_cb[i]) {
                [r->pending_cb[i] waitUntilCompleted];
                r->pending_cb[i] = nil;
            }
            r->final_tex[i] = nil;
            r->readback_buf[i] = nil;
        }
        if (r->chapter_overlays) {
            for (size_t i = 0; i < r->chapter_overlay_count; i++) {
                r->chapter_overlays[i].tex = nil;
            }
            free(r->chapter_overlays);
        }
        r->screen_tex = nil;
        r->msaa_color = nil;
        r->msaa_depth = nil;
        r->resolve_color = nil;
        r->resolve_depth = nil;
        r->bloom_a = nil;
        r->bloom_b = nil;
        r->vb_bg = nil;
        r->vb_shadow = nil;
        r->vb_bezel = nil;
        r->vb_screen = nil;
        r->samp_screen = nil;
        r->samp_linear = nil;
        r->samp_point = nil;
        r->ds_write = nil;
        r->ds_nowrite = nil;
        r->ds_none = nil;
        r->pipe_bg_dark = nil;
        r->pipe_bg_light = nil;
        r->pipe_shadow = nil;
        r->pipe_bezel = nil;
        r->pipe_screen = nil;
        r->pipe_post = nil;
        r->pipe_overlay = nil;
        r->pipe_bloom_extract = nil;
        r->pipe_bloom_blur = nil;
        r->pipe_nv12 = nil;
        r->queue = nil;
        r->device = nil;
        free(r);
    }
}

bool dm_renderer_set_screen_image(
    DmMetalRenderer *r,
    const char *image_path,
    char *err_buf,
    size_t err_buf_len
) {
    if (!r || !image_path) return false;
    if (r->screen_tex && strcmp(r->cached_img_path, image_path) == 0) {
        return true;
    }

    @autoreleasepool {
        NSString *ns_path = [NSString stringWithUTF8String:image_path];
        NSURL *url = [NSURL fileURLWithPath:ns_path];
        CGImageSourceRef src = CGImageSourceCreateWithURL((__bridge CFURLRef)url, NULL);
        if (!src) {
            set_err(err_buf, err_buf_len, "failed to open image: %s", image_path);
            return false;
        }
        CGImageRef img = CGImageSourceCreateImageAtIndex(src, 0, NULL);
        CFRelease(src);
        if (!img) {
            set_err(err_buf, err_buf_len, "failed to decode image: %s", image_path);
            return false;
        }

        size_t w = CGImageGetWidth(img);
        size_t h = CGImageGetHeight(img);
        size_t bpr = w * 4;
        uint8_t *rgba = (uint8_t *)calloc(h, bpr);
        if (!rgba) {
            CGImageRelease(img);
            set_err(err_buf, err_buf_len, "out of memory decoding image %zux%zu", w, h);
            return false;
        }

        CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
        CGContextRef ctx = CGBitmapContextCreate(
            rgba, w, h, 8, bpr, cs,
            kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big
        );
        CGColorSpaceRelease(cs);
        if (!ctx) {
            free(rgba);
            CGImageRelease(img);
            set_err(err_buf, err_buf_len, "failed to create bitmap context");
            return false;
        }
        CGContextDrawImage(ctx, CGRectMake(0, 0, (CGFloat)w, (CGFloat)h), img);
        CGContextRelease(ctx);
        CGImageRelease(img);

        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB
                                                                                      width:(NSUInteger)w
                                                                                     height:(NSUInteger)h
                                                                                  mipmapped:YES];
        td.usage = MTLTextureUsageShaderRead;
        td.storageMode = MTLStorageModeShared;
        id<MTLTexture> tex = [r->device newTextureWithDescriptor:td];
        if (!tex) {
            free(rgba);
            set_err(err_buf, err_buf_len, "failed to create screen Metal texture");
            return false;
        }
        [tex replaceRegion:MTLRegionMake2D(0, 0, (NSUInteger)w, (NSUInteger)h)
               mipmapLevel:0
                 withBytes:rgba
               bytesPerRow:bpr];
        free(rgba);

        /* Generate full mipmap chain on GPU */
        id<MTLCommandBuffer> cb = [r->queue commandBuffer];
        id<MTLBlitCommandEncoder> blit = [cb blitCommandEncoder];
        [blit generateMipmapsForTexture:tex];
        [blit endEncoding];
        [cb commit];
        [cb waitUntilCompleted];

        r->screen_tex = tex;
        strncpy(r->cached_img_path, image_path, sizeof(r->cached_img_path) - 1);
        r->cached_img_path[sizeof(r->cached_img_path) - 1] = '\0';
        return true;
    }
}

static void encode_frame_passes(
    DmMetalRenderer *r,
    id<MTLCommandBuffer> cb,
    const DmSceneConfig *cfg,
    const DmFrameState *state,
    bool debug_passes,
    id<MTLTexture> out_tex,
    int out_w,
    int out_h
) {
    float aspect = (float)r->width / (float)r->height;
    float near_z = 0.5f;
    float far_z  = 65.0f;
    float proj[16], view[16], vp[16];
    const float up[3] = { 0.0f, 1.0f, 0.0f };
    dm_mat4_perspective_metal(cfg->fov, aspect, near_z, far_z, proj);
    dm_mat4_look_at(state->cam_pos, state->look_pos, up, view);
    dm_mat4_mul(proj, view, vp);

    bool is_dark = (cfg->theme == DM_THEME_DARK);

    /* Base uniforms shared across draws */
    MetalDrawUniforms base_u;
    memset(&base_u, 0, sizeof(base_u));
    base_u.camPos = simd_make_float4(state->cam_pos[0], state->cam_pos[1], state->cam_pos[2], 1.0f);
    base_u.tint = simd_make_float4(state->tint_linear[0], state->tint_linear[1], state->tint_linear[2], 1.0f);
    base_u.borderGlow = simd_make_float4(state->border_glow[0], state->border_glow[1], state->border_glow[2], 1.0f);
    base_u.keyLightDir = simd_make_float4(-6.0f, 9.0f, 10.0f, 0.0f);
    base_u.keyLightColor = simd_make_float4(2.0f, 2.0f, 2.0f, 1.0f);
    base_u.rimLightDir = simd_make_float4(8.0f, 2.0f, 5.0f, 0.0f);
    float rim_int = is_dark ? 1.4f : 0.9f;
    base_u.rimLightColor = simd_make_float4(
        state->rim_light_color[0] * rim_int,
        state->rim_light_color[1] * rim_int,
        state->rim_light_color[2] * rim_int,
        1.0f
    );
    float amb_int = is_dark ? 0.35f : 0.85f;
    base_u.ambientColor = simd_make_float4(amb_int, amb_int, amb_int, 1.0f);
    float bezel_lin[3];
    dm_parse_hex_color(is_dark ? "#0f1215" : "#d7dde6", NULL, bezel_lin);
    base_u.materialColor = simd_make_float4(bezel_lin[0], bezel_lin[1], bezel_lin[2], 1.0f);
    base_u.params0 = simd_make_float4(
        is_dark ? 0.20f : 0.25f,
        is_dark ? 0.35f : 0.28f,
        is_dark ? 0.72f : 0.45f,
        is_dark ? 1.0f  : 0.0f
    );
    base_u.params1 = simd_make_float4(
        state->sheen_pos,
        (float)cfg->surface,
        state->macro_blend,
        state->has_cursor ? 1.0f : 0.0f
    );
    base_u.cursorInfo = simd_make_float4(
        state->cursor_uv[0],
        state->cursor_uv[1],
        state->cursor_opacity,
        (float)state->active_click_count
    );
    for (int i = 0; i < state->active_click_count && i < DM_MAX_ACTIVE_CLICKS; i++) {
        base_u.clicksPos[i] = simd_make_float4(
            state->active_clicks[i].x,
            state->active_clicks[i].y,
            state->active_clicks[i].progress,
            0.0f
        );
        base_u.clicksColor[i] = simd_make_float4(
            state->active_clicks[i].color[0],
            state->active_clicks[i].color[1],
            state->active_clicks[i].color[2],
            1.0f
        );
    }

    /* ---------------- Pass 1: 3D Scene (4x MSAA -> Resolve) ---------------- */
    MTLRenderPassDescriptor *rp1 = [MTLRenderPassDescriptor renderPassDescriptor];
    float bg_clear[3];
    dm_parse_hex_color(is_dark ? "#040608" : "#e4e9f0", NULL, bg_clear);
    rp1.colorAttachments[0].texture = r->msaa_color;
    rp1.colorAttachments[0].resolveTexture = r->resolve_color;
    rp1.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp1.colorAttachments[0].storeAction = MTLStoreActionMultisampleResolve;
    rp1.colorAttachments[0].clearColor = MTLClearColorMake(bg_clear[0], bg_clear[1], bg_clear[2], 1.0);

    rp1.depthAttachment.texture = r->msaa_depth;
    rp1.depthAttachment.resolveTexture = r->resolve_depth;
    rp1.depthAttachment.loadAction = MTLLoadActionClear;
    rp1.depthAttachment.storeAction = MTLStoreActionMultisampleResolve;
    rp1.depthAttachment.depthResolveFilter = MTLMultisampleDepthResolveFilterSample0;
    rp1.depthAttachment.clearDepth = 1.0;

    id<MTLRenderCommandEncoder> enc1 = [cb renderCommandEncoderWithDescriptor:rp1];
    [enc1 setViewport:(MTLViewport){ 0.0, 0.0, (double)r->width, (double)r->height, 0.0, 1.0 }];

    /* 1a. Backdrop plane at (0, 0, -5.8), depthWrite = NO */
    {
        float model[16], mvp[16];
        dm_mat4_translate(0.0f, 0.0f, -5.8f, model);
        dm_mat4_mul(vp, model, mvp);
        MetalDrawUniforms u = base_u;
        u.model = mat4_from_floats(model);
        u.mvp   = mat4_from_floats(mvp);
        [enc1 setRenderPipelineState:(is_dark ? r->pipe_bg_dark : r->pipe_bg_light)];
        [enc1 setDepthStencilState:r->ds_nowrite];
        [enc1 setVertexBuffer:r->vb_bg offset:0 atIndex:0];
        [enc1 setVertexBytes:&u length:sizeof(u) atIndex:1];
        [enc1 setFragmentBytes:&u length:sizeof(u) atIndex:1];
        [enc1 drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:6];
    }

    /* 1b. Light-theme drop shadow plane at (0.18, -0.32, -0.45), transparent, depthWrite = NO */
    if (!is_dark) {
        float model[16], mvp[16];
        dm_mat4_translate(0.18f, -0.32f, -0.45f, model);
        dm_mat4_mul(vp, model, mvp);
        MetalDrawUniforms u = base_u;
        u.model = mat4_from_floats(model);
        u.mvp   = mat4_from_floats(mvp);
        [enc1 setRenderPipelineState:r->pipe_shadow];
        [enc1 setDepthStencilState:r->ds_nowrite];
        [enc1 setVertexBuffer:r->vb_shadow offset:0 atIndex:0];
        [enc1 setVertexBytes:&u length:sizeof(u) atIndex:1];
        [enc1 drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:6];
    }

    /* 1c. Bezel box at (0, 0, -0.095), depthWrite = YES */
    {
        float model[16], mvp[16];
        dm_mat4_translate(0.0f, 0.0f, -0.095f, model);
        dm_mat4_mul(vp, model, mvp);
        MetalDrawUniforms u = base_u;
        u.model = mat4_from_floats(model);
        u.mvp   = mat4_from_floats(mvp);
        [enc1 setRenderPipelineState:r->pipe_bezel];
        [enc1 setDepthStencilState:r->ds_write];
        [enc1 setVertexBuffer:r->vb_bezel offset:0 atIndex:0];
        [enc1 setVertexBytes:&u length:sizeof(u) atIndex:1];
        [enc1 setFragmentBytes:&u length:sizeof(u) atIndex:1];
        [enc1 drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:36];
    }

    /* 1d. Screen plane at (0, 0, 0.0), depthWrite = YES */
    {
        float model[16], mvp[16];
        dm_mat4_identity(model);
        dm_mat4_mul(vp, model, mvp);
        MetalDrawUniforms u = base_u;
        u.model = mat4_from_floats(model);
        u.mvp   = mat4_from_floats(mvp);
        [enc1 setRenderPipelineState:r->pipe_screen];
        [enc1 setDepthStencilState:r->ds_write];
        [enc1 setVertexBuffer:r->vb_screen offset:0 atIndex:0];
        [enc1 setVertexBytes:&u length:sizeof(u) atIndex:1];
        [enc1 setFragmentBytes:&u length:sizeof(u) atIndex:1];
        [enc1 setFragmentTexture:r->screen_tex atIndex:0];
        [enc1 setFragmentSamplerState:r->samp_screen atIndex:0];
        [enc1 drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:6];
    }

    [enc1 endEncoding];

    /* ---------------- Pass 1.5: Optional Half-Res Separable Bloom ---------------- */
    if (cfg->bloom > 0.001f) {
        MTLViewport bvp = { 0.0, 0.0, (double)r->bloom_w, (double)r->bloom_h, 0.0, 1.0 };

        /* Extract bright highlights -> bloom_a */
        {
            MTLRenderPassDescriptor *rpb = [MTLRenderPassDescriptor renderPassDescriptor];
            rpb.colorAttachments[0].texture = r->bloom_a;
            rpb.colorAttachments[0].loadAction = MTLLoadActionDontCare;
            rpb.colorAttachments[0].storeAction = MTLStoreActionStore;
            id<MTLRenderCommandEncoder> eb = [cb renderCommandEncoderWithDescriptor:rpb];
            [eb setViewport:bvp];
            MetalBloomUniforms bu = { simd_make_float2(0.0f, 0.0f), 0.85f, 0.0f };
            [eb setRenderPipelineState:r->pipe_bloom_extract];
            [eb setFragmentBytes:&bu length:sizeof(bu) atIndex:0];
            [eb setFragmentTexture:r->resolve_color atIndex:0];
            [eb setFragmentSamplerState:r->samp_linear atIndex:0];
            [eb drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
            [eb endEncoding];
        }
        /* Horizontal Gaussian blur bloom_a -> bloom_b */
        {
            MTLRenderPassDescriptor *rpb = [MTLRenderPassDescriptor renderPassDescriptor];
            rpb.colorAttachments[0].texture = r->bloom_b;
            rpb.colorAttachments[0].loadAction = MTLLoadActionDontCare;
            rpb.colorAttachments[0].storeAction = MTLStoreActionStore;
            id<MTLRenderCommandEncoder> eb = [cb renderCommandEncoderWithDescriptor:rpb];
            [eb setViewport:bvp];
            MetalBloomUniforms bu = { simd_make_float2(1.0f / (float)r->bloom_w, 0.0f), 0.85f, 0.0f };
            [eb setRenderPipelineState:r->pipe_bloom_blur];
            [eb setFragmentBytes:&bu length:sizeof(bu) atIndex:0];
            [eb setFragmentTexture:r->bloom_a atIndex:0];
            [eb setFragmentSamplerState:r->samp_linear atIndex:0];
            [eb drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
            [eb endEncoding];
        }
        /* Vertical Gaussian blur bloom_b -> bloom_a */
        {
            MTLRenderPassDescriptor *rpb = [MTLRenderPassDescriptor renderPassDescriptor];
            rpb.colorAttachments[0].texture = r->bloom_a;
            rpb.colorAttachments[0].loadAction = MTLLoadActionDontCare;
            rpb.colorAttachments[0].storeAction = MTLStoreActionStore;
            id<MTLRenderCommandEncoder> eb = [cb renderCommandEncoderWithDescriptor:rpb];
            [eb setViewport:bvp];
            MetalBloomUniforms bu = { simd_make_float2(0.0f, 1.0f / (float)r->bloom_h), 0.85f, 0.0f };
            [eb setRenderPipelineState:r->pipe_bloom_blur];
            [eb setFragmentBytes:&bu length:sizeof(bu) atIndex:0];
            [eb setFragmentTexture:r->bloom_b atIndex:0];
            [eb setFragmentSamplerState:r->samp_linear atIndex:0];
            [eb drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
            [eb endEncoding];
        }
    }

    /* ---------------- Pass 2: DoF Bokeh + Bloom + Vignette + Grain + Lower-Third ---------------- */
    MTLRenderPassDescriptor *rp2 = [MTLRenderPassDescriptor renderPassDescriptor];
    rp2.colorAttachments[0].texture = out_tex;
    rp2.colorAttachments[0].loadAction = MTLLoadActionDontCare;
    rp2.colorAttachments[0].storeAction = MTLStoreActionStore;

    id<MTLRenderCommandEncoder> enc2 = [cb renderCommandEncoderWithDescriptor:rp2];
    [enc2 setViewport:(MTLViewport){ 0.0, 0.0, (double)out_w, (double)out_h, 0.0, 1.0 }];

    MetalPostUniforms pu;
    memset(&pu, 0, sizeof(pu));
    pu.resolution = simd_make_float2((float)r->width, (float)r->height);
    pu.cameraNear = near_z;
    pu.cameraFar  = far_z;
    pu.focusDist  = state->focus_dist;
    pu.aperture   = state->aperture;
    pu.time       = state->t;
    pu.vigAmt     = is_dark ? 0.32f : 0.14f;
    pu.grainAmt   = is_dark ? 0.0075f : 0.0055f;
    pu.passesView = debug_passes ? 1.0f : 0.0f;
    pu.bloomAmt   = cfg->bloom;
    pu.hdrMode    = (cfg->hdr && r->readback_fmt == DM_PIX_RGBA16) ? 1.0f : 0.0f;

    [enc2 setRenderPipelineState:r->pipe_post];
    [enc2 setFragmentBytes:&pu length:sizeof(pu) atIndex:0];
    [enc2 setFragmentTexture:r->resolve_color atIndex:0];
    [enc2 setFragmentTexture:r->resolve_depth atIndex:1];
    [enc2 setFragmentTexture:r->bloom_a atIndex:2];
    [enc2 setFragmentSamplerState:r->samp_linear atIndex:0];
    [enc2 setFragmentSamplerState:r->samp_point atIndex:1];
    [enc2 drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];

    /* Optional screen-space lower-third chapter pill overlay */
    if (state->active_chapter >= 0 && (size_t)state->active_chapter < r->chapter_overlay_count) {
        const ChapterOverlay *ov = &r->chapter_overlays[state->active_chapter];
        if (ov->tex) {
            float scale = (float)r->height / 1080.0f;
            float margin_bot = ceilf(64.0f * scale);
            float pill_bottom_px = 34.0f * scale;
            float tex_bottom_px = pill_bottom_px - margin_bot;
            float tex_top_px = tex_bottom_px + (float)ov->px_h;
            float tex_left_px = ((float)r->width - (float)ov->px_w) * 0.5f;
            float tex_right_px = tex_left_px + (float)ov->px_w;

            MetalOverlayUniforms ou;
            ou.rect = simd_make_float4(
                (tex_left_px  / (float)r->width)  * 2.0f - 1.0f,
                (tex_bottom_px / (float)r->height) * 2.0f - 1.0f,
                (tex_right_px / (float)r->width)  * 2.0f - 1.0f,
                (tex_top_px   / (float)r->height) * 2.0f - 1.0f
            );

            [enc2 setRenderPipelineState:r->pipe_overlay];
            [enc2 setVertexBytes:&ou length:sizeof(ou) atIndex:0];
            [enc2 setFragmentTexture:ov->tex atIndex:0];
            [enc2 setFragmentSamplerState:r->samp_linear atIndex:0];
            [enc2 drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:6];
        }
    }

    [enc2 endEncoding];
}

bool dm_renderer_submit_frame(
    DmMetalRenderer *r,
    const DmSceneConfig *cfg,
    const DmFrameState *state,
    bool debug_passes,
    int slot,
    char *err_buf,
    size_t err_buf_len
) {
    if (!r || !cfg || !state || (slot != 0 && slot != 1)) return false;
    if (!r->screen_tex) {
        set_err(err_buf, err_buf_len, "no screen texture loaded");
        return false;
    }

    @autoreleasepool {
        if (r->pending_cb[slot]) {
            [r->pending_cb[slot] waitUntilCompleted];
            r->pending_cb[slot] = nil;
        }

        id<MTLCommandBuffer> cb = [r->queue commandBuffer];
        encode_frame_passes(r, cb, cfg, state, debug_passes, r->final_tex[slot], r->width, r->height);

        /* ---------------- Pass 3: Convert to NV12 on GPU or Blit RGBA to Shared Buffer ---------------- */
        if (r->readback_fmt == DM_PIX_NV12 && r->pipe_nv12) {
            id<MTLComputeCommandEncoder> comp = [cb computeCommandEncoder];
            [comp setComputePipelineState:r->pipe_nv12];
            [comp setTexture:r->final_tex[slot] atIndex:0];
            [comp setBuffer:r->readback_buf[slot] offset:0 atIndex:0];
            MetalNv12Params np = { (uint32_t)r->width, (uint32_t)r->height };
            [comp setBytes:&np length:sizeof(np) atIndex:1];
            MTLSize grid = MTLSizeMake((NSUInteger)(r->width / 2), (NSUInteger)(r->height / 2), 1);
            MTLSize tg = MTLSizeMake(16, 16, 1);
            [comp dispatchThreads:grid threadsPerThreadgroup:tg];
            [comp endEncoding];
        } else {
            id<MTLBlitCommandEncoder> blit = [cb blitCommandEncoder];
            [blit copyFromTexture:r->final_tex[slot]
                      sourceSlice:0
                      sourceLevel:0
                     sourceOrigin:MTLOriginMake(0, 0, 0)
                       sourceSize:MTLSizeMake((NSUInteger)r->width, (NSUInteger)r->height, 1)
                         toBuffer:r->readback_buf[slot]
                destinationOffset:0
           destinationBytesPerRow:r->bytes_per_row
         destinationBytesPerImage:r->frame_bytes];
            [blit endEncoding];
        }

        [cb commit];
        r->pending_cb[slot] = cb;
        return true;
    }
}

void *dm_renderer_mtl_device(DmMetalRenderer *r) {
    return r ? (__bridge void *)r->device : NULL;
}

bool dm_renderer_present_frame(
    DmMetalRenderer *r,
    const DmSceneConfig *cfg,
    const DmFrameState *state,
    bool debug_passes,
    void *mtl_target_texture,
    void *mtl_drawable,
    char *err_buf,
    size_t err_buf_len
) {
    if (!r || !cfg || !state || !mtl_target_texture) return false;
    if (!r->screen_tex) {
        set_err(err_buf, err_buf_len, "no screen texture loaded");
        return false;
    }
    @autoreleasepool {
        id<MTLTexture> target = (__bridge id<MTLTexture>)mtl_target_texture;
        id<MTLCommandBuffer> cb = [r->queue commandBuffer];
        encode_frame_passes(r, cb, cfg, state, debug_passes, target, (int)target.width, (int)target.height);
        if (mtl_drawable) {
            id<MTLDrawable> drw = (__bridge id<MTLDrawable>)mtl_drawable;
            [cb presentDrawable:drw];
        }
        [cb commit];
        if (!mtl_drawable) {
            [cb waitUntilCompleted];
        }
        return true;
    }
}

const void *dm_renderer_wait_slot(DmMetalRenderer *r, int slot, size_t *out_bytes) {
    if (!r || (slot != 0 && slot != 1)) return NULL;
    @autoreleasepool {
        if (r->pending_cb[slot]) {
            [r->pending_cb[slot] waitUntilCompleted];
            r->pending_cb[slot] = nil;
        }
        if (out_bytes) *out_bytes = r->frame_bytes;
        return [r->readback_buf[slot] contents];
    }
}

bool dm_write_png_rgba8(
    const char *path,
    int width,
    int height,
    const uint8_t *rgba,
    char *err_buf,
    size_t err_buf_len
) {
    if (!path || !rgba || width <= 0 || height <= 0) return false;
    @autoreleasepool {
        size_t bpr = (size_t)width * 4;
        CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
        CGDataProviderRef dp = CGDataProviderCreateWithData(NULL, rgba, bpr * (size_t)height, NULL);
        CGImageRef img = CGImageCreate(
            (size_t)width, (size_t)height,
            8, 32, bpr,
            cs,
            kCGImageAlphaNoneSkipLast | kCGBitmapByteOrder32Big,
            dp, NULL, false, kCGRenderingIntentDefault
        );
        CGDataProviderRelease(dp);
        CGColorSpaceRelease(cs);
        if (!img) {
            set_err(err_buf, err_buf_len, "CGImageCreate failed");
            return false;
        }

        NSString *ns_path = [NSString stringWithUTF8String:path];
        NSURL *url = [NSURL fileURLWithPath:ns_path];
        CGImageDestinationRef dst = CGImageDestinationCreateWithURL((__bridge CFURLRef)url, CFSTR("public.png"), 1, NULL);
        if (!dst) {
            CGImageRelease(img);
            set_err(err_buf, err_buf_len, "failed to create PNG destination: %s", path);
            return false;
        }
        CGImageDestinationAddImage(dst, img, NULL);
        bool ok = CGImageDestinationFinalize(dst);
        CFRelease(dst);
        CGImageRelease(img);
        if (!ok) {
            set_err(err_buf, err_buf_len, "CGImageDestinationFinalize failed for %s", path);
        }
        return ok;
    }
}
