"""
matchpage.py - the match page: opens when a demo card is clicked.

  header      map banner, final score and result from your point of view
  rounds      who won each round and how (elimination, bomb, defuse, time)
  scoreboard  both teams, four views: Ratings (the 0-100 Utility / Aim / Positioning ratings
              from ratings.py), Overview (K, D, A, +/-, ADR, HS%, KAST, rating), Utility
              (flashes, grenade damage, wasted and unused grenades, enemies blocked by smokes) and Opening duels (the
              first fight of each round) and Unusual stats (numbers far outside normal, plus the
              player's public Steam profile; see suspicion.py). Players with many unusual stats
              get a marker on every view. Each name has the player's rank badge (Premier CS
              Rating or Competitive / Wingman rank) when the demo has ranks. Click a player
              to see them below.
  player      rank (before and after the match, what was at stake, wins), ratings (a card per rating with the parts it is made of), aim (accuracy, head accuracy, pre-aim, time to damage), opening duels, utility,
              smokes (what each one blocked), impact (trades, multi-kills, KAST), damage per round,
              the win % they added or cost each round (Positioning)
              and bad moments
              (shots while moving, missed sprays) grouped by round. Clicking a bad moment
              copies a demo_gototick command to paste in the CS2 console.

The numbers come from stats.json (matchstats.py). If a demo doesn't have one yet it is built
in the background while the page shows a short message.
"""

import os
import threading

from cs2overlay.stats import badmoments
from cs2overlay.parsing import matchinfo
from cs2overlay.stats import matchstats
from cs2overlay.ui import matchcards
from cs2overlay.stats import ratings
from cs2overlay.stats import suspicion
from cs2overlay.steam import profiles
from cs2overlay.ui import rankbadge
from cs2overlay.ui import ratingview
from cs2overlay.ui import widgets as ui
FONT, BOLD = ui.FONT, ui.FONT_BOLD
PAD = 26
ROW_H = 34
HEAD_H = 30
BOX = 24          # one round in the round history
BOX_GAP = 4
HALF = 12         # rounds in a half (MR12)

COLUMNS = (  # key, title, width, how to show it
    ("k", "K", 44, str), ("d", "D", 44, str), ("a", "A", 44, str),
    ("diff", "+/-", 52, lambda v: f"{v:+d}" if v else "0"),
    ("adr", "ADR", 58, lambda v: f"{v:.0f}"),
    ("hs_pct", "HS%", 56, lambda v: f"{v}%"),
    ("kast", "KAST", 60, lambda v: "-" if v is None else f"{v}%"),
    ("rating", "RATING", 70, lambda v: f"{v:.2f}"),
)


def _pct(v):
    return "-" if v is None else f"{v}%"


UTIL_COLUMNS = (
    ("flashed", "FLASHED", 72, str), ("flash_assists", "FA", 44, str),
    ("blind_time", "BLIND", 62, lambda v: f"{v:.0f}s"),
    ("util_dmg", "NADE DMG", 80, str), ("nades", "THROWN", 66, str),
    ("wasted", "NO EFFECT", 80, str), ("unused", "UNUSED", 66, str),
    ("smoke_enemies", "BLOCKED", 70, str),
    ("smoke_denied", "DENIED", 62, lambda v: f"{v:.0f}s"),
)
OPEN_COLUMNS = (
    ("entry_att", "DUELS", 60, str), ("entry_k", "WON", 50, str), ("entry_d", "LOST", 50, str),
    ("entry_pct", "WIN %", 62, _pct),
    ("entry_t_txt", "T SIDE", 64, str), ("entry_ct_txt", "CT SIDE", 64, str),
    ("entry_wins", "RND WON", 72, str),
)
RATE_COLUMNS = (
    ("r_utility", "UTILITY", 84, str), ("r_aim", "AIM", 64, str),
    ("r_pos", "POSITIONING", 110, str),
    ("rating", "RATING", 76, lambda v: f"{v:.2f}"),
)
SUS_COLUMNS = (  # values are (text, level) pairs from suspicion.judge
    ("u_reaction", "REACTION", 84, None), ("u_headshots", "HEAD ACC", 76, None),
    ("u_accuracy", "FIGHT ACC", 80, None), ("u_snaps", "SNAPS", 60, None),
    ("u_hidden", "HIDDEN AIM", 92, None), ("u_odd_kills", "SMOKE/WALL", 92, None),
    ("u_profile", "PROFILE", 104, None), ("u_score", "UNUSUAL", 80, None),
)
VIEWS = (("overview", "Overview"), ("ratings", "Ratings"), ("utility", "Utility"),
         ("openings", "Opening duels"), ("unusual", "Unusual stats"))
VIEW_COLUMNS = {"overview": COLUMNS, "ratings": RATE_COLUMNS, "utility": UTIL_COLUMNS,
                "openings": OPEN_COLUMNS, "unusual": SUS_COLUMNS}
MOMENT_KINDS = {  # kind -> (chip text, order in the list)
    "snap": ("SNAP", 0), "hidden": ("HIDDEN AIM", 1), "smoke_kill": ("SMOKE KILL", 2),
    "wall_kill": ("WALLBANG", 3), "blind_kill": ("FLASHED KILL", 4), "fast": ("FAST HIT", 5)}
MAX_MOMENTS = 14


def add_ranks(stats, info):
    """Copies the ranks from match.json (matchinfo) into stats.json's players. Returns the
    match's kind of rank, or None when the demo has none."""
    if not info or not info.get("ranked"):
        return None
    for sid, p in stats["players"].items():
        q = (info.get("players") or {}).get(sid) or {}
        for key in ("rank_kind", "rank", "wins", "if_win", "if_loss", "rank_after",
                    "rank_change", "wins_after"):
            if key in q:
                p[key] = q[key]
        p.setdefault("rank_kind", info["ranked"])
    return info["ranked"]


def judge_all(stats, profile_map, match_time):
    """Adds p["sus"] (suspicion.judge) and the u_* table cells to every player."""
    lobby = list(stats["players"].values())
    for sid, p in stats["players"].items():
        j = suspicion.judge(p, lobby, profile_map.get(sid), match_time)
        p["sus"] = j
        for ch in j["checks"]:
            p["u_" + ch["key"]] = (ch["value"] if ch["enough"] else "-", ch["level"])
        prof = j["profile"]
        p["u_profile"] = (prof["label"] if prof else "-", prof["level"] if prof else 0)
        if j["banned_after"]:
            p["u_profile"] = ("Banned later", 2)
        p["u_score"] = (str(j["score"]), j["level"])


def derive(p):
    """Adds the totals the tables show (from the saved numbers) to one player's dict."""
    thrown = p.get("thrown") or {}
    p["nades"] = sum(thrown.values())
    p["wasted"] = p.get("flash_wasted", 0) + p.get("he_wasted", 0) + p.get("molly_wasted", 0)
    ek, ed = p.get("entry_k", 0), p.get("entry_d", 0)
    p["entry_att"] = ek + ed
    p["entry_pct"] = round(100 * ek / (ek + ed)) if ek + ed else None
    t, ct = p.get("entry_t") or [0, 0], p.get("entry_ct") or [0, 0]
    p["entry_t_txt"], p["entry_ct_txt"] = f"{t[0]}-{t[1]}", f"{ct[0]}-{ct[1]}"
    p.setdefault("smoke_enemies", 0)
    p.setdefault("smoke_denied", 0.0)
    r = ratings.compute(p)
    p["ratings"] = r
    p["r_utility"], p["r_aim"], p["r_pos"] = (r["utility"]["score"], r["aim"]["score"],
                                              r["positioning"]["score"])
    return p


_JOBS = {}            # out_dir -> thread building its stats.json
_JOBS_LOCK = threading.Lock()


def start_stats(demo, out_dir):
    """Builds stats.json in the background (once per demo at a time)."""
    with _JOBS_LOCK:
        job = _JOBS.get(out_dir)
        if job is not None and job.is_alive():
            return

        def run():
            try:
                matchstats.stats_for_demo(demo, out_dir)
            except Exception as exc:
                print(f"could not work out the match stats: {exc}")
                try:
                    with open(os.path.join(out_dir, matchstats.STATS_FILE), "w") as f:
                        f.write("{}")
                except OSError:
                    pass

        job = threading.Thread(target=run, daemon=True)
        _JOBS[out_dir] = job
        job.start()


def busy(out_dir):
    job = _JOBS.get(out_dir)
    return job is not None and job.is_alive()


def pretty_weapon(weapon):
    try:
        from cs2overlay.overlay import overlay
        return overlay.pretty(weapon)
    except Exception:
        return weapon


def rating_tone(r):
    return "GREEN" if r >= 1.1 else "RED" if r < 0.9 else None


# ------------------------------------------------------------------ pictures (Pillow)
_BANNERS = {}  # finished banners by size, map and picture, so going back to a size is instant
_SOURCES = {}  # (picture path, file time) -> the decoded picture, so it is read from disk once


def banner_image(width, height, map_name, images_dir, bg):
    """The header banner as a PhotoImage: the user's map picture or our gradient, rounded
    corners, darker on the left so the writing stays readable. None without Pillow."""
    try:
        from PIL import Image, ImageDraw, ImageOps
        from cs2overlay.ui.qtk import ImageTk
    except Exception:
        return None
    width, height = max(40, int(width)), max(40, int(height))
    path, stamp = None, None
    # a wide <map>_banner picture if there is one, else the card picture <map>.png
    for ext in ("_banner.png", "_banner.gif", ".png", ".gif"):
        p = os.path.join(images_dir or "", (map_name or "").lower() + ext)
        if images_dir and map_name and os.path.exists(p):
            path = p
            try:
                stamp = os.path.getmtime(p)
            except OSError:
                stamp = None
            break
    key = (width, height, map_name, path, stamp, bg)
    done = _BANNERS.get(key)
    if done is not None:
        return done
    pic = None
    if path is not None:
        try:
            src = _SOURCES.get((path, stamp))
            if src is None:
                with Image.open(path) as im:
                    src = im.convert("RGB")
                _SOURCES.clear()  # keep only the newest picture
                _SOURCES[(path, stamp)] = src
            pic = ImageOps.fit(src, (width, height), Image.LANCZOS)
        except Exception:
            pic = None
    if pic is None:
        c1, c2 = matchcards.map_colors(map_name)
        small = Image.new("RGB", (32, 8))
        a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
        for x in range(32):
            for y in range(8):
                t = min(1.0, (x / 31) * 0.8 + (y / 7) * 0.35)
                small.putpixel((x, y), tuple(round(p + (q - p) * t) for p, q in zip(a, b)))
        pic = small.resize((width, height), Image.BICUBIC)
    # darken towards the left and the bottom for the text
    # strongest on the left (map name) with a lighter touch on the right (score)
    shade = Image.linear_gradient("L").rotate(-90).resize((width, height))
    shade = shade.point(lambda v: int(45 + 115 * (v / 255) ** 1.6))
    pic = Image.composite(Image.new("RGB", pic.size, "#000000"), pic, shade)
    # rounded corners, drawn 3x bigger for smooth edges
    ss = 3
    mask = Image.new("L", (width * ss, height * ss), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, width * ss - 1, height * ss - 1),
                                           radius=16 * ss, fill=255)
    mask = mask.resize((width, height), Image.LANCZOS)
    out = Image.new("RGB", (width, height), bg)
    out.paste(pic, (0, 0), mask)
    img = ImageTk.PhotoImage(out)
    if len(_BANNERS) >= 6:
        _BANNERS.pop(next(iter(_BANNERS)))
    _BANNERS[key] = img
    return img


_PLAIN = {}  # (path, mtime, zoom, subsample) -> PhotoImage, so resizing stays quick
_RATIOS = sorted({(a / b, a, b) for a in range(1, 9) for b in range(1, 5)})


def plain_banner(map_name, images_dir, width, height):
    """Without Pillow: the map picture as a plain tk PhotoImage, scaled (by a simple fraction
    such as 3/4) so it covers the whole banner; the canvas cuts off what spills over.
    None if there is no picture."""
    if not images_dir or not map_name:
        return None
    from cs2overlay.ui import qtk as tk
    for ext in ("_banner.png", "_banner.gif", ".png", ".gif"):
        path = os.path.join(images_dir, map_name.lower() + ext)
        if not os.path.exists(path):
            continue
        try:
            stamp = os.path.getmtime(path)
            src = _PLAIN.get((path, stamp, 1, 1))
            if src is None:
                src = _PLAIN[(path, stamp, 1, 1)] = tk.PhotoImage(file=path)
            need = max(width / src.width(), height / src.height())
            _r, a, b = next((r for r in _RATIOS if r[0] >= need), _RATIOS[-1])
            key = (path, stamp, a, b)
            img = _PLAIN.get(key)
            if img is None:
                img = src.zoom(a, a) if a > 1 else src
                img = img.subsample(b, b) if b > 1 else img
                _PLAIN[key] = img
            return img
        except Exception as exc:
            print(f"could not show the map picture {path}: {exc}")
    return None


def _round_corners(cv, w, h, r, bg):
    """Paints the four corners outside a rounded rectangle in the page colour."""
    import math
    for cx, cy, x0, y0, a0 in ((r, r, 0, 0, 180), (w - r, r, w, 0, 270),
                               (w - r, h - r, w, h, 0), (r, h - r, 0, h, 90)):
        pts = [x0, y0]
        for i in range(9):
            a = math.radians(a0 + i * 90 / 8)
            pts += [cx + r * math.cos(a), cy + r * math.sin(a)]
        cv.create_polygon(*pts, fill=bg, outline="")


# ------------------------------------------------------------------ the page
def _classes():
    from cs2overlay.ui import qtk as tk

    class MatchPage(tk.Frame):
        """The whole match page. on_back() returns to the demos; on_use(path) loads it in the
        overlay."""

        def __init__(self, parent, entry, out_dir, my_ids, images_dir, on_back, on_use=None,
                     date_text=""):
            c = ui.COLORS
            super().__init__(parent, bg=c["BG"])
            self.entry, self.out_dir, self.my_ids = entry, out_dir, list(my_ids or [])
            self.images_dir, self.on_back, self.on_use = images_dir, on_back, on_use
            self.date_text = date_text
            self.stats, self.selected, self.me = None, None, None
            self.ranked = None
            self.bad, self.bad_filter = None, "all"
            self.view = "overview"
            self._banner_img = None

            top = tk.Frame(self, bg=c["BG"])
            top.pack(fill="x", padx=PAD, pady=(18, 12))
            ui.Button(top, "‹  Back to demos", on_back, surface=c["BG"]).pack(side="left")
            if on_use:
                ui.Button(top, "Use in overlay", lambda: on_use(entry["path"]), kind="accent",
                          surface=c["BG"]).pack(side="right")

            self.scroll = ui.ScrollFrame(self, bg=c["BG"])
            self.scroll.pack(fill="both", expand=True)
            body = self.body = self.scroll.body

            self.banner = tk.Canvas(body, height=128, bd=0, highlightthickness=0, bg=c["BG"])
            self.banner.pack(fill="x", padx=PAD)
            self.banner.bind("<Configure>", lambda e: self._banner_soon())
            self._banner_after = None

            self.content = tk.Frame(body, bg=c["BG"])
            self.content.pack(fill="both", expand=True)
            self.load()

        # ---- data
        def load(self):
            stats = matchstats.read(self.out_dir) if self.out_dir else None
            if stats is not None:
                for p in stats["players"].values():
                    derive(p)
                self.stats = stats
                self.ranked = add_ranks(stats, matchinfo.read(self.out_dir))
                self._judge()
                try:
                    speeds = os.path.join(os.path.dirname(self.out_dir), "weapon_speeds.json")
                    self.bad = badmoments.read(self.out_dir, speeds)
                except Exception as exc:
                    print(f"could not find the bad moments: {exc}")
                    self.bad = None
                ids = set(self.my_ids)
                self.me = next((s for s in stats["players"] if s in ids), None)
                if self.selected not in stats["players"]:
                    self.selected = self.me or self._best()
                self.draw_banner()
                self.build_content()
                return
            for w in self.content.winfo_children():
                w.destroy()
            c = ui.COLORS
            if self.out_dir and matchstats.failed(self.out_dir) and not busy(self.out_dir):
                text = "Couldn't work out the stats for this demo."
            else:
                text = "Working out the match stats ... this takes a few seconds."
                if self.out_dir and not busy(self.out_dir):
                    start_stats(self.entry["path"], self.out_dir)
                self.after(400, self._poll)
            card = ui.Card(self.content, surface=c["BG"])
            card.pack(fill="x", padx=PAD, pady=(16, 0))
            tk.Label(card.body, text=text, bg=c["PANEL"], fg=c["DIM"], font=(FONT, 10),
                     anchor="w").pack(fill="x")
            self.draw_banner()

        def _judge(self):
            """Unusual stats for everyone; Steam profiles come in the background (if a Web API
            key is saved), then the board and player are drawn again."""
            ids = list(self.stats["players"])
            self.profiles = profiles.get(ids)
            judge_all(self.stats, self.profiles, self.entry.get("mtime"))
            if profiles.busy() and not getattr(self, "_prof_polling", False):
                self._prof_polling = True
                self.after(500, self._poll_profiles)

        def _poll_profiles(self):
            if not self.winfo_exists():
                return
            if profiles.busy():
                self.after(500, self._poll_profiles)
                return
            self._prof_polling = False
            self._judge()
            for b in getattr(self, "boards", []):
                self.draw_board(b)
            self.build_player()

        def _poll(self):
            if not self.winfo_exists():
                return
            if busy(self.out_dir):
                self.after(400, self._poll)
            else:
                self.load()

        def _best(self):
            players = self.stats["players"]
            return max(players, key=lambda s: players[s]["rating"]) if players else None

        def my_team(self):
            if not self.stats:
                return None
            sid = self.me or self.selected
            p = self.stats["players"].get(sid) if sid else None
            return p["team"] if p else None

        # ---- header
        def _banner_soon(self):
            """While the window is being resized, the banner picture is made again only once
            the size stops changing (making it takes a moment)."""
            if self._banner_after is not None:
                self.after_cancel(self._banner_after)
            self._banner_after = self.after(60, self._banner_now)

        def _banner_now(self):
            self._banner_after = None
            if self.winfo_exists():
                self.draw_banner()

        def draw_banner(self):
            cv, c = self.banner, ui.COLORS
            w, h = cv.winfo_width(), int(cv.cget("height"))
            cv.delete("all")
            if w < 50:
                return
            info = self.stats or self.entry.get("summary") or {}
            map_name = info.get("map") or self.entry.get("map") or ""
            img = banner_image(w, h, map_name, self.images_dir, c["BG"])
            if img is not None:
                self._banner_img = img
                cv.create_image(0, 0, image=img, anchor="nw")
            else:
                c1, c2 = matchcards.map_colors(map_name)
                cv.create_polygon(ui.round_points(0, 0, w - 1, h - 1, 16), smooth=True,
                                  fill=matchcards.mix(c2, "#000000", 0.3), outline="")
                plain = plain_banner(map_name, self.images_dir, w, h)  # works without Pillow
                if plain is not None:
                    self._banner_img = plain
                    cv.create_image(w / 2, h / 2, image=plain, anchor="center")
                    _round_corners(cv, w, h, 16, c["BG"])
            if img is None:  # no Pillow: a soft shadow keeps the text readable on the picture
                cv.create_text(30, 46, text=matchinfo.map_label(map_name) or "Match",
                               anchor="w", fill="#000000", font=(BOLD, 24))
            cv.create_text(28, 44, text=matchinfo.map_label(map_name) or "Match", anchor="w",
                           fill="#ffffff", font=(BOLD, 24))
            bits = [self.date_text]
            minutes = round((info.get("duration") or 0) / 60)
            if minutes:
                bits.append(f"{minutes} min")
            rounds = info.get("rounds") or 0
            if rounds:
                bits.append(f"{rounds} rounds")
            cv.create_text(30, 80, text="  ·  ".join(b for b in bits if b), anchor="w",
                           fill="#e7e9f0", font=(FONT, 10))
            score = info.get("score") or {}
            mine = self.my_team() or matchinfo.T
            theirs = matchinfo.CT if mine == matchinfo.T else matchinfo.T
            a, b = int(score.get(str(mine), 0)), int(score.get(str(theirs), 0))
            if not (a or b):
                return
            if self.me:
                result, tone = ("WIN", c["GREEN"]) if a > b else ("LOSS", c["RED"]) if a < b \
                    else ("TIE", c["AMBER"])
            else:
                result, tone = "FINAL SCORE", "#ffffff"
            x = w - 34
            if img is None:  # no Pillow: shadows keep the score readable on the picture
                cv.create_text(x + 2, 54, text=f"{a}  :  {b}", anchor="e", fill="#000000",
                               font=(BOLD, 30))
                cv.create_text(x + 1, 91, text=result, anchor="e", fill="#000000",
                               font=(BOLD, 11))
            cv.create_text(x, 52, text=f"{a}  :  {b}", anchor="e", fill="#ffffff",
                           font=(BOLD, 30))
            cv.create_text(x, 90, text=result, anchor="e", fill=tone, font=(BOLD, 11))

        # ---- everything under the header
        def build_content(self):
            for w in self.content.winfo_children():
                w.destroy()
            c = ui.COLORS
            self._section("ROUNDS")
            self.rounds_cv = tk.Canvas(self.content, height=BOX + 40, bd=0,
                                       highlightthickness=0, bg=c["BG"])
            self.rounds_cv.pack(fill="x", padx=PAD)
            self.rounds_cv.bind("<Configure>", lambda e: self.draw_rounds())

            head = tk.Frame(self.content, bg=c["BG"])
            head.pack(fill="x", padx=PAD, pady=(18, 8))
            tk.Label(head, text="SCOREBOARD  ·  click a player to see their stats", bg=c["BG"],
                     fg=c["DIM"], font=(BOLD, 8), anchor="w").pack(side="left")
            self.view_switch = ui.Segmented(head, VIEWS, self.view, self._set_view,
                                            surface=c["BG"], min_width=70)
            self.view_switch.pack(side="right")
            mine = self.my_team() or matchinfo.T
            other = matchinfo.CT if mine == matchinfo.T else matchinfo.T
            self.boards = []
            for team in (mine, other):
                rows = [s for s, p in self.stats["players"].items() if p["team"] == team]
                rows.sort(key=lambda s: -self.stats["players"][s]["rating"])
                if not rows:
                    continue
                card = ui.Card(self.content, pad=8, surface=c["BG"])
                card.pack(fill="x", padx=PAD, pady=(0, 10))
                cv = tk.Canvas(card.body, height=HEAD_H + ROW_H * len(rows), bd=0,
                               highlightthickness=0, bg=c["PANEL"], cursor="hand2")
                cv.pack(fill="x")
                cv.team, cv.rows = team, rows
                cv.bind("<Configure>", lambda e, cv=cv: self.draw_board(cv))
                cv.bind("<Button-1>", lambda e, cv=cv: self._click_board(cv, e))
                self.boards.append(cv)

            self.player_frame = tk.Frame(self.content, bg=c["BG"])
            self.player_frame.pack(fill="x")
            self.build_player()
            tk.Frame(self.content, bg=c["BG"], height=24).pack(fill="x")

        def _set_view(self, value):
            moved = (value == "unusual") != (self.view == "unusual")
            self.view = value
            for b in self.boards:
                self.draw_board(b)
            if moved:  # the Unusual stats part moves to the top of the player's stats
                self.build_player()

        def _section(self, text, parent=None):
            c = ui.COLORS
            tk.Label(parent or self.content, text=text, bg=c["BG"], fg=c["DIM"],
                     font=(BOLD, 8), anchor="w").pack(fill="x", padx=PAD, pady=(18, 8))

        # ---- round history
        def draw_rounds(self):
            cv, c = self.rounds_cv, ui.COLORS
            cv.delete("all")
            hist = self.stats.get("history") or []
            if not hist:
                cv.create_text(0, 14, text="No rounds found in this demo.", anchor="w",
                               fill=c["DIM"], font=(FONT, 9))
                return
            mine = self.my_team()
            openings = {o["round"]: o for o in self.stats.get("openings") or []}
            x = 0
            for i, r in enumerate(hist):
                if i == HALF:
                    x += 14  # half time
                won = r["winner"] == mine if mine else None
                if self.me:
                    fill = c["GREEN"] if won else c["RED"]
                else:
                    fill = c["AMBER"] if r["side"] == matchinfo.T else c["BLUE"]
                cv.create_polygon(ui.round_points(x, 0, x + BOX, BOX, 6), smooth=True,
                                  fill=matchcards.mix(c["PANEL"], fill, 0.85), outline="")
                cx, cy = x + BOX / 2, BOX / 2
                glyph = {"bomb": "B", "defuse": "D", "time": "T"}.get(r["reason"])
                if glyph:
                    cv.create_text(cx, cy, text=glyph, fill="#ffffff", font=(BOLD, 9))
                else:
                    cv.create_oval(cx - 3, cy - 3, cx + 3, cy + 3, fill="#ffffff", outline="")
                op = openings.get(i + 1)
                if op is not None:
                    killer = self.stats["players"].get(op["killer"]) or {}
                    ours = killer.get("team") == mine if mine else None
                    tone = (c["GREEN"] if ours else c["RED"]) if self.me else c["ACCENT"]
                    cv.create_rectangle(x + 5, BOX + 4, x + BOX - 5, BOX + 7, fill=tone,
                                        outline="")
                if (i + 1) % 5 == 0 or i == 0:
                    cv.create_text(cx, BOX + 17, text=str(i + 1), fill=c["DIM"], font=(FONT, 8))
                x += BOX + BOX_GAP
            legend = "●  elimination     B  bomb exploded     D  defused     T  time ran out"
            if self.me:
                legend = ("green = your team won    ·    bar under = who got the opening kill"
                          "    ·    " + legend)
            cv.create_text(0, BOX + 32, text=legend, anchor="w", fill=c["DIM"], font=(FONT, 8))
            cv.configure(height=BOX + 40)

        # ---- scoreboard
        def _columns(self, w):
            xs, x = [], w - 14
            for key, title, cw, fmt in reversed(VIEW_COLUMNS.get(self.view, COLUMNS)):
                xs.append((key, title, x, fmt))
                x -= cw
            return list(reversed(xs)), x

        def draw_board(self, cv):
            c = ui.COLORS
            w = cv.winfo_width()
            cv.delete("all")
            if w < 200:
                return
            cols, name_right = self._columns(w)
            badge_w = 0
            if self.ranked:  # one width for every badge, so the names line up
                badge_w = max(rankbadge.size(p.get("rank_kind") or self.ranked,
                                             p.get("rank"), 8)[0]
                              for p in self.stats["players"].values()) + 8
            mine = self.my_team()
            score = (self.stats.get("score") or {}).get(str(cv.team), 0)
            if self.me:
                title = "YOUR TEAM" if cv.team == mine else "ENEMY TEAM"
                tone = c["GREEN"] if cv.team == mine else c["RED"]
            else:
                title = "TEAM A" if cv.team == mine else "TEAM B"
                tone = c["ACCENT_TEXT"]
            cv.create_text(14, HEAD_H / 2, text=f"{title}  ·  {score}", anchor="w", fill=tone,
                           font=(BOLD, 9))
            for key, t, x, fmt in cols:
                cv.create_text(x, HEAD_H / 2, text=t, anchor="e", fill=c["DIM"], font=(BOLD, 8))
            for i, sid in enumerate(cv.rows):
                p = self.stats["players"][sid]
                y0 = HEAD_H + i * ROW_H
                if sid == self.selected:
                    cv.create_polygon(ui.round_points(4, y0 + 2, w - 4, y0 + ROW_H - 2, 8),
                                      smooth=True, fill=c["SELECT"], outline="")
                elif i % 2 == 0:
                    cv.create_rectangle(4, y0 + 2, w - 4, y0 + ROW_H - 2,
                                        fill=matchcards.mix(c["PANEL"], c["BG"], 0.35),
                                        outline="")
                cy = y0 + ROW_H / 2
                x = 16
                sus = p.get("sus") or {}
                if sus.get("flag"):  # a stripe down the left of the row
                    flag_tone = c["RED"] if sus.get("banned_after") else c["AMBER"]
                    cv.create_rectangle(4, y0 + 5, 7, y0 + ROW_H - 5, fill=flag_tone,
                                        outline="")
                if sid == self.me:
                    cv.create_oval(x, cy - 4, x + 8, cy + 4, fill=c["ACCENT"], outline="")
                if sid == self.me or badge_w:
                    x += 16
                if badge_w:
                    rankbadge.draw(cv, x, cy, p.get("rank_kind") or self.ranked, p.get("rank"),
                                   8, surface=c["PANEL"])
                    x += badge_w
                pill = None
                if sus.get("flag"):
                    pill = "BANNED LATER" if sus.get("banned_after") else "UNUSUAL STATS"
                pill_w = ui.text_size(pill, (BOLD, 7))[0] + 14 if pill else 0
                name = matchcards.fit_text(p["name"] or sid, (BOLD, 10),
                                           name_right - x - 40 - pill_w)
                cv.create_text(x, cy, text=name, anchor="w", fill=c["FG"], font=(BOLD, 10))
                if pill:
                    px = x + ui.text_size(name, (BOLD, 10))[0] + 8
                    cv.create_polygon(ui.round_points(px, cy - 8, px + pill_w, cy + 8, 7),
                                      smooth=True, fill=matchcards.mix(c["PANEL"], flag_tone,
                                                                        0.2), outline="")
                    cv.create_text(px + pill_w / 2, cy, text=pill, fill=flag_tone,
                                   font=(BOLD, 7))
                for key, t, cx, fmt in cols:
                    v = p.get(key, 0)
                    fill = c["FG"]
                    if isinstance(v, tuple):  # unusual stats: (text, level)
                        text, lv = v
                        fill = c["RED"] if lv == 2 else c["AMBER"] if lv == 1 else \
                            c["DIM"] if text == "-" else c["FG"]
                        cv.create_text(cx, cy, text=text, anchor="e", fill=fill,
                                       font=(BOLD if lv or key == "u_score" else FONT, 10))
                        continue
                    if key == "diff":
                        fill = c["GREEN"] if v > 0 else c["RED"] if v < 0 else c["DIM"]
                    elif key == "rating":
                        tone = rating_tone(v)
                        fill = c[tone] if tone else c["FG"]
                    elif key == "entry_pct" and v is not None:
                        fill = c["GREEN"] if v > 50 else c["RED"] if v < 50 else c["FG"]
                    elif key in ("wasted", "unused") and v:
                        fill = c["AMBER"]
                    elif key.startswith("r_"):
                        fill = ratingview.tone(v)
                    elif v in (0, None) and key != "diff":
                        fill = c["DIM"]
                    bold = key in ("k", "rating", "flashed", "entry_pct") or key.startswith("r_")
                    cv.create_text(cx, cy, text=fmt(v) if v is not None else "-", anchor="e",
                                   fill=fill, font=(BOLD if bold else FONT, 10))

        def _click_board(self, cv, e):
            i = int((e.y - HEAD_H) // ROW_H)
            if e.y < HEAD_H or not (0 <= i < len(cv.rows)):
                return
            self.selected = cv.rows[i]
            for b in self.boards:
                self.draw_board(b)
            self.build_player()

        # ---- one player's breakdown
        def build_player(self):
            f, c = self.player_frame, ui.COLORS
            for w in f.winfo_children():
                w.destroy()
            p = self.stats["players"].get(self.selected) if self.selected else None
            if not p:
                return
            who = "YOU" if self.selected == self.me else p["name"].upper()
            if self.view == "unusual":
                self.build_unusual(f, p, who)
            if self.ranked:
                self.build_rank(f, p, who)
            self._section(f"{who}  ·  RATINGS  ·  0-100, around 50 is a typical game", f)
            rg = tk.Frame(f, bg=c["BG"])
            rg.pack(fill="x", padx=PAD)
            notes = {"utility": "how much, what it did, what was left",
                     "aim": "shots with an enemy in sight",
                     "positioning": "win % from kills, damage, trades"}
            for col, (key, title) in enumerate(ratings.CATEGORIES):
                card = ratingview.RatingCard(rg, title, surface=c["BG"])
                card.grid(row=0, column=col, sticky="new", padx=(0 if col == 0 else 8, 0),
                          pady=(0, 8))
                rg.grid_columnconfigure(col, weight=1, uniform="ratings")
                card.set(p["ratings"][key], notes[key])

            self._section("AIM", f)
            grid = tk.Frame(f, bg=c["BG"])
            grid.pack(fill="x", padx=PAD)

            def tile(row, col, label, value, note="", tone=None, parent=grid):
                t = ui.StatTile(parent, label, surface=c["BG"])
                t.grid(row=row, column=col, sticky="ew", padx=(0 if col == 0 else 8, 0),
                       pady=(0, 8))
                parent.grid_columnconfigure(col, weight=1, uniform="tiles")
                t.set(value, note, tone)

            acc = p.get("accuracy")
            tile(0, 0, "Accuracy", f"{acc:.0f}%" if acc is not None else "-",
                 f"{p['hits']} of {p['shots']} bullets hit" if p["shots"] else "no shots")
            hacc = p.get("head_acc")
            tile(0, 1, "Head accuracy", f"{hacc:.0f}%" if hacc is not None else "-",
                 "of hits were to the head")
            pre = p.get("preaim")
            tile(0, 2, "Pre-aim", f"{pre:.1f}°" if pre is not None else "-",
                 f"crosshair off target · {p['fights']} fights" if pre is not None
                 else "no fights found",
                 "GREEN" if pre is not None and pre <= 3 else
                 "RED" if pre is not None and pre > 8 else None)
            ttd = p.get("ttd")
            tile(0, 3, "Time to damage", f"{ttd} ms" if ttd is not None else "-",
                 "enemy seen to first hit", "GREEN" if ttd is not None and ttd <= 250 else
                 "RED" if ttd is not None and ttd > 500 else None)

            you = self.selected == self.me
            self._section("OPENING DUELS  ·  the first kill of each round", f)
            g = tk.Frame(f, bg=c["BG"])
            g.pack(fill="x", padx=PAD)
            ek, ed, att = p.get("entry_k", 0), p.get("entry_d", 0), p.get("entry_att", 0)
            tile(0, 0, "Opening duels", f"{ek} - {ed}",
                 f"won - lost · in {att} of {p.get('rounds') or self.stats['rounds']} rounds",
                 "GREEN" if ek > ed else "RED" if ek < ed else None, parent=g)
            pct = p.get("entry_pct")
            tile(0, 1, "Opening win rate", _pct(pct), "of opening duels won",
                 None if pct is None else "GREEN" if pct > 50 else "RED" if pct < 50 else None,
                 parent=g)
            tile(0, 2, "T side  ·  CT side", f"{p['entry_t_txt']}  ·  {p['entry_ct_txt']}",
                 "won - lost on each side", parent=g)
            wins = p.get("entry_wins", 0)
            tile(0, 3, "Rounds won after", f"{wins} / {ek}" if ek else "-",
                 f"after {'your' if you else 'their'} opening kill", parent=g)

            self._section("UTILITY", f)
            g = tk.Frame(f, bg=c["BG"])
            g.pack(fill="x", padx=PAD)
            team = p.get("team_flashed", 0)
            tile(0, 0, "Enemies flashed", str(p["flashed"]),
                 f"{p.get('blind_time', 0):.1f}s blind · {team} team flash"
                 f"{'es' if team != 1 else ''}", "AMBER" if team > p["flashed"] else None,
                 parent=g)
            tile(0, 1, "Flash assists", str(p["flash_assists"]), "kills on enemies you flashed"
                 if you else "kills on enemies they flashed", parent=g)
            tile(0, 2, "Utility damage", str(p["util_dmg"]),
                 f"HE {p.get('he_dmg', 0)}  ·  fire {p.get('molly_dmg', 0)}", parent=g)
            th = p.get("thrown") or {}
            parts = [f"{th[k]} {n}" for k, n in (("flash", "flash"), ("smoke", "smoke"),
                                                  ("he", "HE"), ("molly", "fire"),
                                                  ("decoy", "decoy")) if th.get(k)]
            tile(0, 3, "Grenades thrown", str(p.get("nades", 0)),
                 "  ".join(parts) or "none", parent=g)
            fw, hw, mw = p.get("flash_wasted", 0), p.get("he_wasted", 0), p.get("molly_wasted", 0)
            tile(1, 0, "Flashes with no effect", str(fw), "blinded no enemy",
                 "AMBER" if fw else None, parent=g)
            tile(1, 1, "HEs with no damage", str(hw), "hurt no enemy",
                 "AMBER" if hw else None, parent=g)
            tile(1, 2, "Fires with no damage", str(mw), "burned no enemy",
                 "AMBER" if mw else None, parent=g)
            un = p.get("unused", 0)
            tile(1, 3, "Unused at death", str(un),
                 f"${p.get('unused_value', 0):,} of grenades held" if un
                 else "used it all", "AMBER" if un else None, parent=g)

            n_sm = p.get("smokes", 0)
            sm_list = [s for s in self.stats.get("smokes") or [] if s["thrower"] == self.selected]
            best = max(sm_list, key=lambda s: s["secs"], default=None)
            tile(2, 0, "Enemies blocked by smokes", str(p.get("smoke_enemies", 0)),
                 f"over {n_sm} smoke{'s' if n_sm != 1 else ''}" if n_sm else "no smokes",
                 parent=g)
            tile(2, 1, "Vision denied", f"{p.get('smoke_denied', 0):.0f}s",
                 "enemy view of your team, blocked" if you else
                 "enemy view of their team, blocked", parent=g)
            sw = p.get("smoke_wasted", 0)
            tile(2, 2, "Smokes that blocked nothing", str(sw), "under 1 s of enemy vision",
                 "AMBER" if sw else None, parent=g)
            tile(2, 3, "Best smoke", f"{best['secs']:.0f}s" if best and best["secs"] else "-",
                 f"round {best['round']} · {best['enemies']} enemies blocked"
                 if best and best["secs"] else "none blocked anything", parent=g)

            self.build_smokes(f, sm_list)

            self._section("IMPACT", f)
            g = tk.Frame(f, bg=c["BG"])
            g.pack(fill="x", padx=PAD)
            tile(0, 0, "Trade kills", str(p["trades"]), "avenged a teammate", parent=g)
            multi = p.get("multi") or {}
            total = sum(multi.values())
            note = "   ".join(f"{n}k ×{multi[n]}" for n in ("2", "3", "4", "5") if multi.get(n))
            tile(0, 1, "Multi-kill rounds", str(total), note or "none", parent=g)
            tile(0, 2, "KAST", _pct(p.get("kast")), "kill, assist, survive or trade",
                 parent=g)
            tile(0, 3, "Rating", f"{p['rating']:.2f}", "HLTV 1.0 formula",
                 rating_tone(p["rating"]), parent=g)

            self._section("DAMAGE PER ROUND", f)
            card = ui.Card(f, pad=12, surface=c["BG"])
            card.pack(fill="x", padx=PAD)
            cv = tk.Canvas(card.body, height=150, bd=0, highlightthickness=0, bg=c["PANEL"])
            cv.pack(fill="x")
            cv.bind("<Configure>", lambda e: self.draw_damage(cv, p))

            swings = p.get("round_swing")
            if swings:
                self._section("WIN % SWING PER ROUND  ·  what "
                              f"{'your' if you else 'their'} kills, flash assists "
                              "and deaths did to the team's chance to win the round", f)
                card = ui.Card(f, pad=12, surface=c["BG"])
                card.pack(fill="x", padx=PAD)
                sv = tk.Canvas(card.body, height=150, bd=0, highlightthickness=0, bg=c["PANEL"])
                sv.pack(fill="x")
                sv.bind("<Configure>", lambda e: ratingview.draw_swings(
                    sv, swings, self.stats.get("history") or [], p["team"]))

            if self.view != "unusual":
                self.build_unusual(f, p, who)
            self.build_bad(f)

        # ---- rank: before and after the match
        def build_rank(self, f, p, who):
            c = ui.COLORS
            kind = p.get("rank_kind") or self.ranked
            name = {"premier": "PREMIER  ·  CS RATING", "competitive": "COMPETITIVE  ·  MAP RANK",
                    "wingman": "WINGMAN"}.get(kind, "RANK")
            self._section(f"{who}  ·  {name}", f)
            g = tk.Frame(f, bg=c["BG"])
            g.pack(fill="x", padx=PAD)
            before, after = p.get("rank") or 0, p.get("rank_after")
            change = p.get("rank_change") or 0
            full = lambda v: matchinfo.rank_label(kind, v, full=True)

            # the badge itself, big, on a card of its own
            card = ui.Card(g, pad=12, surface=c["BG"])
            card.grid(row=0, column=0, sticky="nsew", pady=(0, 8))
            g.grid_columnconfigure(0, weight=1, uniform="tiles")
            cv = tk.Canvas(card.body, height=58, bd=0, highlightthickness=0, bg=c["PANEL"])
            cv.pack(fill="x")

            def draw_badge(e=None):
                cv.delete("all")
                cv.create_text(2, 10, text="BEFORE THE MATCH", anchor="w", fill=c["DIM"],
                               font=(BOLD, 8))
                rankbadge.draw(cv, 2, 38, kind, before, 12, surface=c["PANEL"])
            cv.bind("<Configure>", draw_badge)

            def tile(col, label, value, note="", tone=None):
                t = ui.StatTile(g, label, surface=c["BG"])
                t.grid(row=0, column=col, sticky="nsew", padx=(8, 0), pady=(0, 8))
                g.grid_columnconfigure(col, weight=1, uniform="tiles")
                t.set(value, note, tone)

            if after:
                if not before:
                    note = "first rating" if kind == "premier" else "first rank"
                elif not change:
                    note = "no change"
                elif kind == "premier":
                    note = f"{rankbadge.change_text(change)} this match"
                else:
                    note = "ranked up" if change > 0 else "ranked down"
                tile(1, "After the match", full(after), note,
                     "GREEN" if change > 0 else "RED" if change < 0 else None)
            else:
                tile(1, "After the match", "-", "not in this demo")
            win, loss = p.get("if_win") or 0, p.get("if_loss") or 0
            if kind == "premier" and before and (win or loss):
                tile(2, "At stake", f"+{max(0, win - before):,}  /  -{max(0, before - loss):,}",
                     "for a win  /  for a loss")
            elif win or loss:
                tile(2, "If won  /  if lost", f"{matchinfo.rank_label(kind, win)}  /  "
                     f"{matchinfo.rank_label(kind, loss)}", "what the game expected")
            else:
                tile(2, "At stake", "-", "unknown")
            wins = p.get("wins_after") or p.get("wins") or 0
            tile(3, "Wins", str(wins) if wins else "-",
                 "in Premier" if kind == "premier" else "on this map" if kind == "competitive"
                 else "in Wingman")

        # ---- unusual stats: numbers far outside normal, and the Steam profile
        def build_unusual(self, f, p, who):
            c = ui.COLORS
            j = p.get("sus")
            if not j:
                return
            self._section(f"{who}  ·  UNUSUAL STATS  ·  things worth watching in the demo, "
                          "not proof of anything", f)
            tone = c["RED"] if j["level"] == 2 else c["AMBER"] if j["level"] == 1 \
                else c["GREEN"]
            card = ui.Card(f, pad=14, surface=c["BG"])
            card.pack(fill="x", padx=PAD)
            head = tk.Canvas(card.body, height=58, bd=0, highlightthickness=0, bg=c["PANEL"])
            head.pack(fill="x")

            def draw_head(e=None):
                head.delete("all")
                w = head.winfo_width()
                if w < 100:
                    return
                head.create_text(0, 14, text=j["label"], anchor="w", fill=tone,
                                 font=(BOLD, 15))
                n = sum(1 for ch in j["checks"] if ch["level"])
                head.create_text(0, 40, anchor="w", fill=c["DIM"], font=(FONT, 9),
                                 text=f"{n} of {len(j['checks'])} checks outside the normal "
                                      "range in this match")
                bx, bw = max(w - 300, w * 0.55), min(280, w * 0.42)
                head.create_text(bx + bw, 14, text=f"{j['score']} / 100", anchor="e",
                                 fill=tone, font=(BOLD, 12))
                track = matchcards.mix(c["PANEL"], c["FG"], 0.08)
                head.create_polygon(ui.round_points(bx, 34, bx + bw, 42, 4), smooth=True,
                                    fill=track, outline="")
                for mark in (suspicion.SOME, suspicion.MANY):
                    mx = bx + bw * mark / 100
                    head.create_line(mx, 31, mx, 45, fill=c["DIM"])
                if j["score"]:
                    head.create_polygon(ui.round_points(bx, 34, bx + max(8, bw * j["score"]
                                                                       / 100), 42, 4),
                                        smooth=True, fill=tone, outline="")
            head.bind("<Configure>", draw_head)

            prof = j["profile"]
            state = profiles.state()
            if prof:
                ptxt = f"Steam profile: {prof['label'].lower()}"
                if j["banned_after"]:
                    ptxt = "Steam profile: banned after this match"
            elif state == "no_key":
                ptxt = ("Steam profile not checked: add a Steam Web API key in Settings > "
                        "Match import to also see account age, level, CS2 hours and bans.")
            elif state == "loading" or profiles.busy():
                ptxt = "Steam profile: loading ..."
            elif not profiles.is_steamid(self.selected):
                ptxt = "Steam profile: not a Steam account (bot)"
            else:
                ptxt = f"Steam profile: {state}"
            tk.Label(card.body, text=ptxt, bg=c["PANEL"], anchor="w", justify="left",
                     fg=c["RED"] if j["banned_after"] else c["DIM"], wraplength=760,
                     font=(FONT, 9)).pack(fill="x", pady=(6, 0))

            g = tk.Frame(f, bg=c["BG"])
            g.pack(fill="x", padx=PAD, pady=(10, 0))
            checks = j["checks"]
            for i, ch in enumerate(checks):
                t = ui.StatTile(g, ch["title"], surface=c["BG"])
                row, col = divmod(i, 4)
                t.grid(row=row, column=col, sticky="ew", padx=(0 if col == 0 else 8, 0),
                       pady=(0, 8))
                g.grid_columnconfigure(col, weight=1, uniform="tiles")
                lv = ch["level"]
                if not ch["enough"]:
                    t.set(ch["value"], "too few fights to judge", None)
                else:
                    t.set(ch["value"], ch["note"], "RED" if lv == 2 else "AMBER" if lv == 1
                          else None)
            if prof:
                for i, (title, value, ftone, note) in enumerate(prof["facts"][:5]):
                    k = len(checks) + i
                    row, col = divmod(k, 4)
                    t = ui.StatTile(g, title, surface=c["BG"])
                    t.grid(row=row, column=col, sticky="ew", padx=(0 if col == 0 else 8, 0),
                           pady=(0, 8))
                    g.grid_columnconfigure(col, weight=1, uniform="tiles")
                    t.set(value, note, ftone)

            moments = [m for m in self.stats.get("unusual") or []
                       if m["player"] == self.selected]
            moments.sort(key=lambda m: (MOMENT_KINDS.get(m["kind"], ("", 9))[1], m["tick"]))
            moments = sorted(moments[:MAX_MOMENTS], key=lambda m: m["tick"])
            if moments:
                self._section("MOMENTS TO WATCH  ·  click one to copy a jump command for the "
                              "CS2 console", f)
                card = ui.Card(f, pad=14, surface=c["BG"])
                card.pack(fill="x", padx=PAD)
                self.unusual_note = tk.Label(card.body, text="", bg=c["PANEL"], fg=c["GREEN"],
                                             font=(FONT, 9), anchor="w")
                for m in moments:
                    self._moment_row(card.body, m)
                self.unusual_note.pack(fill="x", pady=(6, 0))
            tk.Label(f, bg=c["BG"], fg=c["DIM"], font=(FONT, 8), anchor="w", justify="left",
                     wraplength=820,
                     text="These checks compare one match against normal ranges (and, for "
                          "hidden-enemy aim, the other players in the lobby). Good players "
                          "trip them too, one match is a small sample, and the demo has no "
                          "map walls, so 'hidden' uses CS2's own rough spotted flag. Use them "
                          "to pick moments to watch, not to accuse anyone. The Steam part is "
                          "our own estimate from public profile facts, not Valve's Trust "
                          "Factor.").pack(fill="x", padx=PAD, pady=(10, 0))

        def _moment_row(self, parent, m):
            c = ui.COLORS
            strong = m["kind"] in ("snap", "hidden")
            tone = c["RED"] if strong else c["AMBER"]
            base = c["PANEL"]
            hover = matchcards.mix(c["PANEL"], c["FG"], 0.06)
            row = tk.Frame(parent, bg=base, cursor="hand2")
            row.pack(fill="x", pady=1)
            chip = tk.Canvas(row, width=104, height=24, bd=0, highlightthickness=0, bg=base)
            chip.pack(side="left", padx=(4, 10), pady=4)
            chip.create_polygon(ui.round_points(0, 2, 102, 22, 8), smooth=True,
                                fill=matchcards.mix(base, tone, 0.22), outline="")
            chip.create_text(51, 12, text=MOMENT_KINDS.get(m["kind"], ("MOMENT", 9))[0],
                             fill=tone, font=(BOLD, 8))
            rnd = tk.Label(row, text=f"R{m['round']}" if m.get("round") else "", bg=base,
                           fg=c["DIM"], font=(FONT, 10), width=4, anchor="w")
            rnd.pack(side="left")
            clock = tk.Label(row, text=badmoments.clock(m.get("time")), bg=base, fg=c["DIM"],
                             font=(FONT, 10), width=5, anchor="w")
            clock.pack(side="left")
            victim = (self.stats["players"].get(m.get("victim") or "") or {}).get("name")
            detail = m.get("text", "") + (f"  ·  {victim}" if victim else "")
            text = tk.Label(row, text=detail, bg=base, fg=c["FG"], font=(FONT, 9), anchor="w")
            text.pack(side="left", fill="x", expand=True)
            copy = ui.Button(row, "Copy jump", lambda: self.copy_jump(m, self.unusual_note),
                             surface=base, font=(FONT, 9), padx=12, pady=4)
            copy.pack(side="right", padx=(8, 4))
            parts = (row, chip, rnd, clock, text)

            def paint(color):
                for w in parts:
                    w.configure(bg=color)
                copy.surface = color
                copy.configure(bg=color)
                copy.draw()
            for w in parts:
                w.bind("<Enter>", lambda e: paint(hover))
                w.bind("<Leave>", lambda e: paint(base))
                w.bind("<Button-1>", lambda e: self.copy_jump(m, self.unusual_note))

        # ---- smokes: what each one blocked, click one to copy a jump command
        def build_smokes(self, f, smokes):
            c = ui.COLORS
            if not smokes:
                return
            self._section("SMOKES  ·  click one to copy a jump command for the CS2 console", f)
            card = ui.Card(f, pad=14, surface=c["BG"])
            card.pack(fill="x", padx=PAD)
            body = card.body
            self.smoke_note = tk.Label(body, text="", bg=c["PANEL"], fg=c["GREEN"],
                                       font=(FONT, 9), anchor="w")
            peak = max(max(s["secs"] for s in smokes), 1.0)
            for s in smokes:
                self._smoke_row(body, s, peak)
            self.smoke_note.pack(fill="x", pady=(6, 0))
            tk.Label(body, bg=c["PANEL"], fg=c["DIM"], font=(FONT, 8), anchor="w",
                     justify="left", wraplength=760,
                     text="Blocked = the smoke stood between an enemy and someone on the "
                          "thrower's team while that enemy was looking their way (and couldn't "
                          "see them anyway). Seconds are added up over every enemy. The demo "
                          "has no map walls, so a smoke also gets credit when a wall was "
                          "already in the way: treat these as an estimate.").pack(
                fill="x", pady=(12, 0))

        def _smoke_row(self, parent, s, peak):
            c = ui.COLORS
            good = s["secs"] >= 1.0
            tone = c["ACCENT"] if good else c["AMBER"]
            base = c["PANEL"]
            hover = matchcards.mix(c["PANEL"], c["FG"], 0.06)
            row = tk.Frame(parent, bg=base, cursor="hand2")
            row.pack(fill="x", pady=1)
            chip = tk.Canvas(row, width=104, height=24, bd=0, highlightthickness=0, bg=base)
            chip.pack(side="left", padx=(4, 10), pady=4)
            chip.create_polygon(ui.round_points(0, 2, 102, 22, 8), smooth=True,
                                fill=matchcards.mix(base, tone, 0.22), outline="")
            chip.create_text(51, 12, text=f"ROUND {s['round']}" if s.get("round") else "SMOKE",
                             fill=tone, font=(BOLD, 8))
            clock = tk.Label(row, text=badmoments.clock(s.get("time")), bg=base, fg=c["DIM"],
                             font=(FONT, 10), width=5, anchor="w")
            clock.pack(side="left")
            bar = tk.Canvas(row, width=120, height=24, bd=0, highlightthickness=0, bg=base)
            bar.pack(side="left", padx=(0, 12))
            bar.create_rectangle(0, 10, 120, 14, fill=matchcards.mix(base, c["FG"], 0.08),
                                 outline="")
            if s["secs"] > 0:
                bar.create_rectangle(0, 10, max(3, 120 * s["secs"] / peak), 14, fill=tone,
                                     outline="")
            n = s["enemies"]
            detail = (f"{s['secs']:.1f}s of enemy vision denied   ·   {n} enem"
                      f"{'ies' if n != 1 else 'y'} blocked" if good else "blocked nothing")
            text = tk.Label(row, text=detail, bg=base, fg=c["FG"] if good else c["DIM"],
                            font=(FONT, 9), anchor="w")
            text.pack(side="left", fill="x", expand=True)
            copy = ui.Button(row, "Copy jump", lambda: self.copy_jump(s, self.smoke_note),
                             surface=base, font=(FONT, 9), padx=12, pady=4)
            copy.pack(side="right", padx=(8, 4))
            parts = (row, chip, clock, bar, text)

            def paint(color):
                for w in parts:
                    w.configure(bg=color)
                copy.surface = color
                copy.configure(bg=color)
                copy.draw()
            for w in parts:
                w.bind("<Enter>", lambda e: paint(hover))
                w.bind("<Leave>", lambda e: paint(base))
                w.bind("<Button-1>", lambda e: self.copy_jump(s, self.smoke_note))

        # ---- bad moments: click one to copy the command that jumps there in the demo
        def build_bad(self, f):
            c = ui.COLORS
            moments = ((self.bad or {}).get("players") or {}).get(self.selected) or []
            n_move = sum(1 for m in moments if m["kind"] == "moving")
            n_spray = len(moments) - n_move
            self._section("BAD MOMENTS  ·  click one to copy a jump command for the CS2 console",
                          f)
            card = ui.Card(f, pad=14, surface=c["BG"])
            card.pack(fill="x", padx=PAD)
            body = card.body
            if self.bad is None:
                tk.Label(body, text="No shot data for this demo.", bg=c["PANEL"], fg=c["DIM"],
                         font=(FONT, 10), anchor="w").pack(fill="x")
                return
            top = tk.Frame(body, bg=c["PANEL"])
            top.pack(fill="x")
            summary = (f"{n_move} shot{'s' if n_move != 1 else ''} while moving   ·   "
                       f"{n_spray} missed spray{'s' if n_spray != 1 else ''}")
            tk.Label(top, text=summary if moments else "Nothing flagged. Clean game!",
                     bg=c["PANEL"], fg=c["FG"], font=(BOLD, 11), anchor="w").pack(side="left")
            if moments:
                ui.Segmented(top, (("all", "All"), ("moving", "Moving"),
                                   ("missed_spray", "Missed sprays")), self.bad_filter,
                             self._set_bad_filter, surface=c["PANEL"],
                             min_width=60).pack(side="right")
            self.copy_note = tk.Label(body, text="", bg=c["PANEL"], fg=c["GREEN"],
                                      font=(FONT, 9), anchor="w")
            self.copy_note.pack(fill="x", pady=(6, 0))
            shown = [m for m in moments if self.bad_filter in ("all", m["kind"])]
            last_round = object()
            for m in shown:
                if m["round"] != last_round:
                    last_round = m["round"]
                    tk.Label(body, text=f"ROUND {m['round']}" if m["round"] else "OTHER",
                             bg=c["PANEL"], fg=c["DIM"], font=(BOLD, 8),
                             anchor="w").pack(fill="x", pady=(10, 2))
                self._bad_row(body, m)
            tk.Label(body, bg=c["PANEL"], fg=c["DIM"], font=(FONT, 8), anchor="w",
                     justify="left", wraplength=760,
                     text="Moving = a bullet fired over 10% faster than the gun's accurate "
                          "speed. Missed spray = 8 or more bullets in a row with no hit. The "
                          "jump lands 2 seconds before the shot. In the demo, spectate the "
                          "player yourself.").pack(fill="x", pady=(12, 0))

        def _set_bad_filter(self, value):
            self.bad_filter = value
            self.build_player()

        def _bad_row(self, parent, m):
            c = ui.COLORS
            moving = m["kind"] == "moving"
            tone = c["RED"] if moving else c["AMBER"]
            base = c["PANEL"]
            hover = matchcards.mix(c["PANEL"], c["FG"], 0.06)
            row = tk.Frame(parent, bg=base, cursor="hand2")
            row.pack(fill="x", pady=1)
            chip = tk.Canvas(row, width=104, height=24, bd=0, highlightthickness=0, bg=base)
            chip.pack(side="left", padx=(4, 10), pady=4)
            chip.create_polygon(ui.round_points(0, 2, 102, 22, 8), smooth=True,
                                fill=matchcards.mix(base, tone, 0.22), outline="")
            chip.create_text(51, 12, text="MOVING" if moving else "MISSED SPRAY", fill=tone,
                             font=(BOLD, 8))
            clock = tk.Label(row, text=badmoments.clock(m["secs"]), bg=base, fg=c["DIM"],
                             font=(FONT, 10), width=5, anchor="w")
            clock.pack(side="left")
            gun = tk.Label(row, text=pretty_weapon(m["weapon"]), bg=base, fg=c["FG"],
                           font=(BOLD, 10), width=11, anchor="w")
            gun.pack(side="left")
            if moving:
                detail = (f"{m['speed']} u/s (accurate under {m['limit']})   ·   "
                          f"{m['moving']} of {m['bullets']} bullet"
                          f"{'s' if m['bullets'] != 1 else ''} too fast")
            else:
                detail = f"{m['bullets']} bullets, none hit"
            if m["hits"]:
                detail += f"   ·   {m['hits']} hit{'s' if m['hits'] != 1 else ''}"
            text = tk.Label(row, text=detail, bg=base, fg=c["DIM"], font=(FONT, 9), anchor="w")
            text.pack(side="left", fill="x", expand=True)
            copy = ui.Button(row, "Copy jump", lambda: self.copy_jump(m), surface=base,
                             font=(FONT, 9), padx=12, pady=4)
            copy.pack(side="right", padx=(8, 4))
            parts = (row, chip, clock, gun, text)

            def paint(color):
                for w in parts:
                    w.configure(bg=color)
                copy.surface = color
                copy.configure(bg=color)
                copy.draw()
            for w in parts:
                w.bind("<Enter>", lambda e: paint(hover))
                w.bind("<Leave>", lambda e: paint(base))
                w.bind("<Button-1>", lambda e: self.copy_jump(m))

        def copy_jump(self, m, label=None):
            cmd = badmoments.goto_command(m)
            try:
                self.clipboard_clear()
                self.clipboard_append(cmd)
                self.update_idletasks()
                note = f"Copied  {cmd}  -  open the CS2 console (~) and paste it (Ctrl+V)."
            except Exception:
                note = f"Couldn't copy. Type this in the CS2 console:  {cmd}"
            try:
                (label or self.copy_note).configure(text=note)
            except Exception:
                pass

        def draw_damage(self, cv, p):
            c = ui.COLORS
            w, h = cv.winfo_width(), int(cv.cget("height"))
            cv.delete("all")
            dmg = p.get("round_dmg") or []
            if w < 100 or not dmg:
                return
            hist = self.stats.get("history") or []
            top, bottom, left = 18, h - 20, 34
            peak = max(100, max(dmg))
            for v in (0, 100, peak) if peak > 100 else (0, 100):
                y = bottom - (bottom - top) * v / peak
                cv.create_line(left, y, w, y, fill=c["BORDER"], dash=(2, 4) if v else ())
                cv.create_text(left - 6, y, text=str(v), anchor="e", fill=c["DIM"],
                               font=(FONT, 8))
            n = len(dmg)
            slot = (w - left - 4) / n
            bw = max(3, min(26, slot * 0.66))
            for i, v in enumerate(dmg):
                cx = left + 4 + slot * (i + 0.5)
                won = i < len(hist) and hist[i]["winner"] == p["team"]
                fill = c["ACCENT"] if won else matchcards.mix(c["PANEL"], c["ACCENT"], 0.4)
                y = bottom - (bottom - top) * v / peak
                if v > 0:
                    r = min(5, bw / 2, (bottom - y) / 2)
                    cv.create_polygon(ui.round_points(cx - bw / 2, y, cx + bw / 2, bottom, r),
                                      smooth=True, fill=fill, outline="")
                if slot >= 20 and v:
                    cv.create_text(cx, y - 8, text=str(v), fill=c["DIM"], font=(FONT, 7))
                if slot >= 14 or (i + 1) % 5 == 0:
                    cv.create_text(cx, bottom + 10, text=str(i + 1), fill=c["DIM"],
                                   font=(FONT, 8))
            cv.create_text(w - 4, 6, text="bright = round won", anchor="ne", fill=c["DIM"],
                           font=(FONT, 8))

    return {"MatchPage": MatchPage}


def MatchPage(*args, **kwargs):
    return _classes()["MatchPage"](*args, **kwargs)
