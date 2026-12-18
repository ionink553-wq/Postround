"""
make_map_art.py - draws our own simple map pictures for the match cards and the match page.

Every picture is drawn from shapes and colour gradients in this file (no screenshots, no game
art), as a mood picture of the kind of place each map is: a desert town, an Italian village,
a power plant and so on.

Run it with:   py -3.12 scripts\\make_map_art.py  [output folder]
It writes two pictures per map into the folder (default: assets\\map_images).
Copy them into the "map_images" folder in the app's data folder to use them:
  <map>.png         312 x 140, for the picture on the left of each match card
  <map>_banner.png  2048 x 256, for the banner at the top of the match page
Needs Pillow (py -3.12 -m pip install pillow).
"""

import math
import os
import random
import sys

from PIL import Image, ImageChops, ImageDraw, ImageFilter

CARD = (312, 140)      # twice the card banner (156 x 70) so it stays sharp
BANNER = (2048, 256)   # about the shape of the match page banner (full width x 128)


# ------------------------------------------------------------------ colours
def rgb(c):
    if isinstance(c, tuple):
        return c[:3]
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def mix(a, b, t):
    a, b = rgb(a), rgb(b)
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


# ------------------------------------------------------------------ drawing helper
class Art:
    """A picture drawn in units where the height is 1 and the width is self.A.
    Drawn bigger (ss times) and shrunk at the end, for smooth edges."""

    def __init__(self, size, ss=3):
        self.W, self.H = size
        self.ss = ss
        self.A = self.W / self.H
        self.k = self.H * ss
        self.img = Image.new("RGBA", (self.W * ss, self.H * ss), (0, 0, 0, 255))
        self.d = ImageDraw.Draw(self.img)

    def px(self, v):
        return v * self.k

    def pts(self, pts):
        return [(x * self.k, y * self.k) for x, y in pts]

    def poly(self, pts, col, d=None):
        (d or self.d).polygon(self.pts(pts), fill=rgb(col) if d is None else col)

    def rect(self, x0, y0, x1, y1, col, d=None):
        if x1 < x0:
            x0, x1 = x1, x0
        (d or self.d).rectangle((x0 * self.k, y0 * self.k, x1 * self.k, y1 * self.k),
                                fill=rgb(col) if d is None else col)

    def ell(self, cx, cy, rx, ry, col, d=None):
        (d or self.d).ellipse(((cx - rx) * self.k, (cy - ry) * self.k,
                               (cx + rx) * self.k, (cy + ry) * self.k),
                              fill=rgb(col) if d is None else col)

    def line(self, pts, col, w, d=None):
        (d or self.d).line(self.pts(pts), fill=rgb(col) if d is None else col,
                           width=max(1, round(w * self.k)), joint="curve")

    # gradients and light
    def vgrad(self, stops, y0=0.0, y1=1.0):
        """Vertical gradient over the band y0..y1. stops: [(pos 0..1, colour), ...]"""
        h = max(2, int((y1 - y0) * self.k))
        strip = Image.new("RGB", (1, h))
        for i in range(h):
            t = i / (h - 1)
            for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
                if p0 <= t <= p1:
                    strip.putpixel((0, i), mix(c0, c1, (t - p0) / max(1e-6, p1 - p0)))
                    break
        self.img.paste(strip.resize((self.img.width, h)), (0, int(y0 * self.k)))

    def layer(self):
        lay = Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        return lay, ImageDraw.Draw(lay)

    def put(self, lay, blur=0.0):
        if blur:
            small = lay.resize((lay.width // 4, lay.height // 4), Image.BILINEAR)
            small = small.filter(ImageFilter.GaussianBlur(blur * self.k / 4))
            lay = small.resize(lay.size, Image.BILINEAR)
        self.img.alpha_composite(lay)

    def glow(self, cx, cy, r, col, strength=1.0):
        """Soft light added on top (screen blend)."""
        f = 8
        small = Image.new("RGB", (self.img.width // f, self.img.height // f), (0, 0, 0))
        dd = ImageDraw.Draw(small)
        c = tuple(int(v * strength) for v in rgb(col))
        k = self.k / f
        dd.ellipse(((cx - r) * k, (cy - r) * k, (cx + r) * k, (cy + r) * k), fill=c)
        small = small.filter(ImageFilter.GaussianBlur(r * k * 0.6))
        big = small.resize(self.img.size, Image.BILINEAR)
        out = ImageChops.screen(self.img.convert("RGB"), big)
        self.img = out.convert("RGBA")
        self.d = ImageDraw.Draw(self.img)

    def haze(self, y0, y1, col, a0, a1):
        """A band that fades from alpha a0 at y0 to a1 at y1 (0..255)."""
        h = max(2, int((y1 - y0) * self.k))
        a = Image.linear_gradient("L").resize((1, h)).point(
            lambda v: int(a0 + (a1 - a0) * v / 255)).resize((self.img.width, h))
        band = Image.new("RGBA", (self.img.width, h), rgb(col) + (0,))
        band.putalpha(a)
        lay = Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        lay.paste(band, (0, int(y0 * self.k)))
        self.img.alpha_composite(lay)

    def finish(self, card=False):
        out = self.img.convert("RGB").resize((self.W, self.H), Image.LANCZOS)
        # a little grain so the flat colours don't band
        noise = Image.effect_noise((self.W, self.H), 10).convert("RGB")
        out = Image.blend(out, ImageChops.overlay(out, noise), 0.06)
        if card:  # darker towards the bottom, where the card writes the map name
            mask = Image.new("L", out.size, 0)
            mask.putdata([int(150 * max(0.0, (y / self.H - 0.45) / 0.55))
                          for y in range(self.H) for _ in range(self.W)])
            out = Image.composite(Image.new("RGB", out.size, "#000000"), out, mask)
        return out


def xs(art, step, jitter, rng, start=-0.3):
    """x positions across the whole width."""
    x = start + rng.uniform(0, step)
    while x < art.A + 0.3:
        yield x
        x += step * rng.uniform(1 - jitter, 1 + jitter)


def hero_x(art):
    """Where the main subject goes: right of centre, clear of the writing on the left."""
    return art.A * (0.66 if art.A > 4 else 0.62)


# small shared shapes
def arch_door(a, x, base, w, h, col):
    a.rect(x, base - h + w / 2, x + w, base, col)
    a.ell(x + w / 2, base - h + w / 2, w / 2, w / 2, col)


def palm(a, x, base, h, trunk, leaf, lean=0.08, rng=None):
    rng = rng or random.Random(1)
    top = (x + lean, base - h)
    n = 8
    pts = [(x + lean * (i / n) ** 2, base - h * i / n) for i in range(n + 1)]
    a.line(pts, trunk, 0.018 * h / 0.4)
    for ang in (-160, -130, -100, -70, -40, -15, 15, 200):
        ang = math.radians(ang + rng.uniform(-8, 8))
        L = h * rng.uniform(0.35, 0.48)
        tip = (top[0] + math.cos(ang) * L, top[1] + math.sin(ang) * L * 0.55 + L * 0.25)
        mid = ((top[0] + tip[0]) / 2, (top[1] + tip[1]) / 2 - L * 0.12)
        nx, ny = -(tip[1] - top[1]), tip[0] - top[0]
        nl = math.hypot(nx, ny) or 1
        wd = L * 0.09
        a.poly([top, (mid[0] + nx / nl * wd, mid[1] + ny / nl * wd), tip,
                (mid[0] - nx / nl * wd, mid[1] - ny / nl * wd)], leaf)


def cypress(a, x, base, h, col):
    w = h * 0.16
    pts = []
    for i in range(13):
        t = i / 12
        ang = math.pi * t
        pts.append((x + math.sin(ang) * w * (1 - 0.3 * t), base - h * (1 - math.cos(ang)) / 2 ))
    left = [(2 * x - px, py) for px, py in reversed(pts)]
    a.poly(pts + left, col)


def tree(a, x, base, h, col, dark, rng):
    a.rect(x - h * 0.03, base - h * 0.4, x + h * 0.03, base, dark)
    for _ in range(6):
        a.ell(x + rng.uniform(-0.18, 0.18) * h, base - h * rng.uniform(0.55, 0.8),
              h * rng.uniform(0.18, 0.26), h * rng.uniform(0.16, 0.22), dark)
    for _ in range(6):
        a.ell(x + rng.uniform(-0.16, 0.14) * h, base - h * rng.uniform(0.62, 0.86),
              h * rng.uniform(0.14, 0.2), h * rng.uniform(0.12, 0.17), col)


def hills(a, base, amp, col, rng, waves=3, top=None):
    pts = [(-0.1, 1.1)]
    ph = [rng.uniform(0, 6.28) for _ in range(waves)]
    fr = [rng.uniform(0.6, 1.4) * (i + 1) for i in range(waves)]
    n = int(a.A * 40) + 2
    for i in range(n + 1):
        x = -0.1 + (a.A + 0.2) * i / n
        y = base - amp * sum(math.sin(x * fr[j] + ph[j]) / (j + 1) for j in range(waves)) / 1.6
        pts.append((x, y))
    pts.append((a.A + 0.1, 1.1))
    a.poly(pts, col)


# ------------------------------------------------------------------ the maps
def dust2(a, rng):
    """Sun-bleached desert town at midday."""
    sky_haze = "#f1dcb0"
    a.vgrad([(0, "#5d9bc9"), (0.55, "#a9cbe0"), (0.78, sky_haze), (1, sky_haze)])
    hx = hero_x(a)
    a.glow(hx + 0.55, 0.12, 0.25, "#fff6dc", 0.9)
    hills(a, 0.66, 0.05, mix("#d9b27a", sky_haze, 0.55), rng)
    hills(a, 0.72, 0.04, mix("#d4a86c", sky_haze, 0.35), rng)
    base = 0.84
    for x in xs(a, 0.42, 0.4, rng):
        w, h = rng.uniform(0.28, 0.5), rng.uniform(0.2, 0.36)
        if abs(x + w / 2 - hx) < 0.45:
            continue
        wall = mix(rng.choice(["#d8b47c", "#cfa56b", "#e0c08e"]), sky_haze, 0.2)
        a.rect(x, base - h, x + w, base, wall)
        a.rect(x + w, base - h + 0.02, x + w + 0.06, base, mix(wall, "#6e4a2a", 0.3))
        a.rect(x - 0.01, base - h - 0.015, x + w + 0.01, base - h + 0.01, mix(wall, "#ffffff", 0.2))
        if rng.random() < 0.6:
            arch_door(a, x + w * 0.2, base, w * 0.18, h * 0.55, mix(wall, "#3b2a1c", 0.6))
        for wx in (0.55, 0.75):
            if rng.random() < 0.7:
                a.rect(x + w * wx, base - h * 0.75, x + w * wx + 0.035, base - h * 0.62,
                       mix(wall, "#3b2a1c", 0.55))
    # hero: big gate house with a blue wooden door and a small dome
    w, h = 0.62, 0.5
    x0 = hx - w / 2
    wall = "#e3c38f"
    a.rect(x0, base - h, x0 + w, base, wall)
    a.rect(x0 + w, base - h + 0.03, x0 + w + 0.09, base, "#b88d58")
    a.ell(x0 + w * 0.72, base - h, 0.12, 0.1, "#ead1a4")
    a.rect(x0 - 0.015, base - h - 0.02, x0 + w + 0.015, base - h + 0.012, "#f1dbb2")
    arch_door(a, x0 + w * 0.32, base, w * 0.36, h * 0.72, "#5b4128")
    arch_door(a, x0 + w * 0.345, base, w * 0.31, h * 0.66, "#3f7f9c")
    a.rect(x0 + w * 0.497, base - h * 0.5, x0 + w * 0.503, base, "#2b5568")
    # palms
    for px, ph in ((hx - 0.55, 0.55), (hx + 0.62, 0.48), (hx - 1.6, 0.5), (hx + 1.7, 0.52)):
        palm(a, px, base + 0.02, ph, "#7a5534", "#5f7d3a", lean=0.06, rng=rng)
    # ground and crates
    a.vgrad([(0, "#e6c690"), (1, "#c79e64")], base, 1.0)
    a.poly([(x0 + w + 0.09, base), (x0 + w + 0.3, base + 0.05), (x0 + w + 0.2, base + 0.05),
            (x0 + w, base)], "#c39a62")
    for cx, s in ((hx + 0.38, 0.13), (hx + 0.5, 0.1), (hx - 1.1, 0.12)):
        y = 0.97
        a.rect(cx, y - s, cx + s, y, "#9a6b3c")
        a.rect(cx + s * 0.08, y - s * 0.92, cx + s * 0.92, y - s * 0.08, "#b07c46")
        a.line([(cx + s * 0.1, y - s * 0.1), (cx + s * 0.9, y - s * 0.9)], "#8a5d32", s * 0.12)
    a.haze(0.55, 0.85, sky_haze, 0, 40)


def mirage(a, rng):
    """Golden-hour market town with domes and arcades."""
    a.vgrad([(0, "#2f2556"), (0.35, "#8a3f62"), (0.62, "#ee8a4c"), (0.8, "#ffd08a"),
             (1, "#ffd08a")])
    hx = hero_x(a)
    a.ell(hx + 0.35, 0.6, 0.12, 0.12, "#ffe7b0")
    a.glow(hx + 0.35, 0.6, 0.35, "#ffb35c", 1.0)
    far = "#7b3f58"
    base_far = 0.74
    for x in xs(a, 0.3, 0.5, rng):
        w, h = rng.uniform(0.15, 0.32), rng.uniform(0.08, 0.2)
        a.rect(x, base_far - h, x + w, 1, far)
        if rng.random() < 0.4:
            a.ell(x + w / 2, base_far - h, w * 0.35, w * 0.35, far)
        if rng.random() < 0.15:
            a.rect(x + w * 0.4, base_far - h - 0.22, x + w * 0.5, base_far, far)
    # arcade wall across the width
    base = 0.86
    wall = "#a8553d"
    a.rect(-0.1, base - 0.24, a.A + 0.1, base, wall)
    a.rect(-0.1, base - 0.26, a.A + 0.1, base - 0.235, "#c56f4b")
    x = -0.05
    while x < a.A:
        arch_door(a, x, base, 0.09, 0.17, "#4a2233")
        x += 0.14
    # hero: palace with a big dome and a slim tower
    dw = 0.34
    a.rect(hx - 0.32, base - 0.42, hx + 0.32, base, "#c0683f")
    a.rect(hx - 0.34, base - 0.44, hx + 0.34, base - 0.415, "#d9875a")
    a.ell(hx, base - 0.44, dw / 2, 0.2, "#d98a52")
    a.ell(hx - 0.04, base - 0.48, dw / 2 * 0.55, 0.13, "#ea9f63")
    a.poly([(hx - 0.012, base - 0.63), (hx + 0.012, base - 0.63), (hx, base - 0.72)], "#f0c27a")
    for i in range(4):
        arch_door(a, hx - 0.26 + i * 0.14, base, 0.1, 0.26, "#3c1d2c")
    tx = hx - 0.55
    a.rect(tx - 0.035, base - 0.78, tx + 0.035, base, "#b25f3b")
    a.rect(tx - 0.05, base - 0.62, tx + 0.05, base - 0.595, "#d9875a")
    a.ell(tx, base - 0.78, 0.035, 0.05, "#d98a52")
    a.poly([(tx - 0.006, base - 0.82), (tx + 0.006, base - 0.82), (tx, base - 0.88)], "#f0c27a")
    # market awnings in front
    a.vgrad([(0, "#6a3040"), (1, "#3a1a2a")], base, 1.0)
    cols = [("#e8b04a", "#f6e2b0"), ("#3f8f8a", "#e8e0c8"), ("#c8473c", "#f2d8b8")]
    for i, x in enumerate(xs(a, 0.55, 0.3, rng)):
        c1, c2 = cols[i % 3]
        w = 0.3
        for j in range(6):
            a.poly([(x + w * j / 6, base + 0.02), (x + w * (j + 1) / 6, base + 0.02),
                    (x + w * (j + 1) / 6 + 0.03, base + 0.09), (x + w * j / 6 + 0.03, base + 0.09)],
                   c1 if j % 2 else c2)
    for px in (hx + 0.85, hx - 1.3, hx + 2.2, hx - 2.6):
        palm(a, px, 1.02, 0.6, "#2c1422", "#2c1422", lean=0.07, rng=rng)


def inferno(a, rng):
    """Italian hill village on a warm afternoon."""
    sky = "#f5cf9c"
    a.vgrad([(0, "#7fb0d6"), (0.6, "#cfe0e4"), (0.85, sky), (1, sky)])
    hx = hero_x(a)
    a.glow(hx - 0.7, 0.35, 0.3, "#fff0cf", 0.7)
    hills(a, 0.6, 0.08, mix("#8a9a5a", sky, 0.55), rng)
    for x in xs(a, 0.35, 0.5, rng):
        cypress(a, x, 0.64 + rng.uniform(-0.02, 0.03), rng.uniform(0.14, 0.22),
                mix("#4d6b3a", sky, 0.45))
    hills(a, 0.7, 0.04, mix("#7a8a48", sky, 0.3), rng)
    base = 0.86
    walls = ["#ecd3a4", "#e3b07c", "#efc59a", "#d99c6a", "#f1dfbd"]
    roof = "#b4532f"
    tower_w = 0.16
    for x in xs(a, 0.34, 0.25, rng):
        w, h = rng.uniform(0.3, 0.42), rng.uniform(0.3, 0.46)
        if abs(x + w / 2 - hx) < tower_w:
            continue
        wall = rng.choice(walls)
        a.rect(x, base - h, x + w, base, wall)
        a.poly([(x - 0.02, base - h), (x + w / 2, base - h - 0.07), (x + w + 0.02, base - h)], roof)
        a.rect(x - 0.02, base - h - 0.004, x + w + 0.02, base - h + 0.012, "#8e3d22")
        for row in (0.3, 0.62):
            for col in (0.2, 0.62):
                if rng.random() < 0.8:
                    wx, wy = x + w * col, base - h + h * row
                    a.rect(wx, wy, wx + 0.05, wy + 0.08, "#4a3326")
                    a.rect(wx - 0.022, wy, wx, wy + 0.08, "#4f7a4a")
                    a.rect(wx + 0.05, wy, wx + 0.072, wy + 0.08, "#4f7a4a")
        if rng.random() < 0.4:
            bx = x + w * 0.15
            a.rect(bx, base - h * 0.36, bx + w * 0.5, base - h * 0.34, "#5a4030")
            for k in range(5):
                a.ell(bx + w * 0.07 + k * w * 0.09, base - h * 0.37, 0.016, 0.014, "#c8433a")
    # bell tower
    tx = hx - tower_w / 2
    th = 0.76
    a.rect(tx, base - th, tx + tower_w, base, "#e2bb86")
    a.rect(tx + tower_w, base - th + 0.02, tx + tower_w + 0.035, base, "#b88a5a")
    a.poly([(tx - 0.015, base - th), (tx + tower_w / 2, base - th - 0.16),
            (tx + tower_w + 0.05, base - th)], roof)
    a.rect(tx - 0.015, base - th - 0.004, tx + tower_w + 0.05, base - th + 0.015, "#8e3d22")
    for i in range(2):
        arch_door(a, tx + 0.025 + i * 0.06, base - th + 0.15, 0.045, 0.11, "#3a2a22")
    a.ell(tx + tower_w / 2, base - th + 0.26, 0.035, 0.035, "#f6efe0")
    a.line([(tx + tower_w / 2, base - th + 0.26), (tx + tower_w / 2 + 0.012, base - th + 0.24)],
           "#3a2a22", 0.006)
    # washing line between houses
    for x in xs(a, 1.4, 0.3, rng, start=0.1):
        y = base - 0.24
        pts = [(x + 0.4 * i / 10, y + 0.03 * math.sin(math.pi * i / 10)) for i in range(11)]
        a.line(pts, "#5a4636", 0.004)
        for k, c in enumerate(("#f4f0e6", "#c8433a", "#5b8ab5", "#f4f0e6")):
            px, py = pts[2 + k * 2]
            a.rect(px, py, px + 0.04, py + 0.06, c)
    # cobbles
    a.vgrad([(0, "#9c8466"), (1, "#6e5a46")], base, 1.0)
    for i in range(int(a.A * 18)):
        cx = rng.uniform(0, a.A)
        cy = rng.uniform(base + 0.02, 1)
        a.ell(cx, cy, 0.025, 0.01, "#857057")
    for px in (hx + 0.45, hx - 1.4, hx + 2.0):
        a.rect(px, base - 0.06, px + 0.06, base + 0.02, "#b0603a")
        a.ell(px + 0.03, base - 0.08, 0.05, 0.035, "#4f7a3a")
        a.ell(px + 0.02, base - 0.09, 0.014, 0.012, "#d9443a")
        a.ell(px + 0.045, base - 0.085, 0.012, 0.01, "#f2c94c")


def nuke(a, rng):
    """Power plant at dusk: cooling towers, steam and floodlights."""
    a.vgrad([(0, "#152238"), (0.45, "#2e4d6e"), (0.78, "#8fb2c6"), (1, "#8fb2c6")])
    hx = hero_x(a)
    haze = "#8fb2c6"
    # cooling towers with steam
    def cooling(cx, base, h, col):
        wt, wm = h * 0.32, h * 0.22
        pts = []
        for i in range(21):
            t = i / 20
            if t < 0.7:  # wide at the bottom, narrow waist, a little wider at the top
                w = wm + (h * 0.42 - wm) * ((0.7 - t) / 0.7) ** 1.6
            else:
                w = wm + (wt - wm) * ((t - 0.7) / 0.3) ** 1.5
            pts.append((cx + w, base - h * t))
        pts += [(2 * cx - x, y) for x, y in reversed(pts)]
        a.poly(pts, col)
        a.rect(cx - wt, base - h - 0.004, cx + wt, base - h + 0.008, mix(col, "#ffffff", 0.15))
        return cx, base - h, wt

    tops = []
    for cx, h, depth in ((hx + 0.25, 0.6, 0.35), (hx + 0.75, 0.52, 0.5), (hx - 2.2, 0.45, 0.55),
                         (hx + 2.0, 0.5, 0.45)):
        tops.append((cooling(cx, 0.8, h, mix("#56687a", haze, depth)), depth))
    lay, d = a.layer()
    for (cx, ty, wt), depth in tops:
        for i in range(9):
            r = wt * (0.8 + i * 0.25)
            a.ell(cx + i * 0.06 + rng.uniform(-0.03, 0.03), ty - 0.05 - i * 0.05, r, r * 0.6,
                  (235, 240, 245, int(150 - i * 12)), d)
    a.put(lay, blur=0.03)
    a.haze(0.5, 0.82, haze, 0, 60)
    base = 0.82
    # buildings
    for x in xs(a, 0.5, 0.4, rng):
        w, h = rng.uniform(0.35, 0.6), rng.uniform(0.14, 0.26)
        col = rng.choice(["#3c4a5a", "#45566a", "#384656"])
        a.rect(x, base - h, x + w, base, col)
        for k in range(int(w / 0.04)):
            a.rect(x + k * 0.04, base - h, x + k * 0.04 + 0.006, base, mix(col, "#000000", 0.2))
        if rng.random() < 0.5:
            for k in range(3):
                wx = x + w * (0.2 + k * 0.25)
                a.rect(wx, base - h * 0.75, wx + 0.05, base - h * 0.6, "#f2c46a")
    # main hall with a stack and pipes
    a.rect(hx - 0.55, base - 0.3, hx - 0.05, base, "#4a5d72")
    a.rect(hx - 0.57, base - 0.32, hx - 0.03, base - 0.29, "#5c7189")
    a.rect(hx - 0.5, base - 0.66, hx - 0.44, base - 0.3, "#556a80")
    for k in range(4):
        a.rect(hx - 0.5, base - 0.6 + k * 0.08, hx - 0.44, base - 0.58 + k * 0.08, "#c8473c")
    a.glow(hx - 0.47, base - 0.67, 0.02, "#ff4a3a", 1.0)
    a.line([(hx - 0.05, base - 0.12), (hx + 0.1, base - 0.12), (hx + 0.1, base - 0.22),
            (hx + 0.45, base - 0.22)], "#7b8c9c", 0.022)
    a.line([(hx - 0.05, base - 0.06), (hx + 0.6, base - 0.06)], "#6b7b8a", 0.018)
    # ground, hazard barrier, fence and floodlights
    a.vgrad([(0, "#2a3542"), (1, "#1a222c")], base, 1.0)
    for x in xs(a, 1.1, 0.2, rng):
        for k in range(8):
            a.poly([(x + k * 0.05, 0.9), (x + k * 0.05 + 0.025, 0.9),
                    (x + k * 0.05 + 0.045, 0.94), (x + k * 0.05 + 0.02, 0.94)],
                   "#e8b93a" if k % 2 else "#1c1c1c")
    for x in xs(a, 0.9, 0.3, rng, start=0.2):
        a.rect(x, base - 0.5, x + 0.012, base + 0.1, "#1d2732")
        a.rect(x - 0.03, base - 0.52, x + 0.04, base - 0.49, "#2a3644")
        a.glow(x + 0.005, base - 0.5, 0.05, "#ffe6a8", 0.7)
    lay, d = a.layer()
    k = 0.0
    while k < a.A:
        a.line([(k, 0.86), (k + 0.12, 1.0)], (190, 210, 225, 60), 0.003, d)
        a.line([(k + 0.12, 0.86), (k, 1.0)], (190, 210, 225, 60), 0.003, d)
        k += 0.06
    a.put(lay)


def ancient(a, rng):
    """Stepped stone temple in a misty jungle."""
    mist = "#c3d8bf"
    a.vgrad([(0, "#86b39a"), (0.5, "#b8d2b4"), (1, mist)])
    hx = hero_x(a)
    a.glow(hx + 0.6, 0.0, 0.4, "#fbf6d8", 0.8)
    for depth, base, size in ((0.75, 0.55, 0.14), (0.55, 0.62, 0.17)):
        col = mix("#2f5a3a", mist, depth)
        for x in xs(a, 0.12, 0.5, rng):
            a.ell(x, base + rng.uniform(-0.03, 0.03), size * rng.uniform(0.8, 1.3), size, col)
        a.rect(-0.1, base, a.A + 0.1, 1, col)
    a.haze(0.4, 0.75, mist, 0, 110)
    # temple
    base = 0.86
    stone, shade = "#8d957a", "#6c7560"
    steps = 5
    tw = 1.15
    for i in range(steps):
        w = tw * (1 - i * 0.16)
        y1 = base - i * 0.1
        a.rect(hx - w / 2, y1 - 0.1, hx + w / 2, y1, stone if i % 2 == 0 else "#858d72")
        a.rect(hx - w / 2, y1 - 0.016, hx + w / 2, y1, shade)
    sw = 0.16
    for i in range(14):
        y = base - i * 0.036
        a.rect(hx - sw / 2, y - 0.018, hx + sw / 2, y, "#a3aa8e" if i % 2 else "#959c80")
    top_y = base - steps * 0.1
    a.rect(hx - 0.14, top_y - 0.14, hx + 0.14, top_y, "#7f876c")
    a.rect(hx - 0.16, top_y - 0.16, hx + 0.16, top_y - 0.13, "#9aa186")
    arch_door(a, hx - 0.04, top_y, 0.08, 0.1, "#28321f")
    # vines and moss
    for _ in range(int(14 + a.A)):
        vx = hx + rng.uniform(-tw / 2, tw / 2)
        vy = base - rng.uniform(0.1, 0.5)
        if abs(vx - hx) < sw / 2:
            continue
        L = rng.uniform(0.05, 0.16)
        a.line([(vx, vy), (vx + 0.01, vy + L / 2), (vx - 0.005, vy + L)], "#3f6b38", 0.006)
        a.ell(vx, vy, 0.045, 0.012, "#55803f")
    # near jungle
    near = "#264a2c"
    for x in xs(a, 0.2, 0.5, rng):
        if abs(x - hx) < tw * 0.55:
            continue
        a.ell(x, 0.78 + rng.uniform(-0.05, 0.05), 0.16, 0.16, near)
    a.rect(-0.1, 0.84, a.A + 0.1, 1, "#203f26")
    lay, d = a.layer()
    for x in xs(a, 0.5, 0.4, rng, start=0.0):
        a.poly([(x, 0.0), (x + 0.12, 0.0), (x - 0.25, 1.0), (x - 0.4, 1.0)],
               (255, 252, 220, 26), d)
    a.put(lay, blur=0.02)
    # big leaves in front
    for lx, flip in ((hx - 0.85, 1), (hx + 0.85, -1), (hx + 2.4, -1), (hx - 2.6, 1)):
        for k in range(5):
            ang = math.radians(-150 + k * 30) if flip > 0 else math.radians(-30 - k * 30)
            L = 0.32
            tip = (lx + math.cos(ang) * L, 1.02 + math.sin(ang) * L)
            mid = ((lx + tip[0]) / 2, (1.02 + tip[1]) / 2)
            nx, ny = -(tip[1] - 1.02), tip[0] - lx
            nl = math.hypot(nx, ny) or 1
            a.poly([(lx, 1.02), (mid[0] + nx / nl * 0.05, mid[1] + ny / nl * 0.05), tip,
                    (mid[0] - nx / nl * 0.05, mid[1] - ny / nl * 0.05)], "#173a20")


def anubis(a, rng):
    """Sandstone temple by a canal, warm light on teal water."""
    sky = "#f7dc9c"
    a.vgrad([(0, "#5fb2c8"), (0.55, "#bfe0d6"), (0.8, sky), (1, sky)])
    hx = hero_x(a)
    a.glow(hx - 0.9, 0.25, 0.3, "#fff4d6", 0.8)
    water_y = 0.78
    for x in xs(a, 0.9, 0.5, rng):
        s = rng.uniform(0.12, 0.22)
        a.poly([(x - s, 0.62), (x, 0.62 - s * 0.9), (x + s, 0.62)], mix("#d6a861", sky, 0.55))
        a.poly([(x, 0.62 - s * 0.9), (x + s, 0.62), (x + s * 0.35, 0.62)], mix("#b88a4c", sky, 0.5))
    a.rect(-0.1, 0.62, a.A + 0.1, water_y, mix("#d9b46a", sky, 0.3))
    # temple front with columns
    tw = 1.2
    x0, top = hx - tw / 2, 0.36
    sand, dark = "#dcb46c", "#a37b42"
    a.rect(x0, top, x0 + tw, water_y, sand)
    a.rect(x0 - 0.03, top - 0.05, x0 + tw + 0.03, top + 0.02, "#e9c67f")
    a.rect(x0 - 0.03, top + 0.02, x0 + tw + 0.03, top + 0.035, "#2f8a8a")
    a.rect(x0 + tw * 0.08, top + 0.06, x0 + tw * 0.92, water_y, "#5a3c22")
    for i in range(6):
        cx = x0 + tw * (0.13 + i * 0.148)
        a.rect(cx - 0.035, top + 0.07, cx + 0.035, water_y, "#e4bf7a")
        a.rect(cx + 0.015, top + 0.07, cx + 0.035, water_y, "#c49a58")
        a.poly([(cx - 0.06, top + 0.04), (cx + 0.06, top + 0.04), (cx + 0.035, top + 0.1),
                (cx - 0.035, top + 0.1)], "#e9c67f")
        a.rect(cx - 0.035, top + 0.13, cx + 0.035, top + 0.145, "#2f8a8a")
    # obelisk
    ox = hx + tw / 2 + 0.25
    a.poly([(ox - 0.05, water_y), (ox - 0.035, 0.12), (ox + 0.035, 0.12), (ox + 0.05, water_y)],
           "#e0b870")
    a.poly([(ox, 0.12), (ox + 0.035, 0.12), (ox + 0.05, water_y), (ox, water_y)], "#c29652")
    a.poly([(ox - 0.035, 0.12), (ox + 0.035, 0.12), (ox, 0.05)], "#f2cf5a")
    # side walls
    for x in xs(a, 0.6, 0.3, rng):
        if abs(x - hx) < tw / 2 + 0.4:
            continue
        h = rng.uniform(0.12, 0.25)
        a.rect(x, water_y - h, x + rng.uniform(0.3, 0.5), water_y, rng.choice([sand, "#d0a862"]))
    # water with reflections
    above = a.img.crop((0, 0, a.img.width, int(water_y * a.k)))
    refl = above.transpose(Image.FLIP_TOP_BOTTOM).crop(
        (0, 0, a.img.width, int((1 - water_y) * a.k) + 1))
    teal = Image.new("RGBA", refl.size, rgb("#2b7f8c") + (255,))
    refl = Image.blend(refl, teal, 0.55)
    a.img.paste(refl, (0, int(water_y * a.k)))
    a.d = ImageDraw.Draw(a.img)
    lay, d = a.layer()
    for _ in range(int(a.A * 30)):
        y = rng.uniform(water_y + 0.02, 1)
        x = rng.uniform(0, a.A)
        L = rng.uniform(0.04, 0.14)
        a.line([(x, y), (x + L, y)], (240, 250, 245, 60), 0.006, d)
    a.put(lay)
    a.rect(-0.1, water_y - 0.008, a.A + 0.1, water_y + 0.008, "#8a6a3c")
    for px in (hx - tw / 2 - 0.35, hx - 2.3, hx + 2.3):
        palm(a, px, water_y, 0.62, "#6e4c2e", "#3f6e3a", lean=-0.07, rng=rng)
    for x in xs(a, 0.25, 0.5, rng):
        for k in range(5):
            a.line([(x + k * 0.01, 1.0), (x + k * 0.012 + rng.uniform(-0.02, 0.02),
                                           1.0 - rng.uniform(0.08, 0.16))], "#2f5a34", 0.006)


def vertigo(a, rng):
    """Steel frame of a skyscraper high above the clouds."""
    a.vgrad([(0, "#1f5fa8"), (0.6, "#6fa8d8"), (1, "#cfe6f4")])
    hx = hero_x(a)
    a.glow(hx - 1.0, 0.15, 0.3, "#ffffff", 0.8)
    for x in xs(a, 0.6, 0.5, rng):
        w, h = rng.uniform(0.1, 0.18), rng.uniform(0.25, 0.5)
        col = mix("#3d6a95", "#cfe6f4", rng.uniform(0.45, 0.7))
        a.rect(x, 0.75 - h, x + w, 1, col)
        a.rect(x + w * 0.45, 0.75 - h - 0.08, x + w * 0.5, 0.75 - h, col)
    # clouds below us
    lay, d = a.layer()
    for x in xs(a, 0.12, 0.6, rng):
        r = rng.uniform(0.08, 0.16)
        a.ell(x, 0.78 + rng.uniform(-0.04, 0.04), r * 1.4, r, (255, 255, 255, 235), d)
    a.rect(-0.1, 0.8, a.A + 0.1, 1.1, (255, 255, 255, 235), d)
    a.put(lay, blur=0.01)
    # steel frame
    steel, dark = "#c45a36", "#8e3a22"
    fx0, fw = hx - 0.2, 0.75
    floors = [0.86, 0.62, 0.38, 0.14]
    for i in range(5):
        x = fx0 + fw * i / 4
        top = floors[-1] if i in (1, 2) else floors[-2]
        a.rect(x - 0.016, top, x + 0.016, 1, steel)
        a.rect(x + 0.008, top, x + 0.016, 1, dark)
    for j, y in enumerate(floors):
        if j == len(floors) - 1:
            a.rect(fx0 + fw * 0.25 - 0.02, y - 0.012, fx0 + fw * 0.5 + 0.02, y + 0.012, steel)
        else:
            a.rect(fx0 - 0.03, y - 0.012, fx0 + fw + 0.03, y + 0.012, steel)
            a.rect(fx0 - 0.03, y + 0.004, fx0 + fw + 0.03, y + 0.012, dark)
    for j in range(len(floors) - 2):
        y0, y1 = floors[j], floors[j + 1]
        a.line([(fx0, y0), (fx0 + fw / 4, y1)], dark, 0.008)
        a.line([(fx0 + fw * 0.75, y1), (fx0 + fw, y0)], dark, 0.008)
    # tower crane
    cx = fx0 - 0.25
    a.rect(cx - 0.025, 0.05, cx + 0.025, 1, "#f0b62e")
    y = 0.05
    while y < 1:
        a.line([(cx - 0.025, y), (cx + 0.025, y + 0.05)], "#c48e1c", 0.005)
        y += 0.05
    a.rect(cx - 0.45, 0.04, cx + 0.95, 0.07, "#f0b62e")
    x = cx - 0.45
    while x < cx + 0.95:
        a.line([(x, 0.07), (x + 0.04, 0.04)], "#c48e1c", 0.004)
        x += 0.04
    a.rect(cx - 0.42, 0.07, cx - 0.28, 0.13, "#7a8590")
    a.line([(cx + 0.6, 0.07), (cx + 0.6, 0.42)], "#444b55", 0.004)
    a.rect(cx + 0.53, 0.42, cx + 0.67, 0.45, steel)
    a.poly([(cx - 0.02, 0.04), (cx + 0.02, 0.04), (cx, -0.04)], "#f0b62e")
    # floor slab with safety rail in front
    a.rect(-0.1, 0.92, a.A + 0.1, 1.0, "#9aa3ab")
    a.rect(-0.1, 0.92, a.A + 0.1, 0.935, "#c5ccd2")
    x = -0.1
    while x < a.A + 0.1:
        a.rect(x, 0.82, x + 0.012, 0.92, "#3a3f46")
        x += 0.18
    for k in range(int(a.A / 0.06) + 4):
        a.rect(-0.1 + k * 0.06, 0.83, -0.07 + k * 0.06, 0.845, "#f0c02e" if k % 2 else "#222222")


def overpass(a, rng):
    """City park and canal under a concrete highway bridge, on a cloudy day."""
    a.vgrad([(0, "#94adbd"), (0.6, "#cfdcdc"), (1, "#e5eadb")])
    hx = hero_x(a)
    lay, d = a.layer()
    for x in xs(a, 0.35, 0.5, rng):
        a.ell(x, rng.uniform(0.08, 0.25), rng.uniform(0.15, 0.3), rng.uniform(0.04, 0.07),
              (245, 248, 248, 120), d)
    a.put(lay, blur=0.02)
    for x in xs(a, 0.16, 0.5, rng):
        w, h = rng.uniform(0.08, 0.15), rng.uniform(0.15, 0.4)
        a.rect(x, 0.62 - h, x + w, 0.7, mix("#6f8291", "#cfdcdc", rng.uniform(0.4, 0.65)))
    for x in xs(a, 0.18, 0.4, rng):
        tree(a, x, 0.72, rng.uniform(0.18, 0.28), "#7f9c5e", "#5f7d48", rng)
    # bridge
    deck, under = "#a7ada4", "#6a706a"
    dy = 0.3
    a.rect(-0.1, dy, a.A + 0.1, dy + 0.06, deck)
    a.rect(-0.1, dy + 0.06, a.A + 0.1, dy + 0.1, under)
    a.rect(-0.1, dy - 0.03, a.A + 0.1, dy, "#bfc4bb")
    x = -0.1
    while x < a.A + 0.1:
        a.rect(x, dy - 0.05, x + 0.01, dy - 0.03, "#8a908a")
        x += 0.05
    for x in xs(a, 0.9, 0.0, random.Random(4), start=hx - 0.9 * 6):
        a.poly([(x - 0.07, dy + 0.1), (x + 0.07, dy + 0.1), (x + 0.05, 0.8), (x - 0.05, 0.8)],
               "#959b92")
        a.poly([(x + 0.02, dy + 0.1), (x + 0.07, dy + 0.1), (x + 0.05, 0.8), (x + 0.02, 0.8)],
               "#7d837a")
        a.rect(x - 0.05, 0.62, x + 0.05, 0.64, "#6a8fb0")
    a.haze(dy + 0.1, 0.8, "#2d3a33", 30, 0)
    # canal
    a.rect(-0.1, 0.8, a.A + 0.1, 1, "#4f7d7a")
    a.rect(-0.1, 0.8, a.A + 0.1, 0.825, "#8d948a")
    lay, d = a.layer()
    for _ in range(int(a.A * 25)):
        y = rng.uniform(0.85, 1)
        x = rng.uniform(0, a.A)
        a.line([(x, y), (x + rng.uniform(0.05, 0.15), y)], (220, 240, 235, 70), 0.005, d)
    a.put(lay)
    for x in xs(a, 0.7, 0.4, rng):
        if abs(x - hx) < 0.3:
            continue
        tree(a, x, 0.82, rng.uniform(0.32, 0.42), "#6f9a4a", "#4c7438", rng)
    # bench and railing
    x = -0.1
    while x < a.A + 0.1:
        a.rect(x, 0.76, x + 0.008, 0.82, "#3e4a44")
        x += 0.09
    a.rect(-0.1, 0.76, a.A + 0.1, 0.768, "#3e4a44")


def train(a, rng):
    """Rail yard on an overcast day, rows of freight cars."""
    a.vgrad([(0, "#6f7c8e"), (0.55, "#a9b2bd"), (1, "#c9ced4")])
    hx = hero_x(a)
    for x in xs(a, 0.7, 0.4, rng):
        w, h = rng.uniform(0.4, 0.7), rng.uniform(0.16, 0.26)
        col = mix("#56606c", "#c9ced4", 0.45)
        a.rect(x, 0.6 - h, x + w, 0.7, col)
        a.poly([(x - 0.02, 0.6 - h), (x + w / 2, 0.6 - h - 0.07), (x + w + 0.02, 0.6 - h)], col)
    for x in xs(a, 1.2, 0.3, rng, start=0.3):
        a.rect(x, 0.12, x + 0.012, 0.7, "#59636e")
        a.rect(x - 0.04, 0.1, x + 0.05, 0.14, "#59636e")
        a.glow(x + 0.006, 0.12, 0.04, "#fff3c8", 0.5)
    a.rect(-0.1, 0.66, a.A + 0.1, 1, "#7b7368")
    # freight cars on two tracks
    def car(x, base, w, h, col, kind):
        a.rect(x, base - h, x + w, base - 0.04, col)
        if kind == "tank":
            a.rect(x, base - h, x + w, base - 0.04, mix(col, "#000000", 0.1))
            a.ell(x, base - h / 2 - 0.02, 0.03, (h - 0.04) / 2, col)
            a.ell(x + w, base - h / 2 - 0.02, 0.03, (h - 0.04) / 2, col)
            a.rect(x + 0.01, base - h + 0.03, x + w - 0.01, base - h + 0.045, mix(col, "#ffffff", 0.2))
            a.rect(x + w / 2 - 0.03, base - h - 0.03, x + w / 2 + 0.03, base - h, col)
        else:
            for k in range(1, int(w / 0.06)):
                a.rect(x + k * 0.06, base - h, x + k * 0.06 + 0.006, base - 0.04,
                       mix(col, "#000000", 0.25))
            a.rect(x + w * 0.4, base - h + 0.03, x + w * 0.6, base - 0.06, mix(col, "#000000", 0.15))
        a.rect(x + 0.02, base - 0.05, x + w - 0.02, base - 0.03, "#222222")
        for wx in (x + 0.08, x + 0.15, x + w - 0.15, x + w - 0.08):
            a.ell(wx, base - 0.025, 0.028, 0.028, "#1c1c1c")

    cols = ["#8c3b2e", "#4a5d74", "#b5843a", "#5e6b4e", "#7a7f88"]
    for base, scale, shade in ((0.76, 0.75, 0.25), (0.93, 1.0, 0.0)):
        a.rect(-0.1, base, a.A + 0.1, base + 0.012, "#4a4038")
        x = rng.uniform(-0.6, -0.1)
        while x < a.A + 0.2:
            w = rng.uniform(0.5, 0.7) * scale
            if rng.random() < 0.15:
                x += w * 0.6
                continue
            kind = "tank" if rng.random() < 0.3 else "box"
            car(x, base, w, 0.26 * scale, mix(rng.choice(cols), "#a9b2bd", shade), kind)
            x += w + 0.04
    a.rect(-0.1, 0.94, a.A + 0.1, 1, "#5f574e")
    for i in range(int(a.A * 25)):
        a.rect(i * 0.04, 0.955, i * 0.04 + 0.02, 0.99, "#4a3a2c")
    a.rect(-0.1, 0.96, a.A + 0.1, 0.97, "#9aa0a6")
    # signal
    sx = hx + 0.6
    a.rect(sx, 0.3, sx + 0.015, 0.95, "#2a2e33")
    a.rect(sx - 0.03, 0.26, sx + 0.045, 0.42, "#1e2226")
    a.ell(sx + 0.0075, 0.3, 0.018, 0.018, "#ff4a3a")
    a.glow(sx + 0.0075, 0.3, 0.05, "#ff4a3a", 0.8)
    a.ell(sx + 0.0075, 0.38, 0.018, 0.018, "#2b3a2e")
    a.haze(0.3, 0.75, "#c9ced4", 0, 50)


def cache(a, rng):
    """Quiet warehouse yard with stacked shipping containers, grey-green overcast sky."""
    sky = "#c7ccc0"
    a.vgrad([(0, "#7d8a86"), (0.6, "#b4bbb0"), (1, sky)])
    hx = hero_x(a)
    lay, d = a.layer()
    for x in xs(a, 0.4, 0.5, rng):
        a.ell(x, rng.uniform(0.06, 0.22), rng.uniform(0.18, 0.32), rng.uniform(0.04, 0.07),
              (225, 228, 220, 110), d)
    a.put(lay, blur=0.02)
    # distant apartment blocks with rows of windows
    for x in xs(a, 0.45, 0.4, rng):
        w, h = rng.uniform(0.3, 0.5), rng.uniform(0.2, 0.36)
        col = mix("#6c726e", sky, rng.uniform(0.35, 0.55))
        a.rect(x, 0.66 - h, x + w, 0.7, col)
        win = mix(col, "#3a3f3e", 0.35)
        yy = 0.66 - h + 0.03
        while yy < 0.64:
            xx = x + 0.025
            while xx < x + w - 0.03:
                a.rect(xx, yy, xx + 0.02, yy + 0.02, win)
                xx += 0.045
            yy += 0.045
    # a tall chimney far away
    cx = hx - 1.0
    a.poly([(cx - 0.03, 0.7), (cx - 0.018, 0.08), (cx + 0.018, 0.08), (cx + 0.03, 0.7)],
           mix("#5e6360", sky, 0.4))
    for k in range(3):
        a.rect(cx - 0.021, 0.14 + k * 0.05, cx + 0.021, 0.155 + k * 0.05, mix("#a8473a", sky, 0.4))
    a.haze(0.4, 0.72, sky, 0, 70)
    base = 0.86
    # warehouse with a curved roof behind the containers
    wx0, ww = hx - 0.65, 1.0
    a.rect(wx0, base - 0.36, wx0 + ww, base, "#7f8580")
    a.ell(wx0 + ww / 2, base - 0.36, ww / 2 + 0.01, 0.09, "#6f7570")
    a.rect(wx0 - 0.01, base - 0.36, wx0 + ww + 0.01, base - 0.3, "#7f8580")
    k = wx0
    while k < wx0 + ww:
        a.rect(k, base - 0.3, k + 0.006, base, "#737974")
        k += 0.04
    a.rect(wx0 + ww * 0.35, base - 0.22, wx0 + ww * 0.65, base, "#3d423f")
    a.rect(wx0 + ww * 0.36, base - 0.21, wx0 + ww * 0.64, base - 0.19, "#e0b43a")
    # ground
    a.vgrad([(0, "#8a8a80"), (1, "#5e5f58")], base, 1.0)
    for _ in range(int(a.A * 6)):
        x = rng.uniform(0, a.A)
        a.rect(x, base + rng.uniform(0.03, 0.12), x + rng.uniform(0.1, 0.3), base + 0.13 + 0.002,
               "#76766d")

    def box(x, y, w, h, col):  # one shipping container, y = its bottom
        a.rect(x, y - h, x + w, y, col)
        dark = mix(col, "#000000", 0.25)
        k = x + 0.02
        while k < x + w - 0.01:
            a.rect(k, y - h + 0.01, k + 0.008, y - 0.01, dark)
            k += 0.03
        a.rect(x, y - h, x + w, y - h + 0.012, mix(col, "#ffffff", 0.15))
        a.rect(x, y - 0.012, x + w, y, mix(col, "#000000", 0.4))
        a.rect(x, y - h, x + 0.012, y, dark)
        a.rect(x + w - 0.012, y - h, x + w, y, dark)

    cols = ["#3f6f8c", "#a8473a", "#5e7a4a", "#c08a3a", "#6b6f78", "#8a5a3a"]
    ch = 0.16
    # stacks across the yard; a tall stack near the hero spot
    for x in xs(a, 0.75, 0.3, rng):
        if abs(x - hx) < 0.9:
            continue
        w = rng.uniform(0.42, 0.6)
        n = rng.choice((1, 1, 2))
        for k in range(n):
            box(x + rng.uniform(-0.03, 0.03) * k, base + 0.04 - k * ch, w, ch, rng.choice(cols))
    box(hx - 0.85, base + 0.04, 0.55, ch, "#3f6f8c")
    box(hx - 0.8, base + 0.04 - ch, 0.55, ch, "#a8473a")
    box(hx + 0.35, base + 0.04, 0.55, ch, "#5e7a4a")
    box(hx + 0.38, base + 0.04 - ch, 0.55, ch, "#c08a3a")
    box(hx + 0.36, base + 0.04 - 2 * ch, 0.55, ch, "#6b6f78")
    # forklift-ish crate stack and a lamp post in front
    a.rect(hx - 0.15, base - 0.02, hx + 0.05, base + 0.06, "#8e6a42")
    a.rect(hx - 0.12, base - 0.09, hx + 0.02, base - 0.02, "#a37a4a")
    lx = hx + 1.05
    a.rect(lx, base - 0.62, lx + 0.012, base + 0.05, "#3a3f3e")
    a.rect(lx - 0.06, base - 0.63, lx + 0.012, base - 0.61, "#3a3f3e")
    a.rect(lx - 0.07, base - 0.62, lx - 0.04, base - 0.6, "#e8e2c0")
    a.haze(0.75, 1.0, "#2a2e2c", 0, 40)


MAPS = {
    "de_dust2": dust2, "de_mirage": mirage, "de_inferno": inferno, "de_nuke": nuke,
    "de_ancient": ancient, "de_anubis": anubis, "de_vertigo": vertigo,
    "de_overpass": overpass, "de_train": train, "de_cache": cache,
}


def render(map_name, size, card):
    seed = sum(map(ord, map_name))
    art = Art(size, ss=4 if card else 2)
    MAPS[map_name](art, random.Random(seed))
    return art.finish(card=card)


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "map_images")
    os.makedirs(out, exist_ok=True)
    only = sys.argv[2:]  # optional: just these maps, e.g. de_cache
    for name in MAPS:
        if only and name not in only:
            continue
        render(name, CARD, True).save(os.path.join(out, name + ".png"))
        render(name, BANNER, False).save(os.path.join(out, name + "_banner.png"))
        print("drew", name)
    print("saved in", out)


if __name__ == "__main__":
    main()
