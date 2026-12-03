# usage: [SQUARE=1 BG=#0B0C0E BRIGHT=#E7E5DF DIM=#6E6D68 SIZE=2000x800] render_map.py MAP.txt OUT_BASENAME [SCALE=0.5]  -> OUT_BASENAME.png + .svg
# Chars: '#' bright, '.' dim shading (sits dim_dy lower), '@' white big, 'r' red, 'q' dim red, '1'-'9' halftone levels.
# Optional MAP.tints.json (per-cell tints) and MAP.overlay.json circles.
# Render a character pixel map on the brand dot lattice (or square halftone lattice with SQUARE=1).
import json, sys, os
from PIL import Image, ImageDraw

def _hex_rgb(h):
    h = h.lstrip('#')
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))

L = {"px": 10.0, "py": 10.0, "dim_dy": 0, "r_big": 4.2, "r_dim": 1.9, "r_min": 0.9} if os.environ.get('SQUARE') else json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'assets', 'lattice.json')))
rows = open(sys.argv[1]).read().rstrip('\n').split('\n')
cols = max(map(len, rows)); P, Q = L['px'], L['py']
W, H = int((cols + 2) * P), int((len(rows) + 1) * Q)
bg_hex = os.environ.get('BG', '#161616')
bright_hex = os.environ.get('BRIGHT', '#f2f2f0')
dim_hex = os.environ.get('DIM', '#70706e')
BG_RGB, BRIGHT, DIM = _hex_rgb(bg_hex), _hex_rgb(bright_hex), _hex_rgb(dim_hex)
size_env = os.environ.get('SIZE', '').strip().lower()
if size_env and 'x' in size_env:
    tw, th = (int(v) for v in size_env.split('x', 1))
    s = min(tw / W, th / H)
    ox = (tw - W * s) / 2.0
    oy = (th - H * s) / 2.0
    im = Image.new('RGB', (tw, th), BG_RGB)
    svg_w, svg_h = tw, th
else:
    s = float(sys.argv[3]) if len(sys.argv) > 3 else 0.5
    ox, oy = 0.0, 0.0
    im = Image.new('RGB', (int(W * s), int(H * s)), BG_RGB)
    svg_w, svg_h = W, H
g = ImageDraw.Draw(im); svg = []
tints_path = os.environ.get('TINTS') or (sys.argv[1].rsplit('.', 1)[0] + '.tints.json')
if not os.path.exists(tints_path) and sys.argv[1].endswith('.map.txt'):
    tints_path = sys.argv[1][:-8] + '.tints.json'
tints = json.load(open(tints_path)) if os.path.exists(tints_path) else {}
r_min = L.get('r_min', L['r_dim'] * 0.45)
svg_s = s if size_env else 1.0
for j, row in enumerate(rows):
    for i, c in enumerate(row):
        if c not in '#.@rq123456789': continue
        is_lv = '1' <= c <= '9'
        x, y = (i + 1) * P, (j + 0.6) * Q + (0 if is_lv or c not in '.q' else L['dim_dy'])
        if is_lv:
            lv = int(c) / 9.0
            r = r_min + (L['r_big'] - r_min) * (lv ** 0.78)
            rgb = [int(DIM[k] + (BRIGHT[k] - DIM[k]) * (lv ** 0.85)) for k in range(3)]
            tn = tints.get(f'{i},{j}')
            if tn:
                t_scale = 85 + 160 * lv
                rgb = [int(rgb[k] + (tn[k] * t_scale - rgb[k]) * tn[3]) for k in range(3)]
            col = '#{:02x}{:02x}{:02x}'.format(*rgb)
        else:
            r = {'#': L['r_big'], '.': L['r_dim'], '@': L['r_big'] * 1.3, 'r': L['r_big'], 'q': L['r_dim']}[c]
            col = {'#': bright_hex, '.': dim_hex, '@': '#ffffff', 'r': '#dc143c', 'q': '#8c2b3a'}[c]
            tn = tints.get(f'{i},{j}')
            if tn:
                base = BRIGHT if c in '#@' else DIM
                t_scale = 245 if c in '#@' else 215
                rgb = [int(base[k] + (tn[k] * t_scale - base[k]) * tn[3]) for k in range(3)]
                col = '#{:02x}{:02x}{:02x}'.format(*rgb)
        px, py, pr = ox + x * s, oy + y * s, r * s
        g.ellipse([px - pr, py - pr, px + pr, py + pr], fill=col)
        sx, sy, sr = (ox + x * svg_s), (oy + y * svg_s), (r * svg_s)
        svg.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{sr:.2f}" fill="{col}"/>')
ov = sys.argv[1].rsplit('.', 1)[0] + '.overlay.json'
if os.path.exists(ov):
    for c in json.load(open(ov)):
        px, py, pr = ox + c['x'] * s, oy + c['y'] * s, c['r'] * s
        g.ellipse([px - pr, py - pr, px + pr, py + pr], fill=c['fill'])
        sx, sy, sr = ox + c['x'] * svg_s, oy + c['y'] * svg_s, c['r'] * svg_s
        svg.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{sr:.2f}" fill="{c["fill"]}"/>')
im = im.resize(im.size, Image.LANCZOS); im.save(sys.argv[2] + '.png')
open(sys.argv[2] + '.svg', 'w').write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {svg_w} {svg_h}" width="{svg_w}" height="{svg_h}"><rect width="100%" height="100%" fill="{bg_hex}"/>{"".join(svg)}</svg>')
