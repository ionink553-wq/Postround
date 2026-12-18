"""
ratingview.py - drawing for the 0-100 ratings (ratings.py): used by the match page and the
Player stats page.

  RatingCard(parent, title, surface)   a rounded card: a ring with the score, the title, a short
                                       note, then one row per part (name, value, a bar)
      .set(rating, note="", trend=None)   rating = ratings.compute(...)[key]; trend = +n / -n
                                          shown as an arrow next to the score
  draw_swings(canvas, swings, history, team)
                                       bars up / down for the win % a player added or cost in
                                       each round

Plain Tkinter canvas drawing (arcs and polygons), so no Pillow is needed.
"""

from cs2overlay.ui import widgets as ui
FONT, BOLD = ui.FONT, ui.FONT_BOLD
HEAD_H = 104
ROW_H = 24


def tone(score):
    c = ui.COLORS
    if score is None:
        return c["DIM"]
    return c["RED"] if score < 35 else c["AMBER"] if score < 55 else c["GREEN"]


def _mix(a, b, t):
    try:
        from cs2overlay.ui import matchcards
        return matchcards.mix(a, b, t)
    except Exception:
        return b


def _classes():
    from cs2overlay.ui import qtk as tk

    class RatingCard(tk.Canvas):
        def __init__(self, parent, title, surface=None):
            c = ui.COLORS
            super().__init__(parent, height=HEAD_H, bd=0, highlightthickness=0,
                             bg=surface or c["BG"])
            self.title, self.rating, self.note, self.trend = title, None, "", None
            self.bind("<Configure>", lambda e: self.draw())

        def set(self, rating, note="", trend=None):
            self.rating, self.note, self.trend = rating, note, trend
            parts = (rating or {}).get("parts") or []
            self.configure(height=HEAD_H + ROW_H * len(parts) + (14 if parts else 0))
            self.draw()

        def draw(self):
            c = ui.COLORS
            w, h = self.winfo_width(), int(self.cget("height"))
            self.delete("all")
            if w < 60:
                return
            self.create_polygon(ui.round_points(0, 0, w - 1, h - 1, 14), smooth=True,
                                fill=c["PANEL"], outline="")
            r = self.rating or {}
            score = r.get("score")
            col = tone(score)
            # ring
            cx, cy, rad = 54, 54, 34
            self.create_oval(cx - rad, cy - rad, cx + rad, cy + rad,
                             outline=_mix(c["PANEL"], c["FG"], 0.08), width=8)
            if score:
                self.create_arc(cx - rad, cy - rad, cx + rad, cy + rad, start=90,
                                extent=-359.9 * score / 100, style="arc", outline=col, width=8)
            self.create_text(cx, cy, text="-" if score is None else str(score), fill=c["FG"],
                             font=(BOLD, 20))
            x = 108
            self.create_text(x, 34, text=self.title.upper(), anchor="w", fill=c["DIM"],
                             font=(BOLD, 9))
            word = "No data" if score is None else ratings_word(score)
            self.create_text(x, 58, text=word, anchor="w", fill=col, font=(BOLD, 14))
            if self.trend is not None and score is not None:
                t = self.trend
                arrow = "▲" if t > 0 else "▼" if t < 0 else "■"
                tc = c["GREEN"] if t > 0 else c["RED"] if t < 0 else c["DIM"]
                wx = x + ui.text_size(word, (BOLD, 14))[0] + 12
                self.create_text(wx, 58, text=f"{arrow} {abs(t)}", anchor="w", fill=tc,
                                 font=(BOLD, 10))
            if self.note:
                note = self.note
                font = (FONT, 9)
                while note and ui.text_size(note, font)[0] > w - x - 12:
                    note = note[:-2] + "…" if len(note) > 2 else ""
                self.create_text(x, 80, text=note, anchor="w", fill=c["DIM"], font=font)
            # parts
            y = HEAD_H + 4
            bar_w = max(40, min(110, (w - 32) * 0.28))
            bx1 = w - 16 - 28 - bar_w  # 28 px after the bar for the part's score
            for pt in r.get("parts") or []:
                ps = pt.get("score")
                missing = ps is None
                fg = c["DIM"] if missing else c["FG"]
                value = pt.get("value") or ""
                vw = ui.text_size(value, (FONT, 9))[0] if value else 0
                room = bx1 - 12 - (vw + 10 if value else 0) - 16
                label = f"{pt['label']}  ·  {pt['weight']}%"
                if ui.text_size(label, (FONT, 9))[0] > room:
                    label = pt["label"]
                while len(label) > 3 and ui.text_size(label, (FONT, 9))[0] > room:
                    label = label[:-2].rstrip() + "…"
                self.create_text(16, y + ROW_H / 2, text=label, anchor="w", fill=fg,
                                 font=(FONT, 9))
                if value:
                    self.create_text(bx1 - 12, y + ROW_H / 2, text=value, anchor="e",
                                     fill=c["DIM"], font=(FONT, 9))
                self.create_text(w - 16, y + ROW_H / 2, text="-" if missing else str(ps),
                                 anchor="e", fill=c["DIM"] if missing else tone(ps),
                                 font=(BOLD, 9))
                by = y + ROW_H / 2
                self.create_polygon(ui.round_points(bx1, by - 3, bx1 + bar_w, by + 3, 3),
                                    smooth=True, fill=_mix(c["PANEL"], c["FG"], 0.08),
                                    outline="")
                if not missing and ps > 0:
                    self.create_polygon(
                        ui.round_points(bx1, by - 3, bx1 + max(6, bar_w * ps / 100), by + 3, 3),
                        smooth=True, fill=tone(ps), outline="")
                if missing:
                    self.create_text(bx1 + bar_w / 2, by, text="not enough data",
                                     fill=c["DIM"], font=(FONT, 7))
                    # (left out of the score, the other parts fill in)
                y += ROW_H

    return {"RatingCard": RatingCard}


def ratings_word(score):
    if score >= 80:
        return "Excellent"
    if score >= 65:
        return "Great"
    if score >= 55:
        return "Good"
    if score >= 45:
        return "Average"
    if score >= 35:
        return "Below average"
    return "Poor"


def RatingCard(*args, **kwargs):
    return _classes()["RatingCard"](*args, **kwargs)


def draw_swings(cv, swings, history, team):
    """Bars for each round's win % swing (positive up in green, negative down in red)."""
    c = ui.COLORS
    w, h = cv.winfo_width(), int(cv.cget("height"))
    cv.delete("all")
    if w < 100 or not swings:
        return
    top, bottom, left = 16, h - 20, 40
    mid = (top + bottom) / 2
    peak = max(25.0, max(abs(v) for v in swings))
    for v in (peak, 0, -peak):
        y = mid - (mid - top) * v / peak
        cv.create_line(left, y, w, y, fill=c["BORDER"], dash=(2, 4) if v else ())
        cv.create_text(left - 6, y, text=f"{v:+.0f}%" if v else "0", anchor="e",
                       fill=c["DIM"], font=(FONT, 8))
    n = len(swings)
    slot = (w - left - 4) / n
    bw = max(3, min(26, slot * 0.66))
    for i, v in enumerate(swings):
        cx = left + 4 + slot * (i + 0.5)
        won = i < len(history) and history[i].get("winner") == team
        if v:
            y = mid - (mid - top) * v / peak
            y1, y2 = (y, mid) if v > 0 else (mid, y)
            r = min(4, bw / 2, (y2 - y1) / 2)
            fill = c["GREEN"] if v > 0 else c["RED"]
            if not won:
                fill = _mix(c["PANEL"], fill, 0.55)
            cv.create_polygon(ui.round_points(cx - bw / 2, y1, cx + bw / 2, y2, max(0.5, r)),
                              smooth=True, fill=fill, outline="")
            if slot >= 24:
                cv.create_text(cx, y1 - 7 if v > 0 else y2 + 7, text=f"{v:+.0f}",
                               fill=c["DIM"], font=(FONT, 7))
        if slot >= 14 or (i + 1) % 5 == 0:
            cv.create_text(cx, bottom + 10, text=str(i + 1), fill=c["DIM"], font=(FONT, 8))
    cv.create_text(w - 4, 4, text="bright = round won", anchor="ne", fill=c["DIM"],
                   font=(FONT, 8))
