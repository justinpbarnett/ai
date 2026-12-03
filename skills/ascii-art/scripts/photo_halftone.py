# Turn a photo/painting into a high-res square-grid continuous halftone dot map ('1'-'9' levels, space = empty)
# plus optional selective color tinting (e.g., crimson cloak -> OUT.tints.json).
#
# usage: [BLUR=1.2 MIX=0.45 GAMMA=0.95 ISO=... ACCENT=red] photo_halftone.py IMAGE OUT.map.txt [ROWS=180] [FG_THRESH=0.10]
#   ROWS       = target grid height in dots (140-200 gives crisp 5-6 px halftone pitch at 1080p with scale ~0.5)
#   FG_THRESH  = foreground luminance cutoff (0.0-1.0); ignored when image has an alpha channel (uses alpha > 0.2)
#   BLUR       = slight pre-sampling blur in source-scaled px (default 1.2)
#   MIX        = local contrast strength (default 0.45; higher brings out internal folds/shading)
#   GAMMA      = tone curve exponent (< 1 brightens midtones, > 1 deepens shadows; default 0.92)
#   ISO        = optional background isolation "lo,hi[,notblue][,invert]" (same as photo_dots.py)
#   ACCENT     = optional selective color extraction written to <stem>.tints.json:
#                "red" (crimson/red regions like cloaks), "gold" (warm yellow/gold), or "hue_deg,tol_deg,min_sat"
import json, os, sys
import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage

src, out = sys.argv[1], sys.argv[2]
rows = int(sys.argv[3]) if len(sys.argv) > 3 else 180
fg_thresh = float(sys.argv[4]) if len(sys.argv) > 4 else 0.10
blur_px = float(os.environ.get('BLUR', 1.2))
mix = float(os.environ.get('MIX', 0.45))
gamma = float(os.environ.get('GAMMA', 0.92))
accent = os.environ.get('ACCENT', '').strip()

raw = Image.open(src)
has_alpha = raw.mode in ('RGBA', 'LA') or (raw.mode == 'P' and 'transparency' in raw.info)
rgba = raw.convert('RGBA')
arr = np.asarray(rgba).astype(float) / 255.0
rgb_full = arr[:, :, :3]
alpha_full = arr[:, :, 3] if has_alpha else np.ones(arr.shape[:2], dtype=float)

# Compute luminance (Rec. 709)
lum_full = 0.2126 * rgb_full[:, :, 0] + 0.7152 * rgb_full[:, :, 1] + 0.0722 * rgb_full[:, :, 2]

if os.environ.get('ISO'):
    o = os.environ['ISO'].split(',')
    lo, hi = float(o[0]), float(o[1])
    base = 1.0 - lum_full if 'invert' in o else lum_full
    m = np.clip((base - lo) / max(1e-6, hi - lo), 0, 1)
    if 'notblue' in o:
        m *= np.clip(1 - (rgb_full[:, :, 2] - rgb_full[:, :, 0] - 0.06) / 0.12, 0, 1)
    fg_mask_full = m * alpha_full
    lum_full = base * fg_mask_full
else:
    fg_mask_full = alpha_full

# Resize onto a 4x oversampled square grid for crisp cell sampling
cell = 4
H = rows * cell
W = max(cell, int(round(rgba.width * (H / rgba.height) / cell)) * cell)
cols = W // cell

def resize_arr(a, mode=Image.LANCZOS, blur=0.0):
    im = Image.fromarray(np.clip(a * 255, 0, 255).astype(np.uint8)).resize((W, H), mode)
    if blur > 0:
        im = im.filter(ImageFilter.GaussianBlur(blur))
    return np.asarray(im).astype(float) / 255.0

lum = resize_arr(lum_full, blur=blur_px)
msk = resize_arr(fg_mask_full, blur=0.5)
rgb = np.stack([resize_arr(rgb_full[:, :, c], blur=0.6) for c in range(3)], axis=2)

# Foreground detection
fg = (msk > 0.25) if (has_alpha or os.environ.get('ISO')) else (lum > fg_thresh)

# Local contrast enhancement (keeps internal muscle/fold detail readable)
sigma = max(10.0, H * 0.045)
local = lum - mix * ndimage.gaussian_filter(lum, sigma) + mix * 0.5
local = np.where(fg, local, 0.0)

vals = local[fg]
if vals.size == 0:
    sys.exit('ERROR: foreground mask is empty; lower FG_THRESH or adjust ISO')
p_lo, p_hi = np.percentile(vals, 4), np.percentile(vals, 98.5)
norm = np.clip((local - p_lo) / max(1e-6, p_hi - p_lo), 0, 1) ** gamma

# Optional selective accent tint extraction (HSV hue/sat check)
tints = {}
if accent:
    mx = rgb.max(axis=2)
    mn = rgb.min(axis=2)
    delta = mx - mn
    sat = np.where(mx > 1e-6, delta / np.maximum(mx, 1e-6), 0.0)
    hue = np.zeros_like(mx)
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    m_r = (delta > 1e-6) & (mx == r)
    m_g = (delta > 1e-6) & (mx == g)
    m_b = (delta > 1e-6) & (mx == b)
    hue[m_r] = (60.0 * ((g[m_r] - b[m_r]) / delta[m_r])) % 360.0
    hue[m_g] = (60.0 * ((b[m_g] - r[m_g]) / delta[m_g]) + 120.0) % 360.0
    hue[m_b] = (60.0 * ((r[m_b] - g[m_b]) / delta[m_b]) + 240.0) % 360.0

    if accent == 'red':
        target_hue, tol, min_sat, tint_rgb, is_gold = 355.0, 18.0, 0.42, [0.92, 0.10, 0.24], 0
    elif accent == 'gold':
        target_hue, tol, min_sat, tint_rgb, is_gold = 42.0, 22.0, 0.35, [0.96, 0.74, 0.26], 1
    else:
        parts = accent.split(',')
        target_hue, tol, min_sat = float(parts[0]), float(parts[1]), float(parts[2])
        tint_rgb = None
        is_gold = 0

    hdiff = np.abs(((hue - target_hue + 180.0) % 360.0) - 180.0)
    accent_strength = np.clip((sat - min_sat) / 0.25, 0, 1) * np.clip(1.0 - (hdiff / tol) ** 2, 0, 1)
else:
    accent_strength = None

lines = []
for j in range(rows):
    y0, y1 = j * cell, (j + 1) * cell
    line = []
    for i in range(cols):
        x0, x1 = i * cell, (i + 1) * cell
        if fg[y0:y1, x0:x1].mean() < 0.35:
            line.append(' ')
            continue
        v = float(norm[y0:y1, x0:x1].mean())
        lv = int(np.clip(round(1 + v * 8), 1, 9))
        line.append(str(lv))
        if accent_strength is not None:
            st = float(accent_strength[y0:y1, x0:x1].mean())
            if st > 0.22:
                if tint_rgb is None:
                    c_mean = rgb[y0:y1, x0:x1].mean(axis=(0, 1))
                    c_max = max(float(c_mean.max()), 1e-6)
                    tr = [round(float(c_mean[k] / c_max), 3) for k in range(3)]
                else:
                    tr = tint_rgb
                tints[f'{i},{j}'] = [tr[0], tr[1], tr[2], round(min(0.95, 0.45 + 0.55 * st), 2), is_gold]
    lines.append(''.join(line).rstrip())

open(out, 'w').write('\n'.join(lines) + '\n')
print(f'map: {cols}x{rows} -> {out}')
if accent:
    tints_out = out[:-8] + '.tints.json' if out.endswith('.map.txt') else out.rsplit('.', 1)[0] + '.tints.json'
    open(tints_out, 'w').write(json.dumps(tints, separators=(',', ':')))
    print(f'tints: {len(tints)} cells -> {tints_out}')
