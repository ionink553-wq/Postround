"""
ui.py - a few modern-looking widgets for the app. No extra packages needed.

  Button     rounded, flat, with hover colour (kinds: default, accent, warn, ghost)
  NavItem    a sidebar entry with a coloured bar on the left when it is the active page
  Segmented  a row of buttons where one is selected (used for Dark / Light)
  ScrollFrame  a frame whose contents scroll with the mouse wheel when they don't fit
  Card       a panel with rounded corners; put widgets in .body
  StatTile   a rounded tile with a big number and a small label (the Demos page summary)
  DropZone   the rounded, dashed "drop a demo here" area
  draw_icon  small line icons for the sidebar, drawn on a canvas (no image files)
  style_titlebar  makes the Windows title bar follow the dark / light theme

The colours come from COLORS, which app.py fills in whenever the theme changes. The classes are
built on first use so this file can be imported on a machine without a screen.
"""

import sys

FONT = "Segoe UI"
FONT_BOLD = "Segoe UI Semibold"
COLORS = {
    "BG": "#0d1117", "PANEL": "#151b23", "FG": "#e6edf3", "DIM": "#8b98a5",
    "BTN": "#202a35", "BTN_ACTIVE": "#2b3744", "BORDER": "#26303b", "SIDEBAR": "#0a0e13",
    "ACCENT": "#4c8dff", "ACCENT_HOVER": "#6aa0ff", "AMBER": "#ffb454", "ON_ACCENT": "#11161b",
    "ACCENT_TEXT": "#8f86ff",
}
_CLASSES = None


def set_colors(colors):
    COLORS.update(colors)


def round_points(x1, y1, x2, y2, r):
    """Corner points for a rounded rectangle drawn as a smooth polygon."""
    return [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
            x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]


_FONTS = {}   # font tuple -> (tk Font, line height)
_SIZES = {}   # (text, font tuple) -> (width, line height)


def text_size(text, font):
    """(width, line height) in pixels of text in a tk font tuple. Remembered, because asking
    Tk to measure is slow and the cards measure the same few texts on every redraw."""
    key = (text, font)
    hit = _SIZES.get(key)
    if hit is not None:
        return hit
    from cs2overlay.ui import qtk as tk
    from cs2overlay.ui.qtk import font as tkfont
    try:
        f = _FONTS.get(font)
        if f is None:
            fo = tkfont.Font(family=font[0], size=font[1],
                             weight=font[2] if len(font) > 2 else "normal")
            f = _FONTS[font] = (fo, fo.metrics("linespace"))
        size = (f[0].measure(text), f[1])
    except tk.TclError:  # the window it was made for is gone: start again
        _FONTS.clear()
        _SIZES.clear()
        fo = tkfont.Font(family=font[0], size=font[1],
                         weight=font[2] if len(font) > 2 else "normal")
        _FONTS[font] = (fo, fo.metrics("linespace"))
        size = (fo.measure(text), _FONTS[font][1])
    if len(_SIZES) > 20000:
        _SIZES.clear()
    _SIZES[key] = size
    return size


def fit_text(text, font, width):
    """text cut with '...' so it fits in width pixels (the longest start of it that does)."""
    if text_size(text, font)[0] <= width:
        return text
    lo, hi = 0, len(text) - 1  # the answer keeps between lo and hi characters
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if text_size(text[:mid] + "...", font)[0] <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + "..." if lo else ""


def button_colors(kind, surface):
    """(fill, hover fill, text colour) for a button kind."""
    c = COLORS
    if kind == "accent":
        return c["ACCENT"], c["ACCENT_HOVER"], "#ffffff"
    if kind == "warn":
        return c["AMBER"], c["AMBER"], c["ON_ACCENT"]
    if kind == "ghost":
        return surface, c["BTN"], c["FG"]
    return c["BTN"], c["BTN_ACTIVE"], c["FG"]


def _classes():
    global _CLASSES
    if _CLASSES is not None:
        return _CLASSES
    from cs2overlay.ui import qtk as tk

    def surface_of(parent):
        try:
            return parent.cget("bg")
        except Exception:
            return COLORS["BG"]

    class Button(tk.Canvas):
        def __init__(self, parent, text="", command=None, kind="default", min_width=0,
                     font=None, surface=None, padx=16, pady=7):
            self.label, self.command, self.kind = text, command, kind
            self.min_width, self.padx, self.pady = min_width, padx, pady
            self.font_spec = font or (FONT, 10)
            self.hovering = self.pressed = False
            self.surface = surface or surface_of(parent)
            self.box = self._measure()
            super().__init__(parent, width=self.box[0], height=self.box[1], bd=0,
                             highlightthickness=0, bg=self.surface, cursor="hand2")
            self.bind("<Enter>", self._enter)
            self.bind("<Leave>", self._leave)
            self.bind("<ButtonPress-1>", self._press)
            self.bind("<ButtonRelease-1>", self._release)
            self.draw()

        def _measure(self):
            w, h = text_size(self.label or " ", self.font_spec)
            return max(self.min_width, w + 2 * self.padx), h + 2 * self.pady

        def draw(self):
            fill, hover, fg = button_colors(self.kind, self.surface)
            w, h = self.box
            self.delete("all")
            self.create_polygon(round_points(0, 0, w, h, 8), smooth=True,
                                fill=hover if (self.hovering or self.pressed) else fill,
                                outline="")
            self.create_text(w / 2, h / 2, text=self.label, fill=fg, font=self.font_spec)

        def configure(self, cnf=None, **kw):
            changed = False
            for key, attr in (("text", "label"), ("kind", "kind"), ("command", "command"),
                              ("min_width", "min_width")):
                if key in kw:
                    setattr(self, attr, kw.pop(key))
                    changed = True
            kw.pop("fg", None)  # colours follow the kind
            kw.pop("bg", None)
            if changed:
                self.box = self._measure()
                kw["width"], kw["height"] = self.box
            if cnf or kw:
                super().configure(cnf, **kw)
            if changed:
                self.draw()

        config = configure

        def _enter(self, _e):
            self.hovering = True
            self.draw()

        def _leave(self, _e):
            self.hovering = self.pressed = False
            self.draw()

        def _press(self, _e):
            self.pressed = True
            self.draw()

        def _release(self, _e):
            fire = self.pressed and self.hovering
            self.pressed = False
            self.draw()
            if fire and self.command:
                self.command()

    class NavItem(tk.Canvas):
        """A sidebar entry: an icon and a label on a rounded pill when active or hovered."""

        def __init__(self, parent, text, command, icon=None):
            c = COLORS
            super().__init__(parent, height=40, bd=0, highlightthickness=0, bg=c["SIDEBAR"],
                             cursor="hand2")
            self.text, self.command, self.icon = text, command, icon
            self.active = self.hover = False
            self.bind("<Configure>", lambda e: self.draw())
            self.bind("<Enter>", lambda e: self._set_hover(True))
            self.bind("<Leave>", lambda e: self._set_hover(False))
            self.bind("<ButtonRelease-1>", lambda e: self.command())

        def _set_hover(self, on):
            self.hover = on
            self.draw()

        def set_active(self, on):
            self.active = bool(on)
            self.draw()

        def draw(self):
            c = COLORS
            w, h = self.winfo_width(), 40
            self.delete("all")
            if w < 20:
                return
            if self.active or self.hover:
                fill = mix(c["SIDEBAR"], c["ACCENT"], 0.16) if self.active else c["BTN"]
                self.create_polygon(round_points(10, 3, w - 10, h - 3, 10), smooth=True,
                                    fill=fill, outline="")
            color = c["ACCENT_TEXT"] if self.active else c["DIM"]
            if self.icon:
                draw_icon(self, self.icon, 32, h / 2, color)
            self.create_text(52, h / 2, text=self.text, anchor="w",
                             fill=c["FG"] if (self.active or self.hover) else c["DIM"],
                             font=(FONT_BOLD if self.active else FONT, 10))

    class Card(tk.Canvas):
        """A rounded panel. Put widgets in .body. With fill=True the body takes the card's whole
        height (pack the card with expand=True); otherwise the card is as tall as its body."""

        def __init__(self, parent, pad=18, fill=False, color=None, radius=14, surface=None):
            c = COLORS
            surface = surface or surface_of(parent)
            super().__init__(parent, bd=0, highlightthickness=0, bg=surface, height=2 * pad)
            self.pad, self.fill, self.radius = pad, fill, radius
            self.color = color or c["PANEL"]
            self.outline = ""
            self.body = tk.Frame(self, bg=self.color)
            self._win = self.create_window(pad, pad, window=self.body, anchor="nw")
            self.bind("<Configure>", self._layout)
            if not fill:
                self.body.bind("<Configure>", self._fit)

        def _fit(self, _e=None):
            want = self.body.winfo_reqheight() + 2 * self.pad
            if int(self.cget("height")) != want:
                self.configure(height=want)

        def _layout(self, e):
            w, h = e.width, e.height
            self.itemconfigure(self._win, width=max(1, w - 2 * self.pad))
            if self.fill:
                self.itemconfigure(self._win, height=max(1, h - 2 * self.pad))
            self.paint(w, h)

        def paint(self, w=None, h=None):
            w = w or self.winfo_width()
            h = h or self.winfo_height()
            self.delete("bg")
            self.create_polygon(round_points(0, 0, w - 1, h - 1, self.radius), smooth=True,
                                fill=self.color, outline=self.outline, tags="bg")
            self.tag_lower("bg")

        def set_outline(self, color):
            self.outline = color
            self.paint()

    class StatTile(tk.Canvas):
        """A rounded tile: small label on top, a big value, and an optional note under it."""

        def __init__(self, parent, label, surface=None):
            super().__init__(parent, height=86, bd=0, highlightthickness=0,
                             bg=surface or surface_of(parent))
            self.label, self.value, self.note, self.tone = label, "-", "", None
            self.bind("<Configure>", lambda e: self.draw())

        def set(self, value, note="", tone=None):
            if (value, note, tone) != (self.value, self.note, self.tone):
                self.value, self.note, self.tone = value, note, tone
                self.draw()

        def draw(self):
            c = COLORS
            w, h = self.winfo_width(), int(self.cget("height"))
            self.delete("all")
            if w < 20:
                return
            self.create_polygon(round_points(0, 0, w - 1, h - 1, 14), smooth=True,
                                fill=c["PANEL"], outline="")
            self.create_text(16, 18, text=self.label.upper(), anchor="w", fill=c["DIM"],
                             font=(FONT_BOLD, 8))
            self.create_text(16, 47, text=self.value, anchor="w",
                             fill=c.get(self.tone, c["FG"]) if self.tone else c["FG"],
                             font=(FONT_BOLD, 20))
            if self.note:
                note, font = self.note, (FONT, 9)
                if text_size(note, font)[0] > w - 28:  # cut long notes so they stay inside
                    note = fit_text(note, font, w - 28)[:-3].rstrip(" ·") + "..."
                self.create_text(16, 72, text=note, anchor="w", fill=c["DIM"], font=font)

    class DropZone(tk.Canvas):
        """Rounded, dashed area. configure(text=..., highlightbackground=edge colour,
        color=text colour or None, progress=0..1 or None) - progress fills it from the left."""

        def __init__(self, parent, text="", command=None, height=54, surface=None):
            c = COLORS
            super().__init__(parent, height=height, bd=0, highlightthickness=0,
                             bg=surface or surface_of(parent), cursor="hand2")
            self.text, self.edge, self.command = text, c["BORDER"], command
            self.color, self.progress, self.hovering = None, None, False
            self.bind("<Configure>", lambda e: self.draw())
            self.bind("<Enter>", lambda e: self._hover(True))
            self.bind("<Leave>", lambda e: self._hover(False))
            self.bind("<Button-1>", lambda e: self.command and self.command())

        def _hover(self, on):
            self.hovering = on
            self.configure(highlightbackground=COLORS["ACCENT"] if on else COLORS["BORDER"])

        def configure(self, cnf=None, **kw):
            changed = False
            for key, attr in (("text", "text"), ("highlightbackground", "edge"),
                              ("color", "color"), ("progress", "progress")):
                if key in kw:
                    value = kw.pop(key)
                    if getattr(self, attr) != value:
                        setattr(self, attr, value)
                        changed = True
            if cnf or kw:
                super().configure(cnf, **kw)
            if changed:
                self.draw()

        config = configure

        def draw(self):
            c = COLORS
            w, h = self.winfo_width(), int(self.cget("height"))
            self.delete("all")
            if w < 20:
                return
            self.create_polygon(round_points(1, 1, w - 2, h - 2, 12), smooth=True,
                                fill=c["PANEL"], outline="")
            if self.progress is not None:  # reading: fill the done part, bar along the bottom
                done = max(14, (w - 2) * min(1.0, self.progress))
                self.create_polygon(round_points(1, 1, done, h - 2, 12), smooth=True,
                                    fill=mix(c["PANEL"], c["ACCENT"], 0.14), outline="")
                self.create_line(14, h - 6, max(15, done - 10), h - 6, fill=c["ACCENT"],
                                 width=3, capstyle="round")
            self.create_polygon(round_points(1, 1, w - 2, h - 2, 12), smooth=True,
                                fill="", outline=self.edge,
                                dash=() if self.progress is not None else (4, 3))
            font = (FONT, 10)
            text = self.text
            while text and text_size(text, font)[0] > w - 70:
                text = text[:-2]
            if text != self.text:
                text = text.rstrip() + "..."
            if self.progress is None:
                draw_icon(self, "upload", w / 2 - text_size(text, font)[0] / 2 - 16, h / 2,
                          c["ACCENT_TEXT"])
                self.create_text(w / 2 + 6, h / 2, text=text, fill=self.color or c["DIM"],
                                 font=font)
            else:
                self.create_text(w / 2, h / 2 - 2, text=text, fill=self.color or c["FG"],
                                 font=font)

    class Segmented(tk.Frame):
        """Buttons side by side; the chosen one is highlighted."""

        def __init__(self, parent, options, value, command=None, surface=None, min_width=84):
            surface = surface or surface_of(parent)
            super().__init__(parent, bg=surface)
            self.choice, self.on_change = value, command
            self.buttons = {}
            for v, text in options:
                b = Button(self, text, lambda v=v: self.select(v), min_width=min_width,
                           surface=surface, kind="accent" if v == value else "default")
                b.pack(side="left", padx=(0, 6))
                self.buttons[v] = b

        def select(self, value, notify=True):
            self.choice = value
            for v, b in self.buttons.items():
                b.configure(kind="accent" if v == value else "default")
            if notify and self.on_change:
                self.on_change(value)

    class ScrollFrame(tk.Frame):
        """Put the page's widgets in .body. A scrollbar shows only when they don't fit, and the
        mouse wheel scrolls while the pointer is anywhere over the page."""

        def __init__(self, parent, bg=None):
            bg = bg or surface_of(parent)
            super().__init__(parent, bg=bg)
            from cs2overlay.ui.qtk import ttk
            self.canvas = tk.Canvas(self, bg=bg, bd=0, highlightthickness=0)
            self.sb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
            self.canvas.configure(yscrollcommand=self._on_scroll)
            self.canvas.pack(side="left", fill="both", expand=True)
            self.body = tk.Frame(self.canvas, bg=bg)
            self._win = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
            self.body.bind("<Configure>", lambda e: self.canvas.configure(
                scrollregion=(0, 0, e.width, e.height)))
            self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(
                self._win, width=e.width))
            # One shared wheel handler for all scroll areas. (Each used to add its own and
            # never remove it, so every match page opened made the wheel a little slower.)
            _SCROLLERS.append(self)
            root = self.winfo_toplevel()
            if str(root) not in _WHEEL_BOUND:
                _WHEEL_BOUND.add(str(root))
                if sys.platform.startswith("win") or sys.platform == "darwin":
                    root.bind_all("<MouseWheel>", lambda e: _wheel_all(e, None), add="+")
                else:
                    root.bind_all("<Button-4>", lambda e: _wheel_all(e, -1), add="+")
                    root.bind_all("<Button-5>", lambda e: _wheel_all(e, 1), add="+")

        def _on_scroll(self, first, last):
            self.sb.set(first, last)
            if float(first) <= 0.0 and float(last) >= 1.0:
                self.sb.pack_forget()
            elif not self.sb.winfo_ismapped():
                self.sb.pack(side="right", fill="y", before=self.canvas)

        def _wheel(self, event, units=None):
            try:
                if not (self.winfo_exists() and self.winfo_ismapped()
                        and self.sb.winfo_ismapped()):
                    return
                under = self.winfo_containing(event.x_root, event.y_root)
            except tk.TclError:
                return
            while under is not None and under is not self:
                under = getattr(under, "master", None)
            if under is None:
                return  # the pointer is over another page or window
            if units is None:
                d = event.delta
                units = -int(d / 120) if sys.platform.startswith("win") else -d
                units = units or (1 if d < 0 else -1)
            self.canvas.yview_scroll(units * 3, "units")

    _SCROLLERS, _WHEEL_BOUND = [], set()

    def _wheel_all(event, units):
        for sf in list(_SCROLLERS):
            try:
                alive = sf.winfo_exists()
            except tk.TclError:
                alive = False
            if not alive:
                _SCROLLERS.remove(sf)  # its page was closed
                continue
            sf._wheel(event, units)

    class Checkbox(tk.Canvas):
        """A rounded tick box with a label, bound to a BooleanVar."""

        def __init__(self, parent, text, variable, command=None, surface=None):
            self.text, self.var, self.command = text, variable, command
            self.font_spec = (FONT, 10)
            w = text_size(text, self.font_spec)[0] + 30
            super().__init__(parent, width=w, height=26, bd=0, highlightthickness=0,
                             bg=surface or surface_of(parent), cursor="hand2")
            self.bind("<ButtonRelease-1>", self._toggle)
            self.draw()

        def _toggle(self, _e=None):
            self.var.set(not self.var.get())
            self.draw()
            if self.command:
                self.command()

        def draw(self):
            c = COLORS
            self.delete("all")
            on = bool(self.var.get())
            self.create_polygon(round_points(1, 5, 17, 21, 5), smooth=True,
                                fill=c["ACCENT"] if on else c["BTN"],
                                outline="" if on else c["BTN_ACTIVE"])
            if on:
                self.create_line(5, 13, 8, 17, 14, 9, fill="#ffffff", width=2,
                                 capstyle="round", joinstyle="round")
            self.create_text(26, 13, text=self.text, anchor="w", fill=c["FG"],
                             font=self.font_spec)

    class Toggle(tk.Canvas):
        """An on/off slider switch bound to a BooleanVar. The knob slides when clicked."""

        TW, TH = 40, 22

        def __init__(self, parent, variable, command=None, surface=None):
            self.var, self.command = variable, command
            super().__init__(parent, width=self.TW + 2, height=self.TH + 4, bd=0,
                             highlightthickness=0, bg=surface or surface_of(parent),
                             cursor="hand2")
            self.pos = 1.0 if self.var.get() else 0.0
            self._anim = None
            self.bind("<ButtonRelease-1>", self._toggle)
            self.draw()

        def _toggle(self, _e=None):
            self.var.set(not self.var.get())
            self._animate()
            if self.command:
                self.command()

        def _animate(self):
            if self._anim:
                self.after_cancel(self._anim)
                self._anim = None
            target = 1.0 if self.var.get() else 0.0
            step = 0.25 if target > self.pos else -0.25
            self.pos = max(0.0, min(1.0, self.pos + step))
            self.draw()
            if self.pos != target:
                self._anim = self.after(15, self._animate)

        def draw(self):
            c = COLORS
            self.delete("all")
            if self.pos != (1.0 if self.var.get() else 0.0) and not self._anim:
                self.pos = 1.0 if self.var.get() else 0.0
            x0, y0, x1, y1 = 1, 2, 1 + self.TW, 2 + self.TH
            track = mix(c["BTN"], c["ACCENT"], self.pos)
            edge = track if self.pos > 0.5 else c["BTN_ACTIVE"]
            knob = "#ffffff" if self.pos > 0.5 else c["DIM"]
            img = self._smooth_image(track, edge, knob)
            if img is not None:
                self._img = img  # keep a reference so Tk doesn't drop it
                self.create_image(x0, y0, image=img, anchor="nw")
                return
            # fallback without Pillow: a pill from two circles and a rectangle
            h = self.TH
            self.create_oval(x0, y0, x0 + h, y1, fill=edge, outline="")
            self.create_oval(x1 - h, y0, x1, y1, fill=edge, outline="")
            self.create_rectangle(x0 + h / 2, y0, x1 - h / 2, y1, fill=edge, outline="")
            self.create_oval(x0 + 1, y0 + 1, x0 + h - 1, y1 - 1, fill=track, outline="")
            self.create_oval(x1 - h + 1, y0 + 1, x1 - 1, y1 - 1, fill=track, outline="")
            self.create_rectangle(x0 + h / 2, y0 + 1, x1 - h / 2, y1 - 1, fill=track,
                                  outline="")
            r = self.TH // 2 - 3
            cx = x0 + 3 + r + (self.TW - 6 - 2 * r) * self.pos
            cy = (y0 + y1) / 2
            self.create_oval(cx - r, cy - r, cx + r, cy + r, outline="",
                             fill="#ffffff" if self.pos > 0.5 else c["DIM"])

        _cache = {}
        SS = 4  # draw 4x bigger, then shrink: smooth anti-aliased edges

        def _smooth_image(self, track, edge, knob):
            """The switch drawn with Pillow at 4x and scaled down. None if Pillow is missing."""
            key = (round(self.pos, 2), track, edge, knob, self["bg"])
            img = Toggle._cache.get(key)
            if img is not None:
                return img
            try:
                from PIL import Image, ImageDraw
                from cs2overlay.ui.qtk import ImageTk
            except Exception:
                return None
            ss, w, h = self.SS, self.TW, self.TH
            big = Image.new("RGB", (w * ss, h * ss), self["bg"])
            d = ImageDraw.Draw(big)
            d.rounded_rectangle((0, 0, w * ss - 1, h * ss - 1), radius=h * ss // 2, fill=edge)
            d.rounded_rectangle((ss, ss, w * ss - 1 - ss, h * ss - 1 - ss),
                                radius=h * ss // 2 - ss, fill=track)
            r = (h / 2 - 3) * ss
            cx = (3 * ss + r) + (w * ss - 6 * ss - 2 * r) * self.pos
            cy = h * ss / 2
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=knob)
            try:
                img = ImageTk.PhotoImage(big.resize((w, h), Image.LANCZOS), master=self)
            except Exception:
                return None
            Toggle._cache[key] = img
            return img

    _CLASSES = {"Checkbox": Checkbox, "Toggle": Toggle, "Button": Button, "NavItem": NavItem, "Segmented": Segmented,
                "ScrollFrame": ScrollFrame, "Card": Card, "StatTile": StatTile,
                "DropZone": DropZone}
    return _CLASSES


def Button(*args, **kwargs):
    return _classes()["Button"](*args, **kwargs)


def NavItem(*args, **kwargs):
    return _classes()["NavItem"](*args, **kwargs)


def Segmented(*args, **kwargs):
    return _classes()["Segmented"](*args, **kwargs)


def Checkbox(*args, **kwargs):
    return _classes()["Checkbox"](*args, **kwargs)


def Toggle(*args, **kwargs):
    return _classes()["Toggle"](*args, **kwargs)


def Card(*args, **kwargs):
    return _classes()["Card"](*args, **kwargs)


def StatTile(*args, **kwargs):
    return _classes()["StatTile"](*args, **kwargs)


def DropZone(*args, **kwargs):
    return _classes()["DropZone"](*args, **kwargs)


def mix(c1, c2, t):
    """Colour between c1 (t=0) and c2 (t=1). Colours are #rrggbb."""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def draw_icon(cv, name, x, y, color, size=16):
    """Simple line icons centred on (x, y): demos, player, gun, speeds, settings, upload, logo."""
    r = size / 2
    lw = 1.8
    if name == "demos":  # a stack of match rows
        for i, dy in enumerate((-5, 0, 5)):
            cv.create_oval(x - r, y + dy - 1.3, x - r + 2.6, y + dy + 1.3, fill=color, outline="")
            cv.create_line(x - r + 5, y + dy, x + r, y + dy, fill=color, width=lw,
                           capstyle="round")
    elif name == "gun":  # crosshair
        cv.create_oval(x - r + 2, y - r + 2, x + r - 2, y + r - 2, outline=color, width=lw)
        for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            cv.create_line(x + dx * (r - 4), y + dy * (r - 4), x + dx * (r + 1),
                           y + dy * (r + 1), fill=color, width=lw, capstyle="round")
    elif name == "speeds":  # gauge
        cv.create_arc(x - r, y - r + 2, x + r, y + r + 2, start=0, extent=180, style="arc",
                      outline=color, width=lw)
        cv.create_line(x, y + 2, x + r * 0.55, y - r * 0.45, fill=color, width=lw,
                       capstyle="round")
        cv.create_oval(x - 1.8, y + 0.2, x + 1.8, y + 3.8, fill=color, outline="")
    elif name == "settings":  # gear
        import math
        for i in range(8):
            a = i * math.pi / 4
            cv.create_line(x + math.cos(a) * (r - 4), y + math.sin(a) * (r - 4),
                           x + math.cos(a) * r, y + math.sin(a) * r, fill=color, width=2.4,
                           capstyle="round")
        cv.create_oval(x - r + 3, y - r + 3, x + r - 3, y + r - 3, outline=color, width=lw)
        cv.create_oval(x - 2, y - 2, x + 2, y + 2, outline=color, width=1.4)
    elif name == "player":  # head and shoulders
        cv.create_oval(x - 3.6, y - r + 1, x + 3.6, y - r + 8.2, outline=color, width=lw)
        cv.create_arc(x - r + 1.5, y + 0.5, x + r - 1.5, y + r * 2 - 1, start=0, extent=180,
                      style="arc", outline=color, width=lw)
    elif name == "upload":  # arrow into a tray
        cv.create_line(x, y + 2, x, y - r + 1, fill=color, width=lw, capstyle="round")
        cv.create_line(x - 4, y - r + 5, x, y - r + 1, x + 4, y - r + 5, fill=color, width=lw,
                       capstyle="round", joinstyle="round")
        cv.create_line(x - r + 1, y + 2, x - r + 1, y + r - 1, x + r - 1, y + r - 1,
                       x + r - 1, y + 2, fill=color, width=lw, joinstyle="round")
    elif name == "logo":  # crosshair on a rounded square of the given colour
        cv.create_polygon(round_points(x - r, y - r, x + r, y + r, 8), smooth=True,
                          fill=color, outline="")
        cv.create_oval(x - r + 7, y - r + 7, x + r - 7, y + r - 7, outline="#ffffff", width=2)
        for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            cv.create_line(x + dx * (r - 10), y + dy * (r - 10), x + dx * (r - 4),
                           y + dy * (r - 4), fill="#ffffff", width=2, capstyle="round")


def ScrollFrame(*args, **kwargs):
    return _classes()["ScrollFrame"](*args, **kwargs)


def colorref(hex_color):
    """#rrggbb -> the 0x00BBGGRR number Windows uses for colours."""
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return r | (g << 8) | (b << 16)


def style_titlebar(root, dark, caption=None, text=None, border=None):
    """Windows: dark or light title bar to match the theme. On Windows 11 the title bar is also
    painted in the app's own colour (caption), so it blends into the window like one surface,
    while keeping Windows' own buttons, snapping and resizing. Does nothing elsewhere."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        set_attr = ctypes.windll.dwmapi.DwmSetWindowAttribute
        value = ctypes.c_int(1 if dark else 0)
        for attribute in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new / old Windows 10 number)
            set_attr(hwnd, attribute, ctypes.byref(value), 4)
        # Windows 11 only (older Windows ignores these): 34 border, 35 caption, 36 caption text
        for attribute, color in ((34, border), (35, caption), (36, text)):
            if color:
                ref = ctypes.c_uint(colorref(color))
                set_attr(hwnd, attribute, ctypes.byref(ref), 4)
    except Exception:
        pass
    hide_caption(root)


def hide_caption(root):
    """Windows: hide the small icon and the name in the window's title bar. The taskbar and
    Alt+Tab still show both, and the minimise / maximise / close buttons stay."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        class WTA_OPTIONS(ctypes.Structure):
            _fields_ = [("flags", ctypes.c_uint32), ("mask", ctypes.c_uint32)]

        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        no_caption_no_icon = 0x1 | 0x2  # WTNCA_NODRAWCAPTION | WTNCA_NODRAWICON
        opts = WTA_OPTIONS(no_caption_no_icon, no_caption_no_icon)
        ctypes.windll.uxtheme.SetWindowThemeAttribute(hwnd, 1, ctypes.byref(opts),  # 1 = WTA_NONCLIENT
                                                      ctypes.sizeof(opts))
        # redraw the frame now (SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_FRAMECHANGED)
        ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x1 | 0x2 | 0x4 | 0x20)
    except Exception:
        pass
