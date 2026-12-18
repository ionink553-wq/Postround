"""
matchcards.py - the demo list on the Demos page, drawn as match cards.

Each card shows a banner for the map, WIN / LOSS / TIE with the final score, your rank
(Premier CS Rating or Competitive / Wingman rank, with what it became after the match), your
K / D / A, ADR, headshot % and hit rate, and the demo's status on the right.

The map banners are drawn by the app (a colour gradient per map). To use a picture instead,
right-click a card and choose "Choose picture for ...": save_map_picture() crops and shrinks it
and saves it as <map>.png in the "map_images" folder in the app's data folder. PNG or GIF files
put in that folder by hand work too; they are shrunk and cropped to fit. A second picture
named <map>_banner.png is used for the wide banner at the top of the match page (matchpage.py);
without it that banner uses <map>.png too. make_map_art.py draws a ready-made set of both.

The classes are built on first use so this file can be imported on a machine without a screen.
"""

import os
import sys
import zlib

from cs2overlay.ui import rankbadge
from cs2overlay.ui import widgets as ui
CARD_H = 96
BANNER_W = 156
IS_WINDOWS = sys.platform.startswith("win")

# our own colour pairs for the banners (top-left colour, bottom-right colour)
MAP_COLORS = {
    "de_dust2": ("#d2a35f", "#6e4320"), "de_mirage": ("#e0a86c", "#7c3226"),
    "de_inferno": ("#c95a3c", "#4e1d2c"), "de_nuke": ("#5b8fbd", "#1f2f45"),
    "de_ancient": ("#5a9a66", "#1b382f"), "de_anubis": ("#dcb963", "#2f6470"),
    "de_vertigo": ("#9cc0d6", "#33435d"), "de_overpass": ("#86a46f", "#33473f"),
    "de_train": ("#8a8d96", "#2f323c"), "cs_office": ("#a9b6c4", "#3d4654"),
    "cs_italy": ("#d9925a", "#5d4170"), "de_cache": ("#9fb06a", "#3c4a2a"),
}


def map_colors(name):
    """The banner colours of a map; unknown maps get a steady colour picked from the name."""
    name = (name or "").lower()
    if name in MAP_COLORS:
        return MAP_COLORS[name]
    import colorsys
    hue = (zlib.crc32(name.encode("utf-8")) % 360) / 360.0
    a = colorsys.hls_to_rgb(hue, 0.58, 0.45)
    b = colorsys.hls_to_rgb((hue + 0.08) % 1.0, 0.22, 0.45)
    return tuple("#%02x%02x%02x" % tuple(int(c * 255) for c in rgb) for rgb in (a, b))


def mix(c1, c2, t):
    """Colour between c1 (t=0) and c2 (t=1). Colours are #rrggbb."""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def fit_text(text, font, width):
    """text cut with '...' so it fits in width pixels."""
    return ui.fit_text(text, font, width)


STAT_MIN = {"Rank": 104, "K / D / A": 100, "ADR": 58, "HS %": 58, "Hit rate": 70}
RIGHT_W = 160  # status pill and size
DEL_W = 40  # the remove button at the right end of a card (shown on hover)


def result_left():
    return 14 + BANNER_W + 20


def stat_columns(width, labels):
    """[(label, x)] for the stats that fit in a card this wide, spread over the free room."""
    left = result_left() + 200
    room = max(0, width - left - RIGHT_W)
    shown, used = [], 0
    for label in labels:
        need = STAT_MIN.get(label, 70)
        if used + need > room:
            break
        shown.append(label)
        used += need
    if not shown:
        return []
    extra = (room - used) / len(shown)
    out, x = [], left
    for label in shown:
        out.append((label, x))
        x += STAT_MIN.get(label, 70) + extra
    return out


_IMAGES = {}
BANNER_H = CARD_H - 8 - 18
PICTURE_TYPES = [("Pictures", "*.png *.jpg *.jpeg *.bmp *.gif *.webp"), ("All files", "*.*")]


def save_map_picture(src, folder, map_name):
    """Copies a picture into the map_images folder as <map>.png, cropped to the banner's shape.
    Any common format works when Pillow is installed; without it only PNG and GIF.
    Returns the saved path. Raises ValueError with a readable reason."""
    if not map_name:
        raise ValueError("this demo's map is not known yet")
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, map_name.lower() + ".png")
    try:
        from PIL import Image, ImageOps
    except ImportError:
        Image = None
    if Image is not None:
        try:
            with Image.open(src) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im = ImageOps.fit(im, (BANNER_W * 2, BANNER_H * 2), Image.LANCZOS)
                # darken the lower part a little, so the map name written on it stays readable
                h = im.height
                mask = Image.new("L", im.size, 0)
                mask.putdata([int(150 * max(0.0, (y / h - 0.45) / 0.55))
                              for y in range(h) for _ in range(im.width)])
                im = Image.composite(Image.new("RGB", im.size, "#000000"), im, mask)
                im.save(dest)  # twice the banner size: shown at half size, so it stays sharp
        except Exception as exc:
            raise ValueError(f"could not open that picture ({exc})")
    else:
        ext = os.path.splitext(src)[1].lower()
        if ext not in (".png", ".gif"):
            raise ValueError("only PNG or GIF pictures work until Pillow is installed "
                             "(py -3.12 -m pip install pillow)")
        if ext == ".gif":
            dest = dest[:-4] + ".gif"
        import shutil
        shutil.copyfile(src, dest)
    for other in (".png", ".gif", "_banner.png", "_banner.gif"):  # only one picture per map
        path = os.path.join(folder, map_name.lower() + other)
        if path != dest and os.path.exists(path):
            os.remove(path)
    _IMAGES.clear()
    return dest


def remove_map_picture(folder, map_name):
    for ext in (".png", ".gif", "_banner.png", "_banner.gif"):
        path = os.path.join(folder or "", (map_name or "").lower() + ext)
        if map_name and os.path.exists(path):
            os.remove(path)
    _IMAGES.clear()


def has_map_picture(folder, map_name):
    return bool(folder and map_name) and any(
        os.path.exists(os.path.join(folder, map_name.lower() + e)) for e in (".png", ".gif"))


def map_image(folder, map_name, height):
    """A tk PhotoImage for the map from the user's map_images folder, or None."""
    if not folder or not map_name:
        return None
    for ext in (".png", ".gif"):
        path = os.path.join(folder, map_name.lower() + ext)
        if not os.path.exists(path):
            continue
        try:
            stamp = os.path.getmtime(path)
        except OSError:
            continue
        key = (path, height)
        hit = _IMAGES.get(key)
        if hit and hit[0] == stamp:
            return hit[1]
        img = None
        try:  # with Pillow: shrink smoothly and crop to the banner's exact shape
            from PIL import Image, ImageOps
            from cs2overlay.ui.qtk import ImageTk
            with Image.open(path) as im:
                img = ImageTk.PhotoImage(
                    ImageOps.fit(im.convert("RGB"), (BANNER_W, height), Image.LANCZOS))
        except Exception:
            img = None
        if img is None:
            try:  # without Pillow: shrink by a whole factor (the card hides what spills over)
                from cs2overlay.ui import qtk as tk
                img = tk.PhotoImage(file=path)
                factor = max(1, img.height() // height)
                if factor > 1:
                    img = img.subsample(factor, factor)
            except Exception:
                img = None
        _IMAGES[key] = (stamp, img)
        return img
    return None


_CLASSES = None


def _classes():
    global _CLASSES
    if _CLASSES is not None:
        return _CLASSES
    from cs2overlay.ui import qtk as tk

    FONT, BOLD = ui.FONT, ui.FONT_BOLD

    class MatchCard(tk.Canvas):
        def __init__(self, parent, owner, path):
            c = ui.COLORS
            super().__init__(parent, height=CARD_H, bd=0, highlightthickness=0, bg=c["BG"],
                             cursor="hand2")
            self.owner, self.path = owner, path
            self.view, self.hover, self.drawn = None, False, None
            self.del_hover = False  # the mouse is over the remove button
            self.bind("<Configure>", lambda e: self.draw())
            self.bind("<Enter>", lambda e: self._hover(True))
            self.bind("<Leave>", lambda e: self._hover(False))
            self.bind("<Motion>", self._motion)
            self.bind("<Button-1>", self._click)  # opens the match page, or removes the card
            self.bind("<Button-3>", lambda e: owner.menu(path, e))
            if sys.platform == "darwin":
                self.bind("<Button-2>", lambda e: owner.menu(path, e))
            owner.bind_wheel(self)

        def _hover(self, on):
            self.hover = on
            if not on:
                self.del_hover = False
            self.draw()

        def _del_box(self):
            """The remove button's square (x0, y0, x1, y1), centred in its lane on the right."""
            w, h = self.winfo_width(), CARD_H - 8
            size = 30
            x1 = w - 12
            y0 = h / 2 - size / 2
            return x1 - size, y0, x1, y0 + size

        def _on_del(self, x, y):
            x0, y0, x1, y1 = self._del_box()
            return x0 - 3 <= x <= x1 + 3 and y0 - 3 <= y <= y1 + 3

        def _motion(self, e):
            on = self._on_del(e.x, e.y)
            if on != self.del_hover:
                self.del_hover = on
                self.draw()

        def _click(self, e):
            if self._on_del(e.x, e.y):
                self.owner.delete(self.path)
            else:
                self.owner.open(self.path)

        def set_view(self, view):
            if view != self.view:
                self.view = view
                self.draw()

        # ---- drawing
        def draw(self):
            v = self.view
            w = self.winfo_width()
            if v is None or w < 50 or self.owner.paused:
                return
            selected = self.owner.selected == self.path
            key = (repr(v), w, selected, self.hover, self.del_hover)
            if key == self.drawn:
                return
            if not self.owner.in_view(self):
                return  # scrolled out of sight: drawn when it comes back (CardList._on_scroll)
            self.drawn = key
            c = ui.COLORS
            self.delete("all")
            h = CARD_H - 8  # 8 px gap below each card
            border = c["ACCENT"] if selected else c["BTN_ACTIVE"] if self.hover else c["PANEL"]
            self.create_polygon(ui.round_points(1, 1, w - 1, h, 14), smooth=True,
                                fill=c["PANEL"], outline="")

            # banner
            bx, by, bh = 14, 9, h - 18
            self._banner(bx, by, BANNER_W, bh, v, h)
            self.create_polygon(ui.round_points(1, 1, w - 1, h, 14), smooth=True,
                                fill="", outline=border, width=2 if selected else 1)

            # result stripe on the left edge
            stripe = {"win": c["GREEN"], "loss": c["RED"], "tie": c["AMBER"]}.get(
                v.get("result"), c["BORDER"])
            self.create_rectangle(1, 14, 5, h - 13, fill=stripe, outline="")

            # result block
            x = result_left()
            stats = list(v.get("stats") or [])
            if v.get("rank"):  # drawn as a badge, in the first stat column
                stats.insert(0, ("Rank", None, None))
            columns = stat_columns(w, [label for label, _, _ in stats])
            self._result_block(x, h, v, (columns[0][1] - 12) if columns else (w - RIGHT_W - 10))

            # stats
            for (label, value, tone), (_, sx) in zip(stats, columns):
                if label == "Rank":
                    self._rank(sx, h, v["rank"])
                    continue
                self.create_text(sx, h / 2 - 9, text=value, anchor="w",
                                 fill=c.get(tone, c["FG"]) if tone else c["FG"],
                                 font=(BOLD, 13))
                self.create_text(sx, h / 2 + 14, text=label, anchor="w", fill=c["DIM"],
                                 font=(FONT, 9))

            # status pill and size on the right, then the remove button (on hover)
            self._status(w - 16 - DEL_W, h, v)
            if self.hover:
                self._del_button()

        def _rank(self, x, h, rank):
            """Your rank badge, and below it what it became after the match."""
            c = ui.COLORS
            kind, before, after, change = rank
            rankbadge.draw(self, x, h / 2 - 9, kind, before or after, 9, surface=c["PANEL"])
            if before and change:
                word = "Rating" if kind == "premier" else "Rank"
                if kind != "premier":
                    note = f"{word}  {rankbadge.change_text(1 if change > 0 else -1)[0]} " \
                           f"{rankbadge.label(kind, after)}"
                else:
                    note = f"{word}  {rankbadge.change_text(change)}"
                self.create_text(x, h / 2 + 14, text=note, anchor="w", font=(FONT, 9),
                                 fill=c["GREEN"] if change > 0 else c["RED"])
            elif not before and after:
                self.create_text(x, h / 2 + 14, text="First rating", anchor="w",
                                 font=(FONT, 9), fill=c["DIM"])
            else:
                self.create_text(x, h / 2 + 14, text="Premier" if kind == "premier" else
                                 kind.title(), anchor="w", fill=c["DIM"], font=(FONT, 9))

        def _del_button(self):
            """A small bin icon; turns red under the mouse. Removes the card from the list
            (the .dem file stays on disk)."""
            c = ui.COLORS
            x0, y0, x1, y1 = self._del_box()
            hot = self.del_hover
            fill = mix(c["PANEL"], c["RED"], 0.22) if hot else c["BTN"]
            self.create_polygon(ui.round_points(x0, y0, x1, y1, 8), smooth=True,
                                fill=fill, outline="")
            ink = c["RED"] if hot else c["DIM"]
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            # lid with a handle, then the can with two grooves
            self.create_line(cx - 7, cy - 5, cx + 7, cy - 5, fill=ink, width=2)
            self.create_line(cx - 2.5, cy - 5, cx - 2.5, cy - 8, cx + 2.5, cy - 8, cx + 2.5,
                             cy - 5, fill=ink, width=2)
            self.create_polygon(cx - 5.5, cy - 3, cx + 5.5, cy - 3, cx + 4.5, cy + 8,
                                cx - 4.5, cy + 8, fill="", outline=ink, width=2)
            for gx in (cx - 1.8, cx + 1.8):
                self.create_line(gx, cy - 0.5, gx, cy + 5.5, fill=ink, width=1)

        def _banner(self, x, y, w, h, v, card_h):
            c = ui.COLORS
            img = map_image(self.owner.images_dir, v.get("map"), h)
            if img is not None:
                self.create_rectangle(x, y, x + w, y + h, fill="#000000", outline="")
                self.create_image(x + w / 2, y + h / 2, image=img)
                # the canvas has no clipping, so cover what spills past the banner
                right = x + w + max(0, img.width() - w)
                for box in ((2, 2, x, card_h), (x + w, 2, right, card_h),
                            (x, 2, x + w, y), (x, y + h, x + w, card_h)):
                    self.create_rectangle(*box, fill=c["PANEL"], outline="")
                self.create_rectangle(0, card_h, right + 1, CARD_H + 1, fill=c["BG"],
                                      outline="")
            else:
                c1, c2 = map_colors(v.get("map"))
                cols, rows = 24, 20
                slope = 0.6  # light bands lean to the right

                def shade(r):  # the lower half gets darker, so the name stays readable
                    f = (r + 0.5) / rows
                    return 0.0 if f < 0.45 else 0.5 * (f - 0.45) / 0.55

                for r in range(rows):
                    y0, y1 = y + h * r / rows, y + h * (r + 1) / rows
                    dark = shade(r)
                    for i in range(cols):  # gradient from the top-left colour to the other
                        x0 = x + w * i / cols
                        x1 = min(x + w, x + w * (i + 1) / cols + 1)
                        col = mix(c1, c2, (i + r * 0.6) / (cols - 1 + rows * 0.6))
                        self.create_rectangle(x0, y0, x1, min(y1 + 1, y + h),
                                              fill=mix(col, "#000000", dark), outline="")
                    for off, thick, strength in ((0.50, 26, 0.10), (0.69, 8, 0.07)):
                        sx = x + w * off

                        def at(yy):
                            return sx + (y + h - yy) * slope
                        pts = [at(y1), y1, at(y1) + thick, y1, at(y0) + thick, y0, at(y0), y0]
                        pts = [min(max(p, x), x + w) if k % 2 == 0 else p
                               for k, p in enumerate(pts)]
                        base = mix(c1, c2, off)
                        self.create_polygon(pts, outline="", fill=mix(
                            mix(base, "#ffffff", strength), "#000000", dark))
            label = v.get("map_label") or "Unknown map"
            font = (BOLD, 14)
            self.create_text(x + 11, y + h - 9, text=label, anchor="sw", fill="#000000",
                             font=font)
            self.create_text(x + 10, y + h - 10, text=label, anchor="sw", fill="#ffffff",
                             font=font)

        def _result_block(self, x, h, v, right):
            c = ui.COLORS
            result = v.get("result")
            title_y = h / 2 - 16
            if v.get("score") is not None:
                word, tone = {"win": ("WIN", "GREEN"), "loss": ("LOSS", "RED"),
                              "tie": ("TIE", "AMBER")}.get(result, ("", "FG"))
                mine, theirs = v["score"]
                cx = x
                if word:
                    self.create_text(cx, title_y, text=word, anchor="w", fill=c[tone],
                                     font=(BOLD, 18))
                    cx += ui.text_size(word, (BOLD, 18))[0] + 12
                if result:
                    self.create_text(cx, title_y, text=f"{mine} : {theirs}", anchor="w",
                                     fill=c["FG"], font=(BOLD, 18))
                else:  # nobody to take the side of: show it as T : CT
                    self.create_text(cx, title_y, text=f"T {mine} : {theirs} CT", anchor="w",
                                     fill=c["FG"], font=(BOLD, 18))
            else:
                self.create_text(x, title_y, text=v.get("headline", ""), anchor="w",
                                 fill=c[v.get("headline_tone", "DIM")], font=(BOLD, 12))
            room = max(80, right - x)
            self.create_text(x, h / 2 + 8, text=fit_text(v.get("line2", ""), (FONT, 9), room),
                             anchor="w", fill=c[v.get("line2_tone", "DIM")], font=(FONT, 9))
            self.create_text(x, h / 2 + 25, text=fit_text(v.get("name", ""), (FONT, 8), room),
                             anchor="w", fill=c["DIM"], font=(FONT, 8))

        def _status(self, right, h, v):
            c = ui.COLORS
            text, tone = v.get("status", ("", "DIM"))
            font = (BOLD, 9)
            tw, th = ui.text_size(text, font)
            pw, ph = tw + 22, th + 8
            x0, y0 = right - pw, h / 2 - 12 - ph / 2
            color = c.get(tone, c["DIM"])
            self.create_polygon(ui.round_points(x0, y0, right, y0 + ph, ph / 2), smooth=True,
                                fill=mix(c["PANEL"], color, 0.16), outline="")
            self.create_text(x0 + pw / 2, y0 + ph / 2, text=text, fill=color, font=font)
            moving = v.get("moving")  # bad moments: bursts with a shot fired while moving
            if moving is None:
                self.create_text(right, h / 2 + 14, text=v.get("side", ""), anchor="e",
                                 fill=c["DIM"], font=(FONT, 9))
                return
            self.create_text(right, h / 2 + 11, anchor="e", font=(BOLD, 9),
                             text=f"{moving} moving shot{'s' if moving != 1 else ''}"
                             if moving else "no moving shots",
                             fill=c["RED"] if moving else c["GREEN"])
            self.create_text(right, h / 2 + 28, text=v.get("side", ""), anchor="e",
                             fill=c["DIM"], font=(FONT, 8))

    class CardList(tk.Frame):
        """A scrolling list of MatchCards. on_open(path) on click, on_delete(path) on Del."""

        def __init__(self, parent, on_open=None, on_delete=None, images_dir=None, on_menu=None):
            c = ui.COLORS
            super().__init__(parent, bg=c["BG"])
            self.on_open, self.on_delete, self.images_dir = on_open, on_delete, images_dir
            self.on_menu = on_menu
            self.selected, self.cards, self.order = None, {}, []
            self.paused = False  # True while the match page covers the list: no redraws
            self.canvas = tk.Canvas(self, bg=c["BG"], bd=0, highlightthickness=0,
                                    takefocus=1)
            from cs2overlay.ui.qtk import ttk
            self.sb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
            self.canvas.configure(yscrollcommand=self._on_scroll)
            self.canvas.pack(side="left", fill="both", expand=True)
            self.inner = tk.Frame(self.canvas, bg=c["BG"])
            self.window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
            self.inner.bind("<Configure>", lambda e: self.canvas.configure(
                scrollregion=self.canvas.bbox("all")))
            self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(
                self.window, width=e.width))
            self.empty = tk.Label(self.inner, text="", bg=c["BG"], fg=c["DIM"],
                                  font=(FONT, 10), pady=30)
            for widget in (self.canvas, self.inner, self.empty):
                self.bind_wheel(widget)
            self.canvas.bind("<Delete>", lambda e: self._delete())

        def in_view(self, card):
            """True when the card is (nearly) inside the visible part of the list."""
            try:
                top = self.canvas.canvasy(0)
                bottom = top + self.canvas.winfo_height()
                y = card.winfo_y()
            except tk.TclError:
                return True
            return y + CARD_H > top - CARD_H and y < bottom + CARD_H

        def _on_scroll(self, first, last):
            for card in self.cards.values():  # cards that scrolled into view get drawn now
                card.draw()  # (does nothing for a card that is already up to date)
            self.sb.set(first, last)
            if float(first) <= 0.0 and float(last) >= 1.0:
                self.sb.pack_forget()  # everything fits: no scrollbar
            elif not self.sb.winfo_ismapped():
                self.sb.pack(side="right", fill="y", before=self.canvas)

        def bind_wheel(self, widget):
            if IS_WINDOWS or sys.platform == "darwin":
                widget.bind("<MouseWheel>", self._wheel)
            else:
                widget.bind("<Button-4>", lambda e: self._scroll(-1))
                widget.bind("<Button-5>", lambda e: self._scroll(1))

        def _wheel(self, event):
            step = -event.delta / 120 if IS_WINDOWS else -event.delta
            self._scroll(int(step) or (1 if event.delta < 0 else -1))

        def _scroll(self, units):
            if self.sb.winfo_ismapped():
                self.canvas.yview_scroll(units * 2, "units")

        # ---- selection
        def select(self, path):
            old, self.selected = self.selected, path
            for p in (old, path):
                if p in self.cards:
                    self.cards[p].draw()
            self.canvas.focus_set()

        def open(self, path):
            self.select(path)
            if self.on_open:
                self.on_open(path)

        def menu(self, path, event):
            self.select(path)
            if self.on_menu:
                self.on_menu(path, event)

        def pause(self, on):
            """Stops redrawing the cards while they are hidden; catches up when shown again."""
            self.paused = on
            if not on:
                for card in self.cards.values():
                    card.draw()

        def redraw_all(self):
            for card in self.cards.values():
                card.drawn = None
                card.draw()

        def _delete(self):
            if self.selected and self.on_delete:
                self.on_delete(self.selected)

        def delete(self, path):
            """The remove button on a card."""
            if self.on_delete:
                self.on_delete(path)

        def remove(self, path):
            card = self.cards.pop(path, None)
            if card is not None:
                card.destroy()
            self.order = [p for p in self.order if p != path]
            if self.selected == path:
                self.selected = None

        # ---- contents
        def set_items(self, views, empty_text="No demos yet."):
            """views: one dict per demo, in the order to show them (see AppWindow.card_view)."""
            wanted = [v["path"] for v in views]
            for gone in [p for p in self.cards if p not in set(wanted)]:
                self.remove(gone)
            for v in views:
                card = self.cards.get(v["path"])
                if card is None:
                    card = self.cards[v["path"]] = MatchCard(self.inner, self, v["path"])
                card.set_view(v)
            if wanted != self.order:
                for p in self.order:
                    if p in self.cards:
                        self.cards[p].pack_forget()
                for p in wanted:
                    self.cards[p].pack(fill="x")
                self.order = wanted
            if views:
                self.empty.pack_forget()
            else:
                self.empty.config(text=empty_text)
                if not self.empty.winfo_ismapped():
                    self.empty.pack(fill="x")

    _CLASSES = {"MatchCard": MatchCard, "CardList": CardList}
    return _CLASSES


def CardList(*args, **kwargs):
    return _classes()["CardList"](*args, **kwargs)
