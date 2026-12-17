#!/usr/bin/env python3
"""One Image: A Friendly Robot Trying to Bake Bread.

A pure-stdlib Python 3 program that draws a single 1024x1024 picture of a
tiny, earnest kitchen robot -- dusted in flour, wearing a slightly askew
chef hat -- proudly holding a hilariously lopsided loaf of sourdough, and
writes it to /output/entry.png.

No network, no third-party libraries, no randomness except a fixed-seed
LCG, so two runs write byte-identical PNGs. The picture is drawn with a
small vector rasterizer (analytic row spans with fractional edge coverage)
and encoded by hand with zlib.

Run:  python3 main.py
"""
import math
import os
import struct
import zlib

W = H = 1024

# ---------------------------------------------------------------- canvas
buf = bytearray(W * H * 3)


def mix(c1, c2, t):
    """Blend two RGB colours; t=0 -> c1, t=1 -> c2."""
    return (round(c1[0] + (c2[0] - c1[0]) * t),
            round(c1[1] + (c2[1] - c1[1]) * t),
            round(c1[2] + (c2[2] - c1[2]) * t))


def _idx(x, y):
    return (y * W + x) * 3


def set_px(x, y, c):
    if 0 <= x < W and 0 <= y < H:
        i = _idx(x, y)
        buf[i] = c[0]
        buf[i + 1] = c[1]
        buf[i + 2] = c[2]


def blend_px(x, y, c, a):
    """Alpha-blend one pixel; a in 0..255."""
    if 0 <= x < W and 0 <= y < H and a > 0:
        i = _idx(x, y)
        if a >= 255:
            buf[i] = c[0]
            buf[i + 1] = c[1]
            buf[i + 2] = c[2]
        else:
            inv = 255 - a
            buf[i] = (c[0] * a + buf[i] * inv) // 255
            buf[i + 1] = (c[1] * a + buf[i + 1] * inv) // 255
            buf[i + 2] = (c[2] * a + buf[i + 2] * inv) // 255


def hspan(y, x0, x1, c):
    """Opaque horizontal span, integer bounds, clipped."""
    if y < 0 or y >= H:
        return
    a = max(0, int(math.ceil(x0)))
    b = min(W - 1, int(math.floor(x1)))
    if a > b:
        return
    i = _idx(a, y)
    n = b - a + 1
    buf[i:i + n * 3] = bytes(c) * n


def hspan_blend(y, x0, x1, c, a):
    """Alpha-blended horizontal span (used for small translucent shapes)."""
    if y < 0 or y >= H or a <= 0:
        return
    xa = max(0, int(math.ceil(x0)))
    xb = min(W - 1, int(math.floor(x1)))
    if a >= 255:
        hspan(y, x0, x1, c)
        return
    inv = 255 - a
    r, g, b = c
    for x in range(xa, xb + 1):
        i = _idx(x, y)
        buf[i] = (r * a + buf[i] * inv) // 255
        buf[i + 1] = (g * a + buf[i + 1] * inv) // 255
        buf[i + 2] = (b * a + buf[i + 2] * inv) // 255


def span_aa(y, x0, x1, c, a=255):
    """Horizontal span with fractional edge coverage (anti-aliased ends)."""
    if y < 0 or y >= H or x1 <= x0:
        return
    xl = math.floor(x0)
    xr = math.floor(x1)
    if xl == xr:
        blend_px(xl, y, c, int(a * (x1 - x0)))
        return
    # left edge pixel: coverage = 1 - frac(x0)
    blend_px(xl, y, c, int(a * (1.0 - (x0 - xl))))
    # right edge pixel: coverage = frac(x1)
    blend_px(xr, y, c, int(a * (x1 - xr)))
    if a >= 255:
        hspan(y, xl + 1, xr - 1, c)
    else:
        hspan_blend(y, xl + 1, xr - 1, c, a)


def fill_ellipse(cx, cy, rx, ry, c, a=255):
    """Filled ellipse with smooth edges."""
    if rx <= 0 or ry <= 0:
        return
    y0 = max(0, int(math.floor(cy - ry)))
    y1 = min(H - 1, int(math.ceil(cy + ry)))
    for y in range(y0, y1 + 1):
        dy = (y + 0.5 - cy) / ry
        if abs(dy) >= 1.0:
            continue
        hw = rx * math.sqrt(1.0 - dy * dy)
        span_aa(y, cx - hw, cx + hw, c, a)


def fill_circle(cx, cy, r, c, a=255):
    fill_ellipse(cx, cy, r, r, c, a)


def fill_rrect(x0, y0, x1, y1, r, c, a=255):
    """Filled rounded rectangle (analytic row spans)."""
    r = min(r, (x1 - x0) / 2.0, (y1 - y0) / 2.0)
    ya = max(0, int(math.floor(y0)))
    yb = min(H - 1, int(math.ceil(y1)))
    for y in range(ya, yb + 1):
        yc = y + 0.5
        inset = 0.0
        if yc < y0 + r:
            dy = (y0 + r) - yc
            inset = r - math.sqrt(max(0.0, r * r - dy * dy))
        elif yc > y1 - r:
            dy = yc - (y1 - r)
            inset = r - math.sqrt(max(0.0, r * r - dy * dy))
        span_aa(y, x0 + inset, x1 - inset, c, a)


def fill_poly(pts, c, a=255):
    """Filled polygon (scanline, even-odd via sorted intersections)."""
    if len(pts) < 3:
        return
    ys = [p[1] for p in pts]
    y0 = max(0, int(math.floor(min(ys))))
    y1 = min(H - 1, int(math.ceil(max(ys))))
    n = len(pts)
    for y in range(y0, y1 + 1):
        yc = y + 0.5
        xs = []
        for i in range(n):
            x1, y1p = pts[i]
            x2, y2p = pts[(i + 1) % n]
            if (y1p <= yc < y2p) or (y2p <= yc < y1p):
                t = (yc - y1p) / (y2p - y1p)
                xs.append(x1 + t * (x2 - x1))
        xs.sort()
        for k in range(0, len(xs) - 1, 2):
            span_aa(y, xs[k], xs[k + 1], c, a)


def poly_points(cx, cy, rx, ry, rot_deg, n, rmod=None):
    """Sampled ellipse polygon, optionally radius-modulated and rotated."""
    rot = math.radians(rot_deg)
    cr, sr = math.cos(rot), math.sin(rot)
    out = []
    for i in range(n):
        t = 2.0 * math.pi * i / n
        m = rmod(t) if rmod else 1.0
        x = rx * math.cos(t) * m
        y = ry * math.sin(t) * m
        out.append((cx + x * cr - y * sr, cy + x * sr + y * cr))
    return out


def thick_line(x0, y0, x1, y1, w, c, a=255):
    """Round-capped thick line segment (capsule)."""
    dx, dy = x1 - x0, y1 - y0
    ln = math.hypot(dx, dy)
    if ln < 1e-6:
        fill_circle(x0, y0, w / 2.0, c, a)
        return
    nx, ny = -dy / ln * w / 2.0, dx / ln * w / 2.0
    fill_poly([(x0 + nx, y0 + ny), (x1 + nx, y1 + ny),
               (x1 - nx, y1 - ny), (x0 - nx, y0 - ny)], c, a)
    fill_circle(x0, y0, w / 2.0, c, a)
    fill_circle(x1, y1, w / 2.0, c, a)


def polyline(points, w, c, a=255):
    for i in range(len(points) - 1):
        thick_line(points[i][0], points[i][1],
                   points[i + 1][0], points[i + 1][1], w, c, a)


# ------------------------------------------------------- deterministic RNG
class RNG:
    def __init__(self, seed):
        self.s = seed & 0xFFFFFFFF

    def next(self):
        self.s = (1664525 * self.s + 1013904223) & 0xFFFFFFFF
        return self.s / 4294967296.0

    def uniform(self, a, b):
        return a + (b - a) * self.next()


# ------------------------------------------------------------- stroke font
# Letters as polylines on a 5-wide x 7-tall grid (y down). Clean geometric
# hand-lettering, drawn with round-capped strokes.
GLYPHS = {
    "A": [[(0, 6), (2, 0), (4, 6)], [(1, 4), (3, 4)]],
    "B": [[(0, 0), (0, 6)], [(0, 0), (3, 0), (4, 1), (4, 2), (3, 3), (0, 3)],
          [(0, 3), (3, 3), (4, 4), (4, 5), (3, 6), (0, 6)]],
    "D": [[(0, 0), (0, 6)], [(0, 0), (3, 0), (4, 1), (4, 5), (3, 6), (0, 6)]],
    "E": [[(0, 0), (0, 6)], [(0, 0), (4, 0)], [(0, 3), (3, 3)], [(0, 6), (4, 6)]],
    "F": [[(0, 0), (0, 6)], [(0, 0), (4, 0)], [(0, 3), (3, 3)]],
    "I": [[(2, 0), (2, 6)], [(0, 0), (4, 0)], [(0, 6), (4, 6)]],
    "K": [[(0, 0), (0, 6)], [(4, 0), (0, 3), (4, 6)]],
    "L": [[(0, 0), (0, 6)], [(0, 6), (4, 6)]],
    "M": [[(0, 6), (0, 0), (2, 3), (4, 0), (4, 6)]],
    "S": [[(4, 1), (3, 0), (1, 0), (0, 1), (0, 2), (1, 3), (3, 3),
           (4, 4), (4, 5), (3, 6), (1, 6), (0, 5)]],
    "T": [[(0, 0), (4, 0)], [(2, 0), (2, 6)]],
    "Y": [[(0, 0), (2, 3), (4, 0)], [(2, 3), (2, 6)]],
    "!": [[(2, 0), (2, 4)], [(2, 5.2), (2, 6)]],
    " ": [],
}


def draw_text(cx, y, text, scale, stroke, color):
    """Draw one centred line of stroke-font text; returns its width."""
    unit = 6.0 * scale  # advance per character
    width = len(text) * unit - scale
    x = cx - width / 2.0
    for ch in text:
        for stroke_pts in GLYPHS.get(ch, []):
            pts = [(x + px * scale, y + py * scale) for (px, py) in stroke_pts]
            polyline(pts, stroke, color)
        x += unit
    return width


# -------------------------------------------------------------- PNG writer
def png_bytes():
    raw = bytearray()
    for y in range(H):
        raw.append(0)  # filter: None
        raw += buf[y * W * 3:(y + 1) * W * 3]
    comp = zlib.compress(bytes(raw), 9)

    def chunk(typ, data):
        out = struct.pack(">I", len(data)) + typ + data
        return out + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", comp) + chunk(b"IEND", b""))

# ------------------------------------------------------------------ scene
# Palette: warm butter-cream kitchen, golden sourdough, mint/teal robot.
CREAM = (255, 253, 244)
CREAM_DK = (232, 214, 180)
TEAL = (110, 190, 175)
TEAL_DK = (58, 122, 110)
SAGE = (168, 198, 134)
SAGE_LT = (190, 214, 158)
BROWN = (122, 74, 33)
CRUST_DK = (122, 62, 20)
CRUST = (185, 106, 36)
CRUST_LT = (217, 142, 58)
CRUST_HI = (239, 180, 92)


def background(rng):
    # Warm vertical gradient wall.
    top = (255, 243, 214)
    bot = (255, 224, 178)
    for y in range(0, 800):
        t = y / 800.0
        hspan(y, 0, W - 1, mix(top, bot, t))
    # Soft sun glow, upper left: pre-blended rings over the gradient.
    # Largest ring faintest, smallest strongest: no hard disc edge.
    glow = (255, 232, 160)
    for i in range(24):
        r = 440 - i * 18
        a = 0.005 + i * 0.005
        base = mix(top, bot, 180 / 800.0)
        fill_ellipse(300, 180, r, r, mix(base, glow, a))
    # Wooden counter.
    wtop = (216, 160, 91)
    wbot = (183, 124, 62)
    for y in range(800, H):
        t = (y - 800) / 224.0
        hspan(y, 0, W - 1, mix(wtop, wbot, t))
    hspan(800, 0, W - 1, (235, 185, 115))
    hspan(801, 0, W - 1, (235, 185, 115))
    hspan(902, 0, W - 1, (165, 110, 55))
    hspan(903, 0, W - 1, (165, 110, 55))


def rolling_pin():
    # Lying on the counter, left side.
    thick_line(95, 898, 285, 866, 34, (201, 143, 78))
    thick_line(88, 900, 100, 897, 18, (170, 115, 55))
    thick_line(282, 867, 296, 864, 18, (170, 115, 55))
    thick_line(100, 889, 280, 859, 8, (226, 175, 110))


def mixing_bowl():
    # Teal bowl with a wooden spoon, right side.
    pts = []
    for i in range(33):
        t = math.pi * i / 32.0  # lower half arc
        pts.append((855 + 95 * math.cos(t), 852 + 55 * math.sin(t)))
    fill_poly(pts, (127, 191, 176))
    fill_ellipse(855, 852, 95, 16, (165, 214, 200))
    fill_ellipse(855, 852, 78, 11, (90, 150, 135))
    thick_line(895, 838, 958, 758, 14, (190, 140, 80))
    fill_circle(962, 748, 19, (205, 155, 95))


def robot_shadow():
    # Soft shadow on the counter, pre-blended with the wood tone.
    wood = (199, 141, 76)
    sh = (120, 80, 40)
    for (rx, ry, a) in ((215, 26, 0.26), (175, 20, 0.20), (130, 14, 0.14)):
        fill_ellipse(512, 906, rx, ry, mix(wood, sh, a))


def steam():
    # Two smooth wisps rising from the loaf's sides (clear of the face).
    # One opaque near-white polyline each: joints blend seamlessly.
    for x0, drift in ((345, -14), (682, 14)):
        pts = []
        for i in range(13):
            t = i / 12.0
            pts.append((x0 + drift * t + 8 * math.sin(t * 5.0),
                        625 - t * 125))
        polyline(pts, 8, (255, 248, 235))


def sparkle(cx, cy, s, color=(255, 214, 90)):
    pts = [(cx, cy - s), (cx + s * 0.22, cy - s * 0.22), (cx + s, cy),
           (cx + s * 0.22, cy + s * 0.22), (cx, cy + s),
           (cx - s * 0.22, cy + s * 0.22), (cx - s, cy),
           (cx - s * 0.22, cy - s * 0.22)]
    fill_poly(pts, color)


def loaf():
    """The hilariously lopsided sourdough, held at chest height."""
    cx, cy = 512, 640

    def bump(t, c, w, a):
        d = (t - c + math.pi) % (2 * math.pi) - math.pi
        return a * math.exp(-(d * d) / (2 * w * w))

    def rmod(t):
        # One side sags and bulges (lower right), the other flattens,
        # and the top is lumpy: unmistakably lopsided, never a plain oval.
        return (1.0 + 0.30 * bump(t, 0.5, 0.5, 1.0)
                - 0.16 * bump(t, 2.8, 0.6, 1.0)
                + 0.10 * bump(t, 4.7, 0.4, 1.0)
                + 0.06 * math.sin(2 * t + 1.0))

    def droop(pts):
        # Extra sag on the right end.
        out = []
        for (x, y) in pts:
            dx = x - cx
            sag = 55.0 * max(0.0, math.sin((dx / 190.0) * 1.2)) if dx > 0 else 0.0
            out.append((x, y + sag * max(0.0, (y - cy) / 108.0 + 0.4)))
        return out

    base = poly_points(cx, cy, 178, 108, -20, 72, rmod)
    base = droop(base)

    def scaled(pts, s, ox, oy):
        # Scale about a point up-left of centre: the pale dome sits high,
        # the dark crust rim grows thick toward the sagging bottom.
        return [(ox + (x - ox) * s, oy + (y - oy) * s) for (x, y) in pts]

    # Smooth radial crust gradient: many thin layers, dark rim to pale dome.
    fill_poly(base, CRUST_DK)
    for s in (0.92, 0.83, 0.74, 0.65, 0.56, 0.47):
        t = (0.92 - s) / 0.45
        fill_poly(scaled(base, s, cx - 25, cy - 30),
                  mix(CRUST, CRUST_HI, t))
    # Flour dust patch on the top-left of the loaf.
    fill_ellipse(440, 568, 50, 16, (255, 250, 235), 150)
    fill_ellipse(468, 562, 28, 9, (255, 250, 235), 130)
    # Three proud score slashes across the crust's dome.
    for (x0, y0, x1, y1) in ((398, 588, 482, 556), (418, 618, 502, 588),
                             (442, 646, 526, 618)):
        thick_line(x0, y0, x1, y1, 10, CRUST_DK)
        thick_line(x0 + 3, y0 - 5, x1 + 3, y1 - 5, 4, (246, 200, 126))
    # A small crack near the sagging end.
    polyline([(640, 700), (655, 716), (648, 732)], 6, CRUST_DK)
    # Crumbs escaping the loaf.
    for (x, y, r) in ((636, 762, 6), (658, 788, 5), (612, 800, 4)):
        fill_circle(x, y, r, (160, 95, 30))


def arms():
    # Raised arms reaching from the shoulders to the loaf's sides.
    thick_line(445, 615, 348, 652, 30, CREAM)
    thick_line(579, 615, 676, 652, 30, CREAM)
    # Teal cuffs near the hands.
    thick_line(382, 642, 348, 652, 34, TEAL)
    thick_line(642, 642, 676, 652, 34, TEAL)


def hands():
    # Mitten hands gripping the loaf's sides, drawn over its edge,
    # with a soft outline so they read as hands, not spots on the loaf.
    for (hx, hy) in ((340, 640), (684, 640)):
        fill_circle(hx, hy, 27, CREAM_DK)
        fill_circle(hx, hy, 24, CREAM)


def body(rng):
    # Feet.
    fill_ellipse(455, 882, 42, 18, TEAL_DK)
    fill_ellipse(569, 882, 42, 18, TEAL_DK)
    fill_ellipse(455, 876, 42, 14, TEAL)
    fill_ellipse(569, 876, 42, 14, TEAL)
    # Torso with a soft outline.
    fill_rrect(411, 556, 613, 864, 58, CREAM_DK)
    fill_rrect(415, 560, 609, 860, 55, CREAM)
    # Sage apron, visible above and below the loaf.
    apron = [(448, 592), (576, 592), (592, 838), (432, 838)]
    fill_poly(apron, SAGE)
    # Apron straps.
    thick_line(462, 592, 478, 556, 12, SAGE)
    thick_line(562, 592, 546, 556, 12, SAGE)
    # Two buttons below the loaf.
    fill_circle(482, 812, 8, (255, 250, 238))
    fill_circle(542, 812, 8, (255, 250, 238))
    fill_circle(482, 812, 3, (150, 170, 120))
    fill_circle(542, 812, 3, (150, 170, 120))
    # Flour speckles on the apron.
    for _ in range(14):
        x = rng.uniform(440, 585)
        y = rng.uniform(600, 835)
        fill_circle(x, y, rng.uniform(1.5, 3.5), (255, 255, 255), 200)


def head(rng):
    # Ears.
    fill_circle(388, 430, 22, TEAL)
    fill_circle(636, 430, 22, TEAL)
    fill_circle(388, 430, 12, (165, 214, 200))
    fill_circle(636, 430, 12, (165, 214, 200))
    # Antenna with a sunny ball, peeking out left of the hat.
    thick_line(452, 318, 420, 256, 7, (150, 160, 165))
    fill_circle(418, 248, 14, (255, 209, 102))
    fill_circle(414, 244, 5, (255, 235, 180))
    # Head dome with soft outline.
    fill_circle(512, 425, 132, CREAM_DK)
    fill_circle(512, 425, 128, CREAM)
    # Chef hat: three puffs, slightly askew, plus a band.
    fill_circle(452, 318, 42, (255, 255, 255))
    fill_circle(512, 298, 52, (255, 255, 255))
    fill_circle(572, 314, 42, (255, 255, 255))
    fill_rrect(430, 322, 594, 354, 14, (255, 255, 255))
    fill_rrect(430, 342, 594, 354, 10, (228, 226, 220))
    # Flour specks on the hat.
    for _ in range(10):
        x = rng.uniform(440, 585)
        y = rng.uniform(268, 330)
        fill_circle(x, y, rng.uniform(1.5, 3.0), (240, 240, 235), 220)


def face(rng):
    # Big glossy eyes, gazing down proudly at the loaf.
    for (ex, px) in ((462, 460), (562, 560)):
        fill_ellipse(ex, 425, 30, 38, (255, 255, 255))
        fill_circle(px, 436, 15, (40, 42, 48))
        fill_circle(px - 5, 429, 6, (255, 255, 255))
        fill_circle(px + 6, 442, 3, (255, 255, 255))
    # Raised happy eyebrows.
    polyline([(430, 374), (462, 362), (492, 370)], 7, (90, 80, 70))
    polyline([(532, 370), (562, 362), (594, 374)], 7, (90, 80, 70))
    # Open proud smile with tongue.
    smile = []
    for i in range(25):
        t = math.pi * i / 24.0
        smile.append((512 + 34 * math.cos(t), 492 + 22 * math.sin(t)))
    fill_poly(smile, (122, 62, 48))
    tongue = []
    for i in range(17):
        t = math.pi * i / 16.0
        tongue.append((512 + 20 * math.cos(t), 503 + 11 * math.sin(t)))
    fill_poly(tongue, (240, 120, 130))
    # Rosy cheeks.
    fill_ellipse(428, 478, 22, 14, (255, 170, 165), 150)
    fill_ellipse(596, 478, 22, 14, (255, 170, 165), 150)
    # Flour smudge on the left cheek + specks on the face.
    fill_ellipse(446, 452, 12, 7, (255, 255, 255), 190)
    for _ in range(8):
        x = rng.uniform(400, 625)
        y = rng.uniform(330, 540)
        fill_circle(x, y, rng.uniform(1.5, 3.0), (255, 255, 255), 200)


def flour_puffs(rng):
    # Soft flour motes drifting in the warm kitchen air.
    for _ in range(9):
        x = rng.uniform(90, 950)
        y = rng.uniform(60, 700)
        r = rng.uniform(6, 16)
        fill_circle(x, y, r, (255, 255, 255), int(rng.uniform(50, 110)))


def speech_bubble():
    # "I BAKED IT MYSELF!" — the robot's proud boast, top right.
    fill_rrect(656, 60, 972, 200, 28, (230, 200, 160))
    fill_rrect(660, 64, 968, 196, 26, (255, 255, 255))
    fill_poly([(722, 192), (770, 192), (648, 288)], (255, 255, 255))
    thick_line(722, 192, 648, 288, 3, (230, 200, 160))
    thick_line(770, 192, 648, 288, 3, (230, 200, 160))
    draw_text(814, 92, "I BAKED IT", 4.2, 5, BROWN)
    draw_text(814, 140, "MYSELF!", 4.2, 5, BROWN)


def main():
    rng = RNG(20261217)
    background(rng)
    rolling_pin()
    mixing_bowl()
    robot_shadow()
    arms()
    body(rng)
    head(rng)
    face(rng)
    steam()
    loaf()
    hands()
    flour_puffs(rng)
    sparkle(330, 480, 16)
    sparkle(702, 500, 13)
    sparkle(690, 780, 11)
    speech_bubble()
    data = png_bytes()
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output"
    try:
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, "entry.png")
        with open(path, "wb") as f:
            f.write(data)
    except OSError:
        os.makedirs("output", exist_ok=True)
        path = os.path.join("output", "entry.png")
        with open(path, "wb") as f:
            f.write(data)
    print("wrote %s (%d bytes)" % (path, len(data)))


if __name__ == "__main__":
    main()
