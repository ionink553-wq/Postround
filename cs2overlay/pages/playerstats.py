"""
playerstats.py - the Player stats page: one player's numbers over every demo that has been read.

  collect(demos, my_ids, speeds_path)   adds up stats.json (matchstats.py) of every demo
  totals(profile)                       the numbers the page shows, worked out from that
  PlayerStatsPage(parent, ...)          the page itself (Tkinter)

"You" are the SteamIDs in settings (my_steamids) and the Steam accounts on this PC. All of them
count as one player, so a second account adds to the same profile. Any other player seen in
a demo can be picked from the menu at the top.

The page reads only files that are already there (stats.json and bad_moments.json), so it opens
quickly. Demos whose stats.json is from an older version are updated in the background by the
Demos page (a few seconds per demo); the page says how many are still waiting.
"""

import os

from cs2overlay.stats import badmoments
from cs2overlay.parsing import matchinfo
from cs2overlay.stats import matchstats
from cs2overlay.ui import matchcards
from cs2overlay.stats import ratings
from cs2overlay.ui import ratingview
from cs2overlay.ui import widgets as ui
FONT, BOLD = ui.FONT, ui.FONT_BOLD
PAD = 26
ME = "me"
TREND_N = 15        # matches in the trend chart
LIST_N = 25         # matches in the list at the bottom

METRICS = (("rating", "Rating"), ("r_utility", "Utility"), ("r_aim", "Aim"),
           ("r_pos", "Positioning"), ("adr", "ADR"), ("acc", "Accuracy"),
           ("entry_pct", "Opening %"))
RATING_METRICS = ("r_utility", "r_aim", "r_pos")
RECENT_N = 5        # "recent form" in the rating cards: the last 5 matches


# ------------------------------------------------------------------ adding up (no GUI)
SUM_KEYS = ("k", "d", "a", "dmg", "hs", "kast_rounds", "rounds", "shots", "hits", "head_hits",
            "entry_k", "entry_d", "entry_wins", "trades", "flashed", "flash_assists",
            "util_dmg", "he_dmg", "molly_dmg", "team_flashed", "flash_wasted", "he_wasted",
            "molly_wasted", "unused", "unused_value", "blind_time", "smokes", "smoke_enemies",
            "smoke_denied", "smoke_wasted")


def _new(name):
    p = {k: 0 for k in SUM_KEYS}
    p.update(name=name, matches=[], wins=0, losses=0, ties=0, rating_rounds=0.0, moving=0,
             nades=0, preaim=[], ttd=[], multi={str(n): 0 for n in range(2, 6)},
             ratings=[])
    return p


def collect(demos, my_ids, speeds_path=None):
    """demos: [(entry, out_dir)] from the demo list (entry has path, name, mtime).
    Returns {"players": {key: profile}, "pending": n, "read": n}. The key of "you" is ME;
    everyone else is keyed by SteamID."""
    mine = set(my_ids or [])
    players, pending, read = {}, 0, 0
    for entry, out_dir in demos:
        stats = matchstats.read(out_dir) if out_dir else None
        if stats is None:
            if out_dir and os.path.exists(os.path.join(out_dir, matchstats.STATS_FILE)) \
                    and not matchstats.failed(out_dir):
                pending += 1  # an older stats.json, being updated
            continue
        read += 1
        moving = {}
        try:
            bad = badmoments.read(out_dir, speeds_path)
            moving = {s: c.get("moving", 0) for s, c in badmoments.counts(bad).items()}
        except Exception as exc:
            print(f"could not count the moving shots: {exc}")
        score = stats.get("score") or {}
        me_done = False
        for sid, p in stats.get("players", {}).items():
            key = sid
            if sid in mine:
                if me_done:
                    continue  # two of your accounts in one match: count the first only
                key, me_done = ME, True
            prof = players.get(key)
            if prof is None:
                prof = players[key] = _new(p.get("name") or sid)
            if key != ME:
                prof["name"] = p.get("name") or prof["name"]
            _add(prof, p, stats, score, entry, out_dir, moving.get(sid, 0))
    for prof in players.values():
        prof["matches"].sort(key=lambda m: -m["mtime"])
    return {"players": players, "pending": pending, "read": read}


def _add(prof, p, stats, score, entry, out_dir, moving):
    team = p.get("team")
    other = matchinfo.CT if team == matchinfo.T else matchinfo.T
    a, b = int(score.get(str(team), 0)), int(score.get(str(other), 0))
    result = "win" if a > b else "loss" if a < b else "tie"
    prof[{"win": "wins", "loss": "losses", "tie": "ties"}[result]] += 1
    rounds = p.get("rounds") or stats.get("rounds") or 0
    for k in SUM_KEYS:
        if k == "rounds":
            prof[k] += rounds
        elif k == "dmg" and "dmg" not in p:
            prof[k] += round((p.get("adr") or 0) * rounds)
        else:
            prof[k] += p.get(k) or 0
    prof["rating_rounds"] += (p.get("rating") or 0) * rounds
    prof["moving"] += moving
    prof["nades"] += sum((p.get("thrown") or {}).values())
    for n in prof["multi"]:
        prof["multi"][n] += (p.get("multi") or {}).get(n, 0)
    if p.get("preaim") is not None:
        prof["preaim"].append((p["preaim"], p.get("fights") or 1))
    if p.get("ttd") is not None:
        prof["ttd"].append((p["ttd"], p.get("fights") or 1))
    ek, ed = p.get("entry_k", 0), p.get("entry_d", 0)
    rated = ratings.compute(p)
    sc = {k: rated[k]["score"] for k, _t in ratings.CATEGORIES}
    prof["matches"].append({
        "r_utility": sc["utility"], "r_aim": sc["aim"], "r_pos": sc["positioning"],
        "rated": rated, "rounds": rounds,
        "path": entry["path"], "mtime": entry.get("mtime") or 0, "map": stats.get("map", ""),
        "result": result, "score": (a, b), "k": p.get("k", 0), "d": p.get("d", 0),
        "a": p.get("a", 0), "rating": p.get("rating") or 0, "adr": p.get("adr") or 0,
        "acc": p.get("accuracy"), "entry_pct": round(100 * ek / (ek + ed)) if ek + ed else None,
        "moving": moving, "name": p.get("name", "")})


def rating_summary(matches):
    """For the rating cards: {key: {"score", "recent", "trend", "parts"}} where score is the
    rounds-weighted average over all matches, recent the same over the last RECENT_N, trend
    recent minus score, and parts each part's average score (same layout as ratings.py)."""
    out = {}
    newest_first = sorted(matches, key=lambda m: -m["mtime"])
    for key, _title in ratings.CATEGORIES:
        rated = [(m["rated"][key], m.get("rounds") or 1) for m in newest_first
                 if m.get("rated") and m["rated"][key]["score"] is not None]
        if not rated:
            out[key] = {"score": None, "recent": None, "trend": None, "parts": []}
            continue
        score = _wavg([(r["score"], n) for r, n in rated])
        recent = _wavg([(r["score"], n) for r, n in rated[:RECENT_N]])
        parts = []
        for i, pt in enumerate(rated[0][0]["parts"]):
            have = [(r["parts"][i]["score"], n) for r, n in rated
                    if i < len(r["parts"]) and r["parts"][i]["score"] is not None]
            avg = _wavg(have)
            parts.append({"label": pt["label"], "weight": pt["weight"],
                          "score": None if avg is None else int(round(avg)),
                          "value": ""})
        out[key] = {"score": int(round(score)), "recent": int(round(recent)),
                    "trend": int(round(recent - score)) if len(rated) > RECENT_N else None,
                    "parts": parts, "matches": len(rated)}
    return out


def _wavg(pairs):
    total = sum(w for _v, w in pairs)
    return sum(v * w for v, w in pairs) / total if total else None


def totals(prof):
    """The page's numbers for one profile, as a dict of plain values (None = no data)."""
    n = len(prof["matches"])
    r = prof["rounds"]
    k, d = prof["k"], prof["d"]
    ek, ed = prof["entry_k"], prof["entry_d"]
    played = prof["wins"] + prof["losses"] + prof["ties"]

    def per(v, by):
        return v / by if by else None

    return {
        "matches": n, "wins": prof["wins"], "losses": prof["losses"], "ties": prof["ties"],
        "winrate": per(100 * prof["wins"], played),
        "rating": per(prof["rating_rounds"], r), "kd": k / d if d else (float(k) if k else None),
        "k": k, "d": d, "a": prof["a"], "adr": per(prof["dmg"], r),
        "hs": per(100 * prof["hs"], k), "kast": per(100 * prof["kast_rounds"], r),
        "acc": per(100 * prof["hits"], prof["shots"]),
        "head_acc": per(100 * prof["head_hits"], prof["hits"]),
        "shots": prof["shots"], "hits": prof["hits"],
        "preaim": _wavg(prof["preaim"]), "ttd": _wavg(prof["ttd"]),
        "moving": prof["moving"], "moving_pm": per(prof["moving"], n),
        "entry_k": ek, "entry_d": ed, "entry_att": ek + ed,
        "entry_pct": per(100 * ek, ek + ed), "entry_rate": per(100 * (ek + ed), r),
        "entry_wins": prof["entry_wins"], "trades": prof["trades"],
        "multi": dict(prof["multi"]),
        "flashed_pm": per(prof["flashed"], n), "flashed": prof["flashed"],
        "fa": prof["flash_assists"], "blind_pm": per(prof["blind_time"], n),
        "team_flashed": prof["team_flashed"],
        "util_pr": per(prof["util_dmg"], r), "util_dmg": prof["util_dmg"],
        "he_dmg": prof["he_dmg"], "molly_dmg": prof["molly_dmg"],
        "nades_pm": per(prof["nades"], n), "nades": prof["nades"],
        "wasted": prof["flash_wasted"] + prof["he_wasted"] + prof["molly_wasted"],
        "wasted_pct": per(100 * (prof["flash_wasted"] + prof["he_wasted"]
                                 + prof["molly_wasted"]), prof["nades"]),
        "unused_pm": per(prof["unused"], n), "unused_value": prof["unused_value"],
        "unused": prof["unused"],
        "smokes": prof["smokes"], "smoke_enemies": prof["smoke_enemies"],
        "smoke_enemies_pm": per(prof["smoke_enemies"], n),
        "smoke_denied_pm": per(prof["smoke_denied"], n),
        "smoke_per": per(prof["smoke_denied"], prof["smokes"]),
        "smoke_wasted": prof["smoke_wasted"],
        "smoke_wasted_pct": per(100 * prof["smoke_wasted"], prof["smokes"]),
    }


def _f(v, fmt="{:.0f}", none="-"):
    return none if v is None else fmt.format(v)


# ------------------------------------------------------------------ the page
def _classes():
    from cs2overlay.ui import qtk as tk

    class PlayerStatsPage:
        """Sidebar page. demos_fn() -> [(entry, out_dir)]; my_ids_fn() -> your SteamIDs;
        on_open(path) opens a demo's match page; date_fn(ts) -> short date text."""

        def __init__(self, parent, demos_fn, my_ids_fn, speeds_path, on_open, date_fn):
            c = ui.COLORS
            self.demos_fn, self.my_ids_fn, self.speeds_path = demos_fn, my_ids_fn, speeds_path
            self.on_open, self.date_fn = on_open, date_fn
            self.alive, self.key, self.metric = True, ME, "rating"
            self.data, self._after = None, None

            self.win = tk.Frame(parent, bg=c["BG"])
            head = tk.Frame(self.win, bg=c["BG"])
            head.pack(fill="x", padx=PAD, pady=(20, 6))
            right = tk.Frame(head, bg=c["BG"])
            right.pack(side="right", anchor="s")
            text = tk.Frame(head, bg=c["BG"])
            text.pack(side="left", fill="x", expand=True)
            tk.Label(text, text="Player stats", bg=c["BG"], fg=c["FG"], font=(BOLD, 22),
                     anchor="w").pack(fill="x")
            self.subtitle = tk.Label(text, text="", bg=c["BG"], fg=c["DIM"], font=(FONT, 10),
                                     anchor="w")
            self.subtitle.pack(fill="x")
            self.pick_btn = ui.Button(right, "Player: You  ▾", self.open_menu, kind="accent",
                                      surface=c["BG"])
            self.pick_btn.pack(side="right")
            ui.Button(right, "Refresh", lambda: self.refresh(force=True),
                      surface=c["BG"]).pack(side="right", padx=(0, 8))

            self.scroll = ui.ScrollFrame(self.win, bg=c["BG"])
            self.scroll.pack(fill="both", expand=True)
            self.body = self.scroll.body

        # ---- hooks
        def on_show(self):
            self.refresh()

        def close(self):
            self.alive = False

        # ---- data
        def _signature(self, demos, my_ids):
            """Changes when anything the page shows could have changed (a demo added or
            removed, a stats file rewritten, another 'you')."""
            def mtime(path):
                try:
                    return os.path.getmtime(path)
                except (OSError, TypeError):
                    return 0
            files = tuple((e.get("path"), d, mtime(os.path.join(d, matchstats.STATS_FILE)),
                           mtime(os.path.join(d, "shots.json"))) if d else (e.get("path"), d)
                          for e, d in demos)
            return files, tuple(my_ids or ()), mtime(self.speeds_path)

        def refresh(self, force=False):
            if self._after is not None:
                try:
                    self.win.after_cancel(self._after)
                except Exception:
                    pass
                self._after = None
            demos, my_ids = self.demos_fn(), self.my_ids_fn()
            try:
                sig = self._signature(demos, my_ids)
            except Exception:
                sig = None
            # nothing changed since the page was drawn: keep it as it is (no rebuild)
            if not force and sig is not None and sig == getattr(self, "_sig", None) \
                    and self.data is not None and not self.data["pending"]:
                return
            self._sig = sig
            try:
                self.data = collect(demos, my_ids, self.speeds_path)
            except Exception as exc:
                print(f"could not add up the player stats: {exc}")
                self.data = {"players": {}, "pending": 0, "read": 0}
            players = self.data["players"]
            if self.key not in players:
                self.key = ME if ME in players else self._most_played()
            self.draw()
            if self.data["pending"] and self.alive:  # look again once more demos are updated
                self._after = self.win.after(5000, self._refresh_if_shown)

        def _refresh_if_shown(self):
            self._after = None
            if self.alive and self.win.winfo_ismapped():
                self.refresh(force=True)

        def _most_played(self):
            players = self.data["players"]
            return max(players, key=lambda s: len(players[s]["matches"])) if players else None

        def open_menu(self):
            c = ui.COLORS
            players = (self.data or {}).get("players") or {}
            menu = tk.Menu(self.win, tearoff=0, bg=c["PANEL"], fg=c["FG"], bd=0,
                           activebackground=c["SELECT"], activeforeground=c["FG"],
                           font=(FONT, 10))
            if ME in players:
                menu.add_command(label=f"You   ({len(players[ME]['matches'])} matches)",
                                 command=lambda: self.pick(ME))
                menu.add_separator()
            others = sorted((s for s in players if s != ME),
                            key=lambda s: (-len(players[s]["matches"]),
                                           players[s]["name"].lower()))
            for sid in others[:40]:
                n = len(players[sid]["matches"])
                menu.add_command(label=f"{players[sid]['name'] or sid}   ({n} match"
                                       f"{'es' if n != 1 else ''})",
                                 command=lambda s=sid: self.pick(s))
            if not players:
                menu.add_command(label="No players yet", state="disabled")
            b = self.pick_btn
            menu.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height() + 4)

        def pick(self, key):
            self.key = key
            self.draw()

        def set_metric(self, value):
            self.metric = value
            if getattr(self, "trend_cv", None) is not None:
                self.draw_trend()

        # ---- drawing
        def _section(self, text):
            c = ui.COLORS
            tk.Label(self.body, text=text, bg=c["BG"], fg=c["DIM"], font=(BOLD, 8),
                     anchor="w").pack(fill="x", padx=PAD, pady=(18, 8))

        def _grid(self):
            g = tk.Frame(self.body, bg=ui.COLORS["BG"])
            g.pack(fill="x", padx=PAD)
            return g

        def _tile(self, g, row, col, label, value, note="", tone=None):
            c = ui.COLORS
            t = ui.StatTile(g, label, surface=c["BG"])
            t.grid(row=row, column=col, sticky="ew", padx=(0 if col == 0 else 8, 0),
                   pady=(0, 8))
            g.grid_columnconfigure(col, weight=1, uniform="tiles")
            t.set(value, note, tone)

        def draw(self):
            c = ui.COLORS
            for w in self.body.winfo_children():
                w.destroy()
            self.trend_cv = None
            data = self.data or {"players": {}, "pending": 0, "read": 0}
            prof = data["players"].get(self.key) if self.key else None
            who = "You" if self.key == ME else (prof["name"] if prof else "-")
            self.pick_btn.configure(text=f"Player: {matchcards.fit_text(who, (BOLD, 10), 150)}"
                                         f"  ▾")
            sub = f"Over {data['read']} read demo{'s' if data['read'] != 1 else ''}"
            if data["pending"]:
                sub += (f"   ·   {data['pending']} more being updated in the background "
                        f"(a few seconds each)")
            self.subtitle.configure(text=sub)
            if prof is None:
                card = ui.Card(self.body, surface=c["BG"])
                card.pack(fill="x", padx=PAD, pady=(16, 0))
                msg = ("No stats yet. Read a demo on the Demos page and it shows up here."
                       if not data["players"] else
                       "You weren't found in any read demo yet. Pick a player at the top right.")
                tk.Label(card.body, text=msg, bg=c["PANEL"], fg=c["DIM"], font=(FONT, 10),
                         anchor="w").pack(fill="x")
                return
            t = totals(prof)
            you = self.key == ME

            # ---- overview
            self._section("OVERVIEW")
            g = self._grid()
            rec = f"{t['wins']}W  {t['losses']}L" + (f"  {t['ties']}T" if t["ties"] else "")
            wr = t["winrate"]
            self._tile(g, 0, 0, "Record", rec,
                       f"{_f(wr)}% win rate · {t['matches']} matches" if wr is not None else "",
                       None if wr is None else "GREEN" if wr > 50 else "RED" if wr < 50 else None)
            rt = t["rating"]
            self._tile(g, 0, 1, "Rating", _f(rt, "{:.2f}"), "HLTV 1.0, average per round",
                       None if rt is None else "GREEN" if rt >= 1.1 else
                       "RED" if rt < 0.9 else None)
            kd = t["kd"]
            self._tile(g, 0, 2, "K / D", _f(kd, "{:.2f}"), f"{t['k']} K  {t['d']} D  {t['a']} A",
                       None if kd is None else "GREEN" if kd > 1 else "RED" if kd < 1 else None)
            self._tile(g, 0, 3, "ADR", _f(t["adr"]), "damage per round")
            self._tile(g, 1, 0, "HS %", _f(t["hs"], "{:.0f}%"), "of kills were headshots")
            self._tile(g, 1, 1, "KAST", _f(t["kast"], "{:.0f}%"),
                       "kill, assist, survive or trade")
            acc = t["acc"]
            self._tile(g, 1, 2, "Accuracy", _f(acc, "{:.0f}%"),
                       f"head {_f(t['head_acc'], '{:.0f}%')} · {t['hits']} of {t['shots']} hit"
                       if t["shots"] else "no shots")
            self._tile(g, 1, 3, "Moving shots", _f(t["moving_pm"], "{:.1f}"),
                       f"per match · {t['moving']} in total",
                       "AMBER" if (t["moving_pm"] or 0) >= 5 else None)

            # ---- 0-100 ratings
            summary = rating_summary(prof["matches"])
            self._section(f"RATINGS  ·  0-100, average over every match  ·  arrow = last "
                          f"{RECENT_N} matches against that")
            rg = self._grid()
            for col, (key, title) in enumerate(ratings.CATEGORIES):
                sm = summary[key]
                card = ratingview.RatingCard(rg, title, surface=c["BG"])
                card.grid(row=0, column=col, sticky="new", padx=(0 if col == 0 else 8, 0),
                          pady=(0, 8))
                rg.grid_columnconfigure(col, weight=1, uniform="ratings")
                note = (f"last {RECENT_N}: {sm['recent']}  ·  {sm['matches']} matches"
                        if sm["score"] is not None else "no rated matches yet")
                card.set(sm, note, sm["trend"])

            # ---- trend
            head = tk.Frame(self.body, bg=c["BG"])
            head.pack(fill="x", padx=PAD, pady=(18, 8))
            tk.Label(head, text=f"TREND  ·  last {min(TREND_N, t['matches'])} matches",
                     bg=c["BG"], fg=c["DIM"], font=(BOLD, 8), anchor="w").pack(side="left")
            ui.Segmented(head, METRICS, self.metric, self.set_metric, surface=c["BG"],
                         min_width=56).pack(side="right")
            card = ui.Card(self.body, pad=12, surface=c["BG"])
            card.pack(fill="x", padx=PAD)
            self.trend_cv = tk.Canvas(card.body, height=170, bd=0, highlightthickness=0,
                                      bg=c["PANEL"])
            self.trend_cv.pack(fill="x")
            self.trend_matches = list(reversed(prof["matches"][:TREND_N]))
            self.trend_cv.bind("<Configure>", lambda e: self.draw_trend())

            # ---- opening duels
            self._section("OPENING DUELS  ·  the first kill of each round")
            g = self._grid()
            ek, ed = t["entry_k"], t["entry_d"]
            self._tile(g, 0, 0, "Opening duels", f"{ek} - {ed}", "won - lost",
                       "GREEN" if ek > ed else "RED" if ek < ed else None)
            pct = t["entry_pct"]
            self._tile(g, 0, 1, "Opening win rate", _f(pct, "{:.0f}%"), "of opening duels won",
                       None if pct is None else "GREEN" if pct > 50 else
                       "RED" if pct < 50 else None)
            self._tile(g, 0, 2, "Takes the first fight", _f(t["entry_rate"], "{:.0f}%"),
                       "of rounds played")
            self._tile(g, 0, 3, "Rounds won after", f"{t['entry_wins']} / {ek}" if ek else "-",
                       f"after {'your' if you else 'their'} opening kill")

            # ---- utility
            self._section("UTILITY  ·  per match unless it says otherwise")
            g = self._grid()
            self._tile(g, 0, 0, "Enemies flashed", _f(t["flashed_pm"], "{:.1f}"),
                       f"{_f(t['blind_pm'], '{:.1f}')}s blind · {t['team_flashed']} team flashes")
            self._tile(g, 0, 1, "Flash assists", str(t["fa"]), "in total")
            self._tile(g, 0, 2, "Utility damage", _f(t["util_pr"], "{:.1f}"),
                       f"per round · HE {t['he_dmg']} · fire {t['molly_dmg']}")
            self._tile(g, 0, 3, "Grenades thrown", _f(t["nades_pm"], "{:.0f}"),
                       f"{t['nades']} in total")
            wp = t["wasted_pct"]
            self._tile(g, 1, 0, "No effect", _f(wp, "{:.0f}%"),
                       f"{t['wasted']} grenades hit nobody",
                       "AMBER" if (wp or 0) >= 50 else None)
            self._tile(g, 1, 1, "Unused at death", _f(t["unused_pm"], "{:.1f}"),
                       f"grenades · ${t['unused_value']:,} in total",
                       "AMBER" if (t["unused_pm"] or 0) >= 2 else None)
            self._tile(g, 1, 2, "Trade kills", str(t["trades"]), "avenged a teammate, in total")
            multi = t["multi"]
            note = "   ".join(f"{n}k ×{multi[n]}" for n in ("2", "3", "4", "5") if multi.get(n))
            self._tile(g, 1, 3, "Multi-kill rounds", str(sum(multi.values())), note or "none")
            sp = t["smoke_wasted_pct"]
            self._tile(g, 2, 0, "Enemies blocked by smokes", _f(t["smoke_enemies_pm"], "{:.1f}"),
                       f"{t['smoke_enemies']} in total · {t['smokes']} smokes")
            self._tile(g, 2, 1, "Vision denied", _f(t["smoke_denied_pm"], "{:.0f}s"),
                       "enemy view of your team, blocked" if you else
                       "enemy view of their team, blocked")
            self._tile(g, 2, 2, "Per smoke", _f(t["smoke_per"], "{:.1f}s"),
                       "of enemy vision denied, on average")
            self._tile(g, 2, 3, "Smokes that blocked nothing", _f(sp, "{:.0f}%"),
                       f"{t['smoke_wasted']} of {t['smokes']} smokes" if t["smokes"] else
                       "no smokes", "AMBER" if (sp or 0) >= 50 else None)

            # ---- matches
            self._section("MATCHES  ·  click one to open it")
            card = ui.Card(self.body, pad=8, surface=c["BG"])
            card.pack(fill="x", padx=PAD)
            for m in prof["matches"][:LIST_N]:
                self._match_row(card.body, m)
            tk.Frame(self.body, bg=c["BG"], height=24).pack(fill="x")

        def _match_row(self, parent, m):
            c = ui.COLORS
            base, hover = c["PANEL"], matchcards.mix(c["PANEL"], c["FG"], 0.06)
            row = tk.Frame(parent, bg=base, cursor="hand2")
            row.pack(fill="x", pady=1)
            tone = {"win": c["GREEN"], "loss": c["RED"]}.get(m["result"], c["AMBER"])
            chip = tk.Canvas(row, width=54, height=26, bd=0, highlightthickness=0, bg=base)
            chip.pack(side="left", padx=(6, 10), pady=4)
            chip.create_polygon(ui.round_points(0, 3, 52, 23, 8), smooth=True,
                                fill=matchcards.mix(base, tone, 0.22), outline="")
            chip.create_text(26, 13, text=m["result"].upper(), fill=tone, font=(BOLD, 8))
            cols = [
                (f"{m['score'][0]} : {m['score'][1]}", 8, BOLD, c["FG"]),
                (matchinfo.map_label(m["map"]) or m["map"] or "?", 12, BOLD, c["FG"]),
                (self.date_fn(m["mtime"]), 13, FONT, c["DIM"]),
                (f"{m['k']} / {m['d']} / {m['a']}", 11, FONT, c["FG"]),
                (f"{m['adr']:.0f} ADR", 8, FONT, c["DIM"]),
                (f"{m['moving']} moving", 10, FONT, c["AMBER"] if m["moving"] else c["DIM"]),
            ]
            parts = [row, chip]
            for text, width, font, fg in cols:
                lab = tk.Label(row, text=text, bg=base, fg=fg, font=(font, 10), width=width,
                               anchor="w")
                lab.pack(side="left")
                parts.append(lab)
            r = m["rating"]
            tone_r = "GREEN" if r >= 1.1 else "RED" if r < 0.9 else None
            lab = tk.Label(row, text=f"{r:.2f}", bg=base, fg=c[tone_r] if tone_r else c["FG"],
                           font=(BOLD, 10), anchor="e")
            lab.pack(side="right", padx=(0, 12))
            parts.append(lab)
            for key, short in (("r_pos", "P"), ("r_aim", "A"), ("r_utility", "U")):
                v = m.get(key)
                lab = tk.Label(row, text=f"{short} {'-' if v is None else v}", bg=base,
                               fg=ratingview.tone(v), font=(BOLD, 10), width=5, anchor="e")
                lab.pack(side="right", padx=(0, 10 if key == "r_pos" else 2))
                parts.append(lab)

            def paint(color):
                for w in parts:
                    w.configure(bg=color)
            for w in parts:
                w.bind("<Enter>", lambda e: paint(hover))
                w.bind("<Leave>", lambda e: paint(base))
                w.bind("<Button-1>", lambda e: self.on_open(m["path"]))

        def draw_trend(self):
            cv, c = self.trend_cv, ui.COLORS
            try:
                w, h = cv.winfo_width(), int(cv.cget("height"))
            except tk.TclError:
                return
            cv.delete("all")
            ms = self.trend_matches
            vals = [m.get(self.metric) for m in ms]
            pts = [(i, v) for i, v in enumerate(vals) if v is not None]
            if w < 100 or not pts:
                cv.create_text(w / 2, h / 2, text="Not enough matches yet.", fill=c["DIM"],
                               font=(FONT, 10))
                return
            top, bottom, left, right = 36, h - 24, 44, w - 16
            ref = 1.0 if self.metric == "rating" else \
                50 if self.metric in ("entry_pct",) + RATING_METRICS else \
                sum(v for _i, v in pts) / len(pts)
            lo = min([v for _i, v in pts] + [ref])
            hi = max([v for _i, v in pts] + [ref])
            span = (hi - lo) or (1 if self.metric == "rating" else 10)
            lo, hi = lo - span * 0.15, hi + span * 0.15
            if self.metric != "rating":
                lo = max(0, lo)
            if self.metric in RATING_METRICS:
                hi = min(100, hi)

            def y_of(v):
                return bottom - (bottom - top) * (v - lo) / (hi - lo)

            def fmt(v):
                return f"{v:.2f}" if self.metric == "rating" else f"{v:.0f}" + \
                    ("%" if self.metric in ("acc", "entry_pct") else "")

            n = len(ms)
            slot = (right - left) / max(1, n)

            def x_of(i):
                return left + slot * (i + 0.5)

            yr = y_of(ref)
            cv.create_line(left, yr, right, yr, fill=c["BORDER"], dash=(3, 4))
            label = {"rating": "1.00", "entry_pct": "50%", "r_utility": "50", "r_aim": "50",
                     "r_pos": "50"}.get(self.metric, "average")
            cv.create_text(left - 6, yr, text=label if label != "average" else fmt(ref),
                           anchor="e", fill=c["DIM"], font=(FONT, 8))
            if len(pts) > 1:
                line = []
                for i, v in pts:
                    line += [x_of(i), y_of(v)]
                cv.create_line(*line, fill=c["ACCENT"], width=2.4, smooth=False,
                               capstyle="round", joinstyle="round")
            for i, v in pts:
                x, y = x_of(i), y_of(v)
                tone = {"win": c["GREEN"], "loss": c["RED"]}.get(ms[i]["result"], c["AMBER"])
                cv.create_oval(x - 5, y - 5, x + 5, y + 5, fill=tone, outline=c["PANEL"],
                               width=2)
                if slot >= 34:
                    cv.create_text(x, y - 13, text=fmt(v), fill=c["FG"], font=(FONT, 8))
            for i, m in enumerate(ms):
                if slot >= 44 or i in (0, n - 1):
                    name = (matchinfo.map_label(m["map"]) or m["map"] or "")[:9]
                    cv.create_text(x_of(i), bottom + 13, text=name, fill=c["DIM"],
                                   font=(FONT, 8))
            cv.create_text(right, 8, text="oldest → newest   ·   green = win, red = loss",
                           anchor="ne", fill=c["DIM"], font=(FONT, 8))

    return {"PlayerStatsPage": PlayerStatsPage}


def PlayerStatsPage(*args, **kwargs):
    return _classes()["PlayerStatsPage"](*args, **kwargs)
