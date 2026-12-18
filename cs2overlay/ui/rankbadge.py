"""
rankbadge.py - our own small rank badge, drawn on a canvas (scoreboard, match cards, player).

  tone(kind, value)                   the colour of a rank (Premier tier / skill group)
  size(kind, value, font_size)        (width, height) the badge will take
  draw(cv, x, cy, kind, value, ...)   draws it with its left edge at x, centred on cy

The badge is a rounded pill: a small emblem on the left (a diamond for Premier, a ring for
Competitive, two dots for Wingman) and the rating or rank, in the tier's colour. The colours
follow the usual CS Rating steps (grey, light blue, blue, purple, pink, red, gold), but the
look is our own: no game art is used.
"""

from cs2overlay.parsing import matchinfo
from cs2overlay.ui import widgets as ui

BOLD = ui.FONT_BOLD

PREMIER_TIERS = (  # (CS Rating from, colour)
    (0, "#9aa4b2"), (5000, "#62bdf0"), (10000, "#4d7cf5"), (15000, "#a46cf5"),
    (20000, "#e05ad3"), (25000, "#ef5050"), (30000, "#f2bf3a"),
)
GROUP_TONES = (  # Competitive / Wingman: (from rank, colour)
    (1, "#9aa4b2"),   # Silver
    (7, "#d9a93f"),   # Gold Nova
    (11, "#4d8fe8"),  # Master Guardian
    (14, "#a46cf5"),  # DMG, Legendary Eagle (Master)
    (17, "#e05ad3"),  # Supreme
    (18, "#ef5050"),  # Global Elite
)
UNRANKED = "#7d8594"


def _light(color):
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.299 * r + 0.587 * g + 0.114 * b > 150


def tone(kind, value):
    value = matchinfo._int(value)
    if value <= 0 or not kind:
        return UNRANKED
    steps = PREMIER_TIERS if kind == matchinfo.PREMIER else GROUP_TONES
    color = steps[0][1]
    for start, c in steps:
        if value >= start:
            color = c
    return color


def ink(kind, value, surface):
    """The tier colour, darkened on a light surface so it stays readable."""
    color = tone(kind, value)
    return ui.mix(color, "#000000", 0.32) if _light(surface) else color


def label(kind, value):
    return matchinfo.rank_label(kind, value)


def size(kind, value, font_size=9):
    tw, th = ui.text_size(label(kind, value), (BOLD, font_size))
    h = th + 8
    return int(tw + h + 10), int(h)


def draw(cv, x, cy, kind, value, font_size=9, surface=None, anchor="w"):
    """Draws the badge; anchor 'w' puts its left edge at x, 'e' its right edge. Returns its
    width."""
    c = ui.COLORS
    surface = surface or c["PANEL"]
    value = matchinfo._int(value)
    w, h = size(kind, value, font_size)
    x0 = x - w if anchor == "e" else x
    y0, y1 = cy - h / 2, cy + h / 2
    color = tone(kind, value)
    text_ink = ink(kind, value, surface) if value > 0 else c["DIM"]
    cv.create_polygon(ui.round_points(x0, y0, x0 + w, y1, h / 2), smooth=True,
                      fill=ui.mix(surface, color, 0.15 if value > 0 else 0.08),
                      outline=ui.mix(surface, color, 0.55 if value > 0 else 0.3))
    ex, r = x0 + h / 2 + 1, h * 0.2
    if value <= 0:
        cv.create_line(ex - r, cy, ex + r, cy, fill=text_ink, width=2)
    elif kind == matchinfo.PREMIER:  # a diamond with a lighter top half
        cv.create_polygon(ex, cy - r * 1.35, ex + r, cy, ex, cy + r * 1.35, ex - r, cy,
                          fill=text_ink, outline="")
        cv.create_polygon(ex, cy - r * 1.35, ex + r, cy, ex - r, cy,
                          fill=ui.mix(text_ink, "#ffffff", 0.35), outline="")
    elif kind == matchinfo.WINGMAN:  # two dots side by side
        d = r * 0.75
        for dx in (-d, d):
            cv.create_oval(ex + dx - d * 0.8, cy - d * 0.8, ex + dx + d * 0.8, cy + d * 0.8,
                           fill=text_ink, outline="")
    else:  # Competitive: a ring
        cv.create_oval(ex - r, cy - r, ex + r, cy + r, fill="", outline=text_ink, width=2)
    cv.create_text(x0 + h + 2, cy, text=label(kind, value), anchor="w", fill=text_ink,
                   font=(BOLD, font_size))
    return w


def change_text(change):
    """+101 / -422 / '' for the rank change after the match."""
    change = matchinfo._int(change)
    if not change:
        return ""
    return f"▲{change:,}" if change > 0 else f"▼{-change:,}"
