"""
overlay.py - the on-screen overlay for CS2 demos (version 4: styled like the app).

Shows, for whichever player you are spectating in a demo:
  - a running graph of their speed over the last 5 seconds (newest on the right)
      * the line is green while they are under the weapon's accurate-speed limit
        and red while they are over it
      * the dashed line is that limit (it steps when they switch weapons)
      * every shot is a marker on the line at the moment it was fired:
        green dot = hit, red X = miss
  - above the graph: the weapon, the player's name and an ACCURATE / TOO FAST chip
  - underneath the graph: tiles with the current speed, the accurate-speed limit, hits /
    shots so far and the hit rate
  The panel has rounded corners: the window is painted with a key colour outside them that
  Windows makes see-through.
  - a quick red flash around the panel when the player fires a bullet while moving too fast
    (the same "bad moment" the app lists on the match page, see badmoments.py). It can be
    switched off in the app's Settings (OverlayUI.flash_enabled).

The panel sits at the bottom center of the screen, just above CS2's own player info.

It reads the files made by parse_demo.py and build_thresholds.py, and gets the
spectated player and timing from CS2 Game State Integration (see the .cfg file).
It is a separate window: it does not touch the CS2 process or its memory.

Needs sync_test.py in the same folder (cs2overlay/overlay). Windows only for the click-through part.

Usage (from the project's top folder):
  py -3.12 -m cs2overlay.overlay.overlay --out out/
Options:
  --bottom N         pixels between the panel and the bottom of the screen (default 130).
                     Raise it to move the panel up, lower it to move it down.
  --x N --y N        put the panel at an exact screen position instead (overrides the
                     bottom-center placement)
  --alpha 0.0-1.0    window opacity (default 0.9)
  --width N          panel width in pixels (default 640; the graph gets wider with it)
  --window SECONDS   length of the graph (default 5)
  --smooth SECONDS   how much to smooth the line (default 0.2, 0 = raw)
  --tick-offset N    timing correction in ticks (default 4, from the calibration)
Stop with Ctrl+C in the console, or close the console window.
CS2 must run in "Fullscreen Windowed" (borderless) mode, or the overlay is hidden.
"""

import argparse
import json
import os
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np

from cs2overlay.overlay import sync_test as st
HOST, PORT = "127.0.0.1", 3000

PRETTY = {
    "ak47": "AK-47", "m4a1": "M4A4", "m4a1_silencer": "M4A1-S", "famas": "FAMAS",
    "galilar": "Galil", "aug": "AUG", "sg556": "SG 553", "awp": "AWP", "ssg08": "SSG 08",
    "scar20": "SCAR-20", "g3sg1": "G3SG1", "glock": "Glock", "hkp2000": "P2000",
    "usp_silencer": "USP-S", "p250": "P250", "elite": "Dualies", "fiveseven": "Five-SeveN",
    "tec9": "Tec-9", "cz75a": "CZ75", "deagle": "Deagle", "revolver": "R8",
    "mac10": "MAC-10", "mp9": "MP9", "mp7": "MP7", "mp5sd": "MP5-SD", "ump45": "UMP-45",
    "p90": "P90", "bizon": "PP-Bizon", "nova": "Nova", "xm1014": "XM1014", "mag7": "MAG-7",
    "sawedoff": "Sawed-Off", "m249": "M249", "negev": "Negev", "knife": "Knife",
    "c4": "C4", "taser": "Zeus", "smokegrenade": "Smoke", "flashbang": "Flash",
    "hegrenade": "HE", "molotov": "Molotov", "incgrenade": "Incendiary", "decoy": "Decoy",
}
DEFAULT_MAX_SPEED = 250.0
BURST_GAP = 0.5     # seconds without shooting before the next shot starts a new burst
LOOK_SECONDS = 1.0
HURT_MERGE_TICKS = 6  # hits on the player this close together share one marker  # how far around the first shot to look for the moment speed got accurate
MAX_SAMPLES = 320  # graph points; more than this would be finer than the pixels
FLASH_SECONDS = 0.6   # how long the red "shot while moving" flash takes to fade
FLASH_NEW = 0.5       # a moving shot only flashes if it is this recent (seconds of demo time),
                      # so skipping around in the demo doesn't set it off

# Panel geometry (pixels): a header row (weapon, player, accuracy chip), the graph in its
# own rounded box, and a row of small stat tiles at the bottom.
W = 640
INSET = 14                     # space between the panel edge and its contents
HEAD_Y = 30                    # centre line of the header row
BOX_Y0, BOX_Y1 = 50, 160       # the graph box
GX0, GX1 = INSET + 10, W - INSET - 10
GY0, GY1 = BOX_Y0 + 12, BOX_Y1 - 18
AXIS_Y = BOX_Y1 - 9
TILE_Y0, TILE_Y1 = 170, 218    # the stat tiles
H = 232
YMAX = 260.0
RADIUS = 16


def set_width(width):
    """Change the panel width. Everything that depends on it is recalculated."""
    global W, GX1
    W = int(width)
    GX1 = W - INSET - 10


# parts of the overlay that can be switched off in the app's Settings
PARTS = (("header", "Weapon, player name and ACCURATE / TOO FAST chip"),
         ("graph", "Speed graph"),
         ("speed", "Speed tile"), ("limit", "Accurate-below tile"),
         ("first", "First shot vs stop tile"), ("rate", "Hit rate tile"))
TILE_PARTS = ("speed", "limit", "first", "rate")
DEFAULT_PARTS = {key: True for key, _ in PARTS}


def clean_parts(parts):
    """A full {part: bool} dict from whatever was saved (missing parts are on)."""
    out = dict(DEFAULT_PARTS)
    if isinstance(parts, dict):
        out.update({k: bool(v) for k, v in parts.items() if k in out})
    return out


def layout(parts):
    """Stacks the parts that are on from the top and sets the panel height H (and the graph's
    coordinates, which build_graph uses)."""
    global HEAD_Y, BOX_Y0, BOX_Y1, GY0, GY1, AXIS_Y, TILE_Y0, TILE_Y1, H
    y, bottom = 14, 0
    if parts["header"]:
        HEAD_Y = y + 16
        bottom = HEAD_Y + 16
        y = HEAD_Y + 20
    if parts["graph"]:
        BOX_Y0, BOX_Y1 = y, y + 110
        GY0, GY1 = BOX_Y0 + 12, BOX_Y1 - 18
        AXIS_Y = BOX_Y1 - 9
        bottom = BOX_Y1
        y = BOX_Y1 + 10
    if any(parts[k] for k in TILE_PARTS):
        TILE_Y0, TILE_Y1 = y, y + 48
        bottom = TILE_Y1
    H = max(60, bottom + 14)


def pretty(weapon):
    if not weapon:
        return "-"
    return PRETTY.get(weapon, weapon.upper())


def graph_y(speed):
    return GY1 - max(0.0, min(speed / YMAX, 1.0)) * (GY1 - GY0)


def smooth_segments(ticks, values, gap_ticks, n):
    """Smooth `values` with a soft bell-shaped kernel n samples wide.

    Smoothing never crosses a gap in the data (a death, a skip), so the line does not
    blend across moments that are not next to each other. n <= 1 returns the input."""
    values = np.asarray(values, dtype=float)
    if n <= 1 or len(values) < 3:
        return values
    n += (n % 2 == 0)  # kernel width must be odd
    kernel = np.hanning(n + 2)[1:-1]
    out = np.empty_like(values)
    breaks = np.flatnonzero(np.diff(ticks) > gap_ticks) + 1
    start = 0
    for end in list(breaks) + [len(values)]:
        seg = values[start:end]
        half = len(kernel) // 2
        # "full" + crop keeps the length right even when the segment is shorter than the kernel
        num = np.convolve(seg, kernel, mode="full")[half:half + len(seg)]
        den = np.convolve(np.ones(len(seg)), kernel, mode="full")[half:half + len(seg)]
        out[start:end] = num / den  # dividing by den fixes the edges
        start = end
    return out


# ------------------------------------------------------------------- engine
class Engine:
    """All the data logic. No GUI in here, so it can be tested on its own."""

    def __init__(self, out_dir, tick_offset=4, round_offset=0, round_time=115.0,
                 bomb_time=40.0, window_seconds=5.0, smooth_seconds=0.2, thresholds_file=None):
        with open(os.path.join(out_dir, "rounds.json")) as f:
            r = json.load(f)
        self.rounds = st.build_rounds(r)
        self.tickrate = float(r.get("tickrate", 64.0))
        self.tick_offset = tick_offset
        self.round_offset = round_offset
        self.round_time = round_time
        self.bomb_time = bomb_time
        self.window_seconds = window_seconds
        self.smooth_seconds = smooth_seconds

        # speeds: the demo's own table is the fallback; the measured speeds (a file shared by all
        # demos, written by the app) override it weapon by weapon and are reloaded when they change
        self.base_thresholds = {}
        tpath = os.path.join(out_dir, "weapon_thresholds.json")
        if os.path.exists(tpath):
            with open(tpath) as f:
                self.base_thresholds = json.load(f)
        self.thresholds = dict(self.base_thresholds)
        self.thresholds_file = thresholds_file
        self._thr_stamp = None
        self._thr_checked = 0.0
        self.refresh_thresholds(time.time(), force=True)

        print("Loading ticks.csv (this takes a few seconds) ...")
        self.ticks = st.TickData(os.path.join(out_dir, "ticks.csv"))
        self.shots = self._load_shots(os.path.join(out_dir, "shots.json"))
        self.hurts_path = os.path.join(out_dir, "hurts.json")
        self.hurts, self._hurts_checked = None, 0.0  # loaded when the file exists (see below)
        self.keys_path = os.path.join(out_dir, "keys_v2.json")
        self.keys, self._keys_checked = None, 0.0
        print(f"Loaded {len(self.rounds)} rounds, {len(self.ticks.by_player)} players, "
              f"tick rate {self.tickrate}.")
        # a player-view demo only holds reliable data for the player who recorded it
        self.only_player = None
        try:
            from cs2overlay.stats import gundata
            self.only_player = gundata.demo_single_player(out_dir)
        except Exception:
            pass
        if self.only_player:
            print(f"Only one player in this demo: {self.only_player[1]}")

        self.lock = threading.Lock()
        self.last = None
        self.prev = None
        self.status = "Waiting for CS2 ... open a demo"

    def moving_shot(self, sid, tick):
        """Tick of the player's latest bullet fired while too fast (badmoments.py), up to this
        tick, or None. Worked out again when the speed limits change."""
        if getattr(self, "_flag_src", None) is not self.thresholds:
            self._flag_src = self.thresholds
            self._flagged = {}
            try:
                from cs2overlay.stats import badmoments
                lim = {}
                for w, row in self.thresholds.items():
                    try:
                        lim[w] = float(row.get("accurate_speed"))
                    except (AttributeError, TypeError, ValueError):
                        pass
                rows = [r for _t, _h, lst in self.shots.values() for r in lst]
                self._flagged = {k: np.array(v)
                                 for k, v in badmoments.flagged_ticks(rows, lim).items()}
            except Exception:
                traceback.print_exc()
        ft = self._flagged.get(sid)
        if ft is None or not len(ft):
            return None
        i = int(np.searchsorted(ft, tick, side="right"))
        return int(ft[i - 1]) if i > 0 else None

    @staticmethod
    def _load_shots(path):
        with open(path) as f:
            rows = json.load(f)
        by = {}
        for s in rows:
            by.setdefault(str(s["steamid"]), []).append(s)
        out = {}
        for sid, lst in by.items():
            lst.sort(key=lambda s: s["tick"])
            ticks = np.array([s["tick"] for s in lst])
            hits = np.cumsum([1 if s["hit"] else 0 for s in lst])
            out[sid] = (ticks, hits, lst)
        return out

    def _load_hurts(self, now):
        """Damage the player took (hurts.json). Demos read before it existed get it added by
        the app a little later, so keep looking for the file every few seconds."""
        if self.hurts is not None or now - self._hurts_checked < 5.0:
            return
        self._hurts_checked = now
        try:
            with open(self.hurts_path) as f:
                rows = json.load(f)
        except (OSError, ValueError, AttributeError):
            return
        by = {}
        for h in rows:
            by.setdefault(str(h["steamid"]), []).append((int(h["tick"]), int(h.get("dmg") or 0)))
        self.hurts = {sid: (np.array([t for t, _ in v]), [d for _, d in v])
                      for sid, v in ((k, sorted(v)) for k, v in by.items())}

    def _load_keys(self, now):
        """Held keys (keys_v2.json): {steamid: (ticks, masks)}. Like hurts.json it can arrive later."""
        if self.keys is not None or now - self._keys_checked < 5.0:
            return
        self._keys_checked = now
        try:
            with open(self.keys_path) as f:
                data = json.load(f)
            self.keys = {str(sid): (np.array([r[0] for r in rows]), [r[1] for r in rows])
                         for sid, rows in data.items() if rows}
        except (OSError, ValueError, AttributeError, TypeError, IndexError):
            return

    def keys_at(self, sid, tick):
        """The key mask the player held at this tick (see KEY_BITS), or None if unknown."""
        k = (getattr(self, "keys", None) or {}).get(sid)
        if k is None:
            return None
        i = int(np.searchsorted(k[0], tick, side="right")) - 1
        return k[1][i] if i >= 0 else 0

    def refresh_thresholds(self, now, force=False):
        """Picks up a new measured-speeds file (checked every few seconds)."""
        path = self.thresholds_file
        if not path or (not force and now - self._thr_checked < 5.0):
            return
        self._thr_checked = now
        try:
            stamp = os.path.getmtime(path)
            if stamp == self._thr_stamp:
                return
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        merged = dict(self.base_thresholds)
        merged.update(data)
        self.thresholds = merged
        self._thr_stamp = stamp

    def _set_status(self, msg):
        with self.lock:
            self.status = msg
            self.last = None
            self.prev = None

    def update_from_gsi(self, data, now=None):
        now = time.time() if now is None else now
        player = data.get("player") or {}
        map_ = data.get("map") or {}
        cd = data.get("phase_countdowns") or {}

        sid = str(player.get("steamid", ""))
        name = st.ascii_safe(player.get("name", "?"))
        if not sid:
            return self._set_status("No player is being spectated")

        phase = cd.get("phase")
        try:
            ends_in = float(cd.get("phase_ends_in"))
        except (TypeError, ValueError):
            ends_in = None
        gsi_round = map_.get("round")
        if gsi_round is None or phase is None or ends_in is None:
            return self._set_status("Waiting for round information ...")

        # While a round is "over", CS2 already counts the next round, so step back one.
        idx = int(gsi_round) + self.round_offset - (1 if phase == "over" else 0)
        if not (0 <= idx < len(self.rounds)):
            return self._set_status(f"Round {idx} is not in the demo data")

        t = st.to_tick(self.rounds[idx], phase, ends_in, self.tickrate,
                       self.round_time, self.bomb_time)
        if t is None:
            return self._set_status(f"Phase '{phase}' is not tracked")

        entry = {"sid": sid, "name": name, "tick": int(round(t)) + self.tick_offset,
                 "wall": now}
        with self.lock:
            self.prev = self.last
            self.last = entry
            self.status = None

    def _history(self, sid, tick):
        """Smoothed speed samples, accurate-speed limits and shots for the graph window."""
        wt = int(self.window_seconds * self.tickrate)
        t0 = tick - wt
        step = max(1, wt // MAX_SAMPLES)  # fixed, so the same samples are picked every frame
        hist = {"t0": t0, "window_ticks": wt, "ticks": np.array([]),
                "speeds": np.array([]), "limits": np.array([]), "gap_ticks": 3 * step,
                "shots": []}

        arr = self.ticks.by_player.get(sid)
        if arr is not None:
            ts, sp, wp = arr
            i0 = int(np.searchsorted(ts, t0, side="left"))
            i1 = int(np.searchsorted(ts, tick, side="right"))
            if i1 > i0:
                idx = np.arange(i0, i1)
                keep = idx[(ts[idx] % step) == 0]  # same absolute ticks every frame
                if len(keep) == 0 or keep[-1] != i1 - 1:
                    keep = np.append(keep, i1 - 1)  # always include "now"
                w_slice = wp[keep]
                limits = np.full(len(keep), np.nan)
                for uw in set(w_slice.tolist()):
                    lim = self.thresholds.get(uw, {}).get("accurate_speed")
                    if lim is not None:
                        limits[w_slice == uw] = lim
                n = int(round(self.smooth_seconds * self.tickrate / step))
                speeds = smooth_segments(ts[keep], sp[keep], hist["gap_ticks"], n)
                hist.update(ticks=ts[keep], speeds=speeds, limits=limits)

        hist["hurts"] = []  # (tick, damage): hits close together are merged into one marker
        hu = (getattr(self, "hurts", None) or {}).get(sid)
        if hu is not None:
            h_ticks, h_dmg = hu
            a = int(np.searchsorted(h_ticks, t0, side="left"))
            b = int(np.searchsorted(h_ticks, tick, side="right"))
            for t, d in zip(h_ticks[a:b].tolist(), h_dmg[a:b]):
                if hist["hurts"] and t - hist["hurts"][-1][0] <= HURT_MERGE_TICKS:
                    hist["hurts"][-1] = (hist["hurts"][-1][0], hist["hurts"][-1][1] + d)
                else:
                    hist["hurts"].append((t, d))

        sh = self.shots.get(sid)
        if sh is not None:
            ticks_sh, _, records = sh
            a = int(np.searchsorted(ticks_sh, t0, side="left"))
            b = int(np.searchsorted(ticks_sh, tick, side="right"))
            for rec in records[a:b]:
                spd = rec.get("speed")
                hist["shots"].append(
                    (rec["tick"], bool(rec["hit"]), 0.0 if spd is None else float(spd)))
        return hist

    def first_shot_timing(self, sid, tick):
        """How the first shot of the player's latest burst lined up with reaching accurate
        speed. Returns None (no shot yet / no speed limit for that weapon) or a dict:
          {"kind": "after",   "ms": n}  fired n ms after the speed got under the limit
          {"kind": "before",  "ms": n}  fired n ms before the speed got under the limit
          {"kind": "still"}             was already standing still (accurate for a long time)
          {"kind": "pending"}           fired while too fast and has not slowed down yet
        A burst starts with a shot that comes over BURST_GAP seconds after the one before."""
        sh = self.shots.get(sid)
        arr = self.ticks.by_player.get(sid)
        if sh is None or arr is None:
            return None
        shot_ticks = sh[0]
        b = int(np.searchsorted(shot_ticks, tick, side="right"))
        if b == 0:
            return None
        gap = BURST_GAP * self.tickrate
        i = b - 1
        while i > 0 and shot_ticks[i] - shot_ticks[i - 1] <= gap:
            i -= 1
        first = int(shot_ticks[i])
        ts, sp, wp = arr
        j = int(np.searchsorted(ts, first, side="right")) - 1  # the tick row at the shot
        if j < 0:
            return None
        limit = self.thresholds.get(wp[j], {}).get("accurate_speed")
        if limit is None:
            return None
        look = int(LOOK_SECONDS * self.tickrate)
        tick_ms = 1000.0 / self.tickrate
        if sp[j] <= limit:  # accurate when firing: since when?
            k = j
            while k > 0 and sp[k - 1] <= limit and ts[j] - ts[k - 1] <= look:
                k -= 1
            if k == 0 or ts[j] - ts[k - 1] > look:
                return {"kind": "still"}
            return {"kind": "after", "ms": int(round((first - ts[k]) * tick_ms))}
        k = j  # too fast when firing: when did the speed get under the limit?
        while k + 1 < len(ts) and sp[k + 1] > limit and ts[k + 1] - first <= look:
            k += 1
        if k + 1 >= len(ts) or ts[k + 1] - first > look or ts[k + 1] > tick:
            # not slowed down (yet): do not reveal what comes later in the demo
            return {"kind": "pending"} if tick - first <= look else None
        return {"kind": "before", "ms": int(round((ts[k + 1] - first) * tick_ms))}

    def snapshot(self, now=None):
        """What the overlay should show right now. Returns {'status': text} or a full dict."""
        now = time.time() if now is None else now
        self.refresh_thresholds(now)
        self._load_hurts(now)
        self._load_keys(now)
        with self.lock:
            last, prev, status = self.last, self.prev, self.status
        if last is None:
            return {"status": status}
        if now - last["wall"] > 20:
            return {"status": "No updates from CS2 (is the demo still open?)"}

        # Between updates (every ~0.3 s) move forward at real time, but only when the
        # demo is playing at normal speed. Paused or fast-forward: stay on the update.
        tick = float(last["tick"])
        if prev is not None:
            dt = last["wall"] - prev["wall"]
            if dt > 0.05:
                rate = (last["tick"] - prev["tick"]) / dt
                if 0.8 * self.tickrate <= rate <= 1.2 * self.tickrate:
                    tick += min(now - last["wall"], 0.6) * self.tickrate
        tick = int(tick)

        if self.only_player and last["sid"] != self.only_player[0]:
            return {"status": f"This demo only has data for {st.ascii_safe(self.only_player[1])} "
                              f"(spectate that player)"}

        found = self.ticks.at(last["sid"], tick)
        if found is None:
            return {"status": f"{last['name']}: no demo data at this moment"}
        speed, weapon = found

        accurate = self.thresholds.get(weapon, {}).get("accurate_speed")

        total = hits = 0
        sh = self.shots.get(last["sid"])
        if sh is not None:
            ticks, cum_hits, _ = sh
            i = int(np.searchsorted(ticks, tick, side="right"))
            total = i
            hits = int(cum_hits[i - 1]) if i > 0 else 0

        return {
            "name": last["name"], "weapon": weapon, "speed": speed, "sid": last["sid"],
            "accurate": accurate, "shots": total, "hits": hits, "tick": tick,
            "tickrate": self.tickrate, "moving_shot": self.moving_shot(last["sid"], tick),
            "first_shot": self.first_shot_timing(last["sid"], tick),
            "keys": self.keys_at(last["sid"], tick),
            "history": self._history(last["sid"], tick),
        }


# ------------------------------------------------------------ graph layout
# the app's dark colours (the overlay always stays dark so it reads well over the game)
BG, FG, DIM = "#151922", "#f1f3f8", "#8a91a3"
PANEL_EDGE, BOX, BOX_EDGE = "#252b39", "#0f1218", "#1e2330"
GREEN, RED, AMBER = "#2fd18a", "#ff5c6c", "#ffb547"
ACCENT, ACCENT_TEXT = "#6c5cff", "#9a8fff"
NOLIMIT = "#8a91a3"
KEY = "#010203"  # painted outside the rounded corners; Windows makes this colour see-through
FONT, FONT_BOLD = "Segoe UI", "Segoe UI Semibold"


def round_points(x1, y1, x2, y2, r):
    return [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
            x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]


def mix(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def build_graph(snap):
    """Turn a snapshot's history into drawing primitives. No GUI code, so it is testable.

    Returns:
      lines   [(color, [x1, y1, x2, y2, ...]), ...]  the speed line in colored pieces
      limits  [(x1, x2, y), ...]                     the dashed accurate-speed limit
      markers [(x, y, hit), ...]                     one per shot in the window, sitting on the line
    """
    h = snap["history"]
    t0, wt = h["t0"], h["window_ticks"]
    gw = GX1 - GX0

    def gx(t):
        return GX0 + (t - t0) / wt * gw

    lines, cur, cur_color, prev_t = [], [], None, None
    for t, v, lim in zip(h["ticks"], h["speeds"], h["limits"]):
        if np.isnan(lim):
            color = NOLIMIT
        else:
            color = GREEN if v < lim else RED
        gap = prev_t is not None and (t - prev_t) > h["gap_ticks"]
        if cur and gap:
            lines.append((cur_color, cur))
            cur = []
        elif cur and color != cur_color:
            lines.append((cur_color, cur))
            cur = cur[-2:]  # share the joint point so the pieces connect
        cur_color = color
        cur += [gx(t), graph_y(float(v))]
        prev_t = t
    if cur:
        lines.append((cur_color, cur))
    lines = [(c, pts) for c, pts in lines if len(pts) >= 4]

    limits, run = [], None
    for t, lim in zip(h["ticks"], h["limits"]):
        x = gx(t)
        if np.isnan(lim):
            run = None
        elif run is not None and lim == run[3]:
            run[1] = x
        else:
            run = [x, x, graph_y(float(lim)), float(lim)]
            limits.append(run)
    limits = [(a, b, y) for a, b, y, _ in limits if b > a]

    markers = []
    ts, sp = h["ticks"], h["speeds"]
    for t, hit, raw in h["shots"]:
        # put the marker on the drawn (smoothed) line, not on the raw speed
        spd = float(np.interp(t, ts, sp)) if len(ts) else raw
        markers.append((gx(t), graph_y(spd), hit))
    taken = []  # the player was hit: (x, y on the line, damage)
    for t, dmg in h.get("hurts", []):
        spd = float(np.interp(t, ts, sp)) if len(ts) else 0.0
        taken.append((gx(t), graph_y(spd), dmg))
    return {"lines": lines, "limits": limits, "markers": markers, "taken": taken}


GOOD_WAIT_MS = 120  # shooting up to this long after stopping counts as a good counter-strafe


def first_shot_text(info):
    """(text, colour) for the first-shot tile. + = fired after reaching accurate speed (good),
    - = fired before it (the first bullet was inaccurate)."""
    if not info:
        return "-", FG
    kind = info["kind"]
    if kind == "still":
        return "standing", DIM
    if kind == "pending":
        return "too fast", RED
    if kind == "before":
        return f"-{info['ms']} ms", RED
    ms = info["ms"]
    return f"+{ms} ms", GREEN if ms <= GOOD_WAIT_MS else AMBER


# ------------------------------------------------------- smooth graph drawing
SS = 3  # draw the graph this many times bigger, then shrink it: smooth (anti-aliased) lines


def hex_rgb(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


_FONT = []


def taken_side(y):
    """1 = draw the hit-taken marker above the line, -1 = below it (when it is near the top)."""
    return 1 if y - 30 >= BOX_Y0 else -1


def _small_font():
    """A small font for the damage numbers: Segoe UI on Windows, else Pillow's own."""
    if not _FONT:
        from PIL import ImageFont
        font = None
        for name in ("seguisb.ttf", "segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"):
            try:
                font = ImageFont.truetype(name, 11)
                break
            except OSError:
                continue
        _FONT.append(font or ImageFont.load_default())
    return _FONT[0]


class SmoothGraph:
    """Draws the graph with Pillow instead of the canvas, because Tk draws lines without
    anti-aliasing (jagged). Covers the area x0..x1, y0..y1 of the overlay; build_graph's
    coordinates are used as they are. Returns None from render() if Pillow is missing."""

    def __init__(self, x0, y0, x1, y1):
        from PIL import Image, ImageDraw
        from cs2overlay.ui.qtk import ImageTk  # noqa: F401  (ImportError without Pillow)
        self.x0, self.y0 = int(x0), int(y0)
        self.w, self.h = int(x1 - x0), int(y1 - y0)
        self.photo = None

    def _p(self, x, y):
        return ((x - self.x0) * SS, (y - self.y0) * SS)

    def render(self, prim, guides=()):
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (self.w * SS, self.h * SS), hex_rgb(BOX))
        d = ImageDraw.Draw(img)
        for y in guides:  # faint guide lines and the baseline
            d.line([self._p(GX0, y), self._p(GX1, y)], fill=hex_rgb("#1b202b"), width=SS)
        for x1, x2, y in prim["limits"]:  # dashed accurate-speed line
            x = x1
            while x < x2:
                d.line([self._p(x, y), self._p(min(x + 4, x2), y)], fill=hex_rgb(ACCENT_TEXT),
                       width=int(1.4 * SS))
                x += 8
        for x, y, hit in prim["markers"]:
            d.line([self._p(x, y), self._p(x, GY1)],
                   fill=hex_rgb(mix(BOX, GREEN if hit else RED, 0.35)), width=SS)
        for width, strength in ((8, 0.18), (2.6, 1.0)):  # soft glow, then the line itself
            for color, pts in prim["lines"]:
                xy = [self._p(pts[i], pts[i + 1]) for i in range(0, len(pts), 2)]
                d.line(xy, fill=hex_rgb(mix(BOX, color, strength)), width=int(width * SS),
                       joint="curve")
                r = width * SS / 2  # round ends
                for px, py in (xy[0], xy[-1]):
                    d.ellipse([px - r, py - r, px + r, py + r],
                              fill=hex_rgb(mix(BOX, color, strength)))
        for x, y, hit in prim["markers"]:
            px, py = self._p(x, y)
            if hit:
                r = 6 * SS
                d.ellipse([px - r, py - r, px + r, py + r], fill=hex_rgb(BOX))
                r = 4.6 * SS
                d.ellipse([px - r, py - r, px + r, py + r], fill=hex_rgb(GREEN))
            else:
                r = 6 * SS
                d.ellipse([px - r, py - r, px + r, py + r], fill=hex_rgb(BOX))
                a = 3.8 * SS
                for sx, sy, ex, ey in ((px - a, py - a, px + a, py + a),
                                       (px - a, py + a, px + a, py - a)):
                    d.line([(sx, sy), (ex, ey)], fill=hex_rgb(RED), width=int(2.2 * SS))
        for x, y, dmg in prim.get("taken", []):  # hit taken: amber triangle pointing at the line
            px, py = self._p(x, y)
            k = SS * taken_side(y)  # above the line, or below it when near the top
            tri = [(px - 6 * SS, py - 15 * k), (px + 6 * SS, py - 15 * k), (px, py - 5 * k)]
            out = [(px - 8.5 * SS, py - 16.5 * k), (px + 8.5 * SS, py - 16.5 * k),
                   (px, py - 2.5 * k)]
            d.polygon(out, fill=hex_rgb(BOX))
            d.polygon(tri, fill=hex_rgb(AMBER))
        img = img.resize((self.w, self.h), Image.LANCZOS)
        if prim.get("taken"):  # damage numbers drawn after shrinking, so the text stays crisp
            from PIL import ImageFont
            font = _small_font()
            d = ImageDraw.Draw(img)
            for x, y, dmg in prim["taken"]:
                if dmg:
                    up = taken_side(y) > 0
                    d.text((x - self.x0, y - self.y0 + (-18 if up else 18)), f"-{dmg}",
                           fill=hex_rgb(AMBER), font=font, anchor="ms" if up else "mt")
        return img

    def show(self, cv, prim, guides=()):
        from cs2overlay.ui.qtk import ImageTk
        img = self.render(prim, guides)
        if self.photo is None:
            self.photo = ImageTk.PhotoImage(img)
            cv.create_image(self.x0, self.y0, image=self.photo, anchor="nw", tags="smooth")
        else:
            self.photo.paste(img)  # reuse the same picture: no flicker
        cv.itemconfigure("smooth", state="normal")


# --------------------------------------------------------------- GSI server
class Handler(BaseHTTPRequestHandler):
    engine = None

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        self.send_response(200)
        self.end_headers()
        try:
            Handler.engine.update_from_gsi(json.loads(body))
        except Exception:
            traceback.print_exc()

    def log_message(self, *args):
        pass


# ---------------------------------------------------------------------- GUI
def make_click_through(root, click_through=True):
    """click_through=True: mouse clicks pass through the overlay to the game (Windows only).
    False: the overlay catches the mouse, so it can be dragged (move mode)."""
    if hasattr(root, "set_click_through"):  # Qt window (cs2overlay/ui/qtk.py)
        try:
            root.set_click_through(click_through)
        except Exception as exc:
            print(f"note: could not change the overlay's click-through ({exc}); it still works.")
        return
    try:
        import ctypes
        root.update_idletasks()
        user32 = ctypes.windll.user32
        hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
        style = user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
        # layered + tool window (no taskbar button), plus transparent-to-clicks when locked
        style |= 0x80000 | 0x80
        style = (style | 0x20) if click_through else (style & ~0x20)
        user32.SetWindowLongW(hwnd, -20, style)
    except Exception as exc:
        print(f"note: could not change the overlay's click-through ({exc}); it still works.")


class OverlayUI:
    def __init__(self, engine, x, y, bottom, alpha, parent=None):
        from cs2overlay.ui import qtk as tk
        self.engine = engine
        self.root = tk.Toplevel(parent) if parent is not None else tk.Tk()
        self.root.title("Postround")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", alpha)
        self.bottom = bottom
        self.editing = False         # move mode: draggable instead of click-through
        self.on_moved = None         # called with (x, y) when the position is locked, (None, None) on reset
        self.edit_hint = "MOVE MODE - drag me where you want me, then lock me again"
        self._drag = None
        if x is None or y is None:
            x, y = self.default_position()
        x, y = self.clamp_position(x, y)
        self.root.geometry(f"{W}x{H}+{x}+{y}")
        self.root.configure(bg=KEY)
        try:  # rounded corners: the key colour outside them is see-through (Windows)
            self.root.attributes("-transparentcolor", KEY)
        except tk.TclError:
            pass
        if parent is None:
            self.root.report_callback_exception = self._on_error

        cv = tk.Canvas(self.root, width=W, height=H, bg=KEY, highlightthickness=0)
        cv.pack()
        self.cv = cv
        tiny = (FONT_BOLD, 7)
        self.fonts = {"pill": (FONT_BOLD, 10), "name": (FONT, 10), "chip": (FONT_BOLD, 8),
                      "value": (FONT_BOLD, 13), "label": tiny, "axis": (FONT, 8),
                      "message": (FONT, 10)}
        self.parts = dict(DEFAULT_PARTS)
        self.flash_enabled = True    # red flash on a shot while moving (app Settings)
        self._flash_seen = None      # (player, tick) of the last moving shot already flashed
        self._flash_until = 0.0
        self._build()
        self.frame = 0
        for seq, fn in (("<ButtonPress-1>", self._drag_start), ("<B1-Motion>", self._drag_move),
                        ("<ButtonRelease-1>", self._drag_end)):
            cv.bind(seq, fn)
        make_click_through(self.root)

    # ---- building the panel from the parts that are on
    def has_parts(self):
        return any(self.parts.values())

    def set_parts(self, parts):
        """Turns parts of the overlay on or off (see PARTS) and rebuilds the panel. The top-left
        corner stays where it is."""
        parts = clean_parts(parts)
        if parts == self.parts:
            return
        self.parts = parts
        editing = self.editing
        if editing:
            self.cv.delete("edit")
        x, y = self.root.winfo_x(), self.root.winfo_y()
        self._build()
        self.root.geometry(f"{W}x{H}+{x}+{y}")
        if editing:
            self.editing = False
            self.set_edit(True)

    def _build(self):
        layout(self.parts)
        cv, p = self.cv, self.parts
        cv.delete("all")
        cv.configure(width=W, height=H)
        self.data_items = []  # hidden while there is only a message to show
        self.weapon = self.weapon_bg = self.name = self.chip = self.chip_bg = None
        self.limit_text, self.smooth, self.tiles = None, None, {}

        self.border = cv.create_polygon(round_points(1, 1, W - 2, H - 2, RADIUS), smooth=True,
                                        fill=BG, outline=PANEL_EDGE)
        if p["graph"]:
            cv.create_polygon(round_points(INSET, BOX_Y0, W - INSET, BOX_Y1, 10), smooth=True,
                              fill=BOX, outline=BOX_EDGE, tags="gstatic")
            mid = GY1 - 0.5 * (GY1 - GY0)  # one faint guide line half way up
            cv.create_line(GX0, mid, GX1, mid, fill="#191d27", tags="gstatic")
            cv.create_line(GX0, GY1, GX1, GY1, fill="#232937", tags="gstatic")
            self.guides = (mid, GY1)
            try:  # smooth lines need Pillow; without it the canvas draws them (a bit jagged)
                self.smooth = SmoothGraph(GX0 - 8, BOX_Y0 + 3, GX1 + 8, GY1 + 1)
            except ImportError:
                self.smooth = None
            secs = self.engine.window_seconds
            cv.create_text(GX0, AXIS_Y, text=f"-{secs:g}s", anchor="w", fill=DIM,
                           font=self.fonts["axis"], tags="gstatic")
            cv.create_text(GX1, AXIS_Y, text="now", anchor="e", fill=DIM,
                           font=self.fonts["axis"], tags="gstatic")
            self.limit_text = cv.create_text(W / 2, AXIS_Y, anchor="center", fill=DIM,
                                             font=self.fonts["axis"])
            self.data_items.append(self.limit_text)

        if p["header"]:  # weapon pill, player name, accuracy chip on the right
            self.weapon_bg = cv.create_polygon(0, 0, 0, 0, smooth=True,
                                               fill=mix(BG, ACCENT, 0.22), outline="")
            self.weapon = cv.create_text(INSET + 12, HEAD_Y, anchor="w", fill=FG,
                                         font=self.fonts["pill"])
            self.name = cv.create_text(INSET, HEAD_Y, anchor="w", fill=DIM,
                                       font=self.fonts["name"])
            self.chip_bg = cv.create_polygon(0, 0, 0, 0, smooth=True, fill=BG, outline="")
            self.chip = cv.create_text(W - INSET - 10, HEAD_Y, anchor="e", fill=FG,
                                       font=self.fonts["chip"])
            self.data_items += [self.weapon_bg, self.weapon, self.name, self.chip_bg,
                                self.chip]

        labels = [(k, l) for k, l in (("speed", "SPEED"), ("limit", "ACCURATE BELOW"),
                                      ("first", "FIRST SHOT VS STOP"), ("rate", "HIT RATE"))
                  if p[k]]
        if labels:  # stat tiles under the graph, as wide as the room allows
            gap = 8
            tw = (W - 2 * INSET - gap * (len(labels) - 1)) / len(labels)
            for i, (key, label) in enumerate(labels):
                x0 = INSET + i * (tw + gap)
                cv.create_polygon(round_points(x0, TILE_Y0, x0 + tw, TILE_Y1, 9), smooth=True,
                                  fill=BOX, outline=BOX_EDGE, tags="tiles")
                cv.create_text(x0 + 11, TILE_Y0 + 12, text=label, anchor="w", fill=DIM,
                               font=self.fonts["label"], tags="tiles")
                self.tiles[key] = cv.create_text(x0 + 11, TILE_Y0 + 31, text="-", anchor="w",
                                                 fill=FG, font=self.fonts["value"])
                if key == "rate":  # hits / shots, small, on the right of the hit rate
                    self.tiles["hits"] = cv.create_text(x0 + tw - 11, TILE_Y0 + 32, text="",
                                                        anchor="e", fill=DIM,
                                                        font=self.fonts["axis"])
            self.data_items += list(self.tiles.values())

        # shown instead of the data while there is nothing to show
        before = set(cv.find_all())
        if H >= 140:
            from cs2overlay.ui import widgets as ui
            ui.draw_icon(cv, "logo", W / 2, H / 2 - 26, ACCENT, size=30)
        self.message_icon = "msgicon"
        for item in set(cv.find_all()) - before:
            cv.addtag_withtag("msgicon", item)
        self.message = cv.create_text(W / 2, H / 2 + (2 if H >= 140 else 0), fill=DIM,
                                      font=self.fonts["message"], width=W - 60,
                                      justify="center")

    # ---- position / move mode
    def default_position(self):
        return ((self.root.winfo_screenwidth() - W) // 2,           # bottom center
                self.root.winfo_screenheight() - H - self.bottom)

    def clamp_position(self, x, y):
        """Keeps at least a strip of the panel on screen so it can never get lost."""
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        return (int(min(max(x, 80 - W), sw - 80)), int(min(max(y, 0), sh - 40)))

    def set_edit(self, on):
        """Move mode on: the overlay stops being click-through and can be dragged.
        Off: it is click-through again and the position is reported through on_moved."""
        on = bool(on)
        if on == self.editing:
            return
        self.editing = on
        make_click_through(self.root, click_through=not on)
        cv = self.cv
        if on:
            cv.configure(cursor="fleur")
            cv.create_polygon(round_points(2, 2, W - 3, H - 3, RADIUS), smooth=True, fill="",
                              outline=AMBER, width=3, tags="edit")
            font = (FONT_BOLD, 9)
            tw = cv.create_text(W / 2, 14, text=self.edit_hint, fill="#11161b", font=font,
                                tags="edit")
            x0, y0, x1, y1 = cv.bbox(tw)
            cv.create_polygon(round_points(x0 - 12, 4, x1 + 12, 24, 10), smooth=True,
                              fill=AMBER, outline="", tags=("edit", "editpill"))
            cv.tag_raise(tw)
            cv.tag_raise("edit")
            self.root.attributes("-topmost", True)
            self.root.lift()
        else:
            cv.configure(cursor="")
            cv.delete("edit")
            self._drag = None
            if self.on_moved:
                self.on_moved(self.root.winfo_x(), self.root.winfo_y())

    def toggle_edit(self):
        self.set_edit(not self.editing)

    def reset_position(self):
        x, y = self.clamp_position(*self.default_position())
        self.root.geometry(f"+{x}+{y}")
        if self.on_moved:
            self.on_moved(None, None)

    def _drag_start(self, event):
        if self.editing:
            self._drag = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _drag_move(self, event):
        if self.editing and self._drag:
            x, y = self.clamp_position(event.x_root - self._drag[0], event.y_root - self._drag[1])
            self.root.geometry(f"+{x}+{y}")

    def _drag_end(self, event):
        self._drag = None

    def _raise_edit(self):
        if self.editing:
            self.cv.tag_raise("edit")

    def _on_error(self, exc, val, tb):
        if exc is KeyboardInterrupt:
            self.root.destroy()
        else:
            traceback.print_exception(exc, val, tb)

    def _show_data(self, visible):
        state = "normal" if visible else "hidden"
        for it in self.data_items:
            self.cv.itemconfigure(it, state=state)
        self.cv.itemconfigure("gstatic", state=state)
        self.cv.itemconfigure("tiles", state=state)
        for it in (self.message, self.message_icon):
            self.cv.itemconfigure(it, state="hidden" if visible else "normal")
        if not visible:
            self.cv.delete("dyn")
            self.cv.itemconfigure("smooth", state="hidden")

    def _draw_graph(self, snap):
        cv = self.cv
        cv.delete("dyn")
        prim = build_graph(snap)
        if self.smooth is not None:
            try:
                self.smooth.show(cv, prim, self.guides)
                return
            except Exception:
                traceback.print_exc()
                self.smooth = None  # fall back to the canvas from now on
                cv.delete("smooth")
        for x1, x2, y in prim["limits"]:
            cv.create_line(x1, y, x2, y, fill=ACCENT_TEXT, dash=(4, 4), tags="dyn")
        for color, pts in prim["lines"]:  # a soft wide stroke under the line, then the line
            cv.create_line(*pts, fill=mix(BOX, color, 0.25), width=7, joinstyle="round",
                           capstyle="round", tags="dyn")
        for color, pts in prim["lines"]:
            cv.create_line(*pts, fill=color, width=2.5, joinstyle="round",
                           capstyle="round", tags="dyn")
        for x, y, hit in prim["markers"]:
            cv.create_line(x, y, x, GY1, fill=mix(BOX, GREEN if hit else RED, 0.35),
                           tags="dyn")
        for x, y, hit in prim["markers"]:
            if hit:
                cv.create_oval(x - 5, y - 5, x + 5, y + 5, fill=GREEN, outline=BOX, width=2,
                               tags="dyn")
            else:
                cv.create_oval(x - 6, y - 6, x + 6, y + 6, fill=BOX, outline="", tags="dyn")
                cv.create_line(x - 4, y - 4, x + 4, y + 4, fill=RED, width=2.2,
                               capstyle="round", tags="dyn")
                cv.create_line(x - 4, y + 4, x + 4, y - 4, fill=RED, width=2.2,
                               capstyle="round", tags="dyn")
        self._draw_taken(prim)

    def _draw_taken(self, prim):
        for x, y, dmg in prim.get("taken", []):
            k = taken_side(y)
            self.cv.create_polygon(x - 6, y - 15 * k, x + 6, y - 15 * k, x, y - 5 * k,
                                   fill=AMBER, outline=BOX, tags="dyn")
            if dmg:
                self.cv.create_text(x, y - 18 * k, text=f"-{dmg}", fill=AMBER,
                                    anchor="s" if k > 0 else "n", font=self.fonts["axis"],
                                    tags="dyn")

    def _render_flash(self, snap, now=None):
        """Red edge that fades out after a bullet fired while moving too fast."""
        now = time.time() if now is None else now
        shot = snap.get("moving_shot")
        if shot is not None:
            key = (snap.get("sid"), shot)
            if key != self._flash_seen:
                self._flash_seen = key
                rate = snap.get("tickrate") or 64.0
                if self.flash_enabled and 0 <= snap["tick"] - shot <= FLASH_NEW * rate:
                    self._flash_until = now + FLASH_SECONDS
        left = self._flash_until - now if self.flash_enabled else 0
        if left > 0:
            k = left / FLASH_SECONDS
            self.cv.itemconfigure(self.border, outline=mix(PANEL_EDGE, RED, k),
                                  width=1 + 3 * k)
            self._flashing = True
        elif getattr(self, "_flashing", False):
            self.cv.itemconfigure(self.border, outline=PANEL_EDGE, width=1)
            self._flashing = False

    def render(self, snap):
        cv = self.cv
        if "status" not in snap:
            try:
                self._render_flash(snap)
            except Exception:
                traceback.print_exc()
        elif getattr(self, "_flashing", False):
            self._flash_until = 0.0
            self.cv.itemconfigure(self.border, outline=PANEL_EDGE, width=1)
            self._flashing = False
        if "status" in snap:
            self._show_data(False)
            cv.itemconfigure(self.message, text=snap["status"])
            self._raise_edit()
            return
        self._show_data(True)

        limit = snap["accurate"]
        accurate = limit is not None and snap["speed"] < limit
        tone = GREEN if accurate else (RED if limit is not None else DIM)

        if self.weapon is not None:
            self._render_header(snap, limit, accurate, tone)
        self._render_tiles(snap, limit, tone)
        if self.parts["graph"]:
            cv.itemconfigure(self.limit_text, text="dashed line = accurate speed"
                             if limit is not None else "")
            self._draw_graph(snap)
        self._raise_edit()

    def _render_header(self, snap, limit, accurate, tone):
        cv = self.cv
        # header: weapon pill, then the player's name, and the accuracy chip on the right
        cv.itemconfigure(self.weapon, text=pretty(snap["weapon"]))
        x0, y0, x1, y1 = cv.bbox(self.weapon)
        cv.coords(self.weapon_bg, *round_points(INSET, HEAD_Y - 13, x1 + 12, HEAD_Y + 13, 12))
        cv.coords(self.name, x1 + 24, HEAD_Y)
        cv.itemconfigure(self.name, text=snap["name"])
        chip = snap.get("toast") or ("ACCURATE" if accurate else
                                     "TOO FAST" if limit is not None else "NO SPEED LIMIT")
        chip_tone = ACCENT_TEXT if snap.get("toast") else tone
        cv.itemconfigure(self.chip, text=chip.upper() if not snap.get("toast") else chip,
                         fill=chip_tone)
        x0, y0, x1, y1 = cv.bbox(self.chip)
        cv.coords(self.chip_bg, *round_points(x0 - 11, HEAD_Y - 12, W - INSET, HEAD_Y + 12, 12))
        cv.itemconfigure(self.chip_bg, fill=mix(BG, chip_tone, 0.18))

    def _render_tiles(self, snap, limit, tone):
        cv, t = self.cv, self.tiles
        if "speed" in t:
            cv.itemconfigure(t["speed"], text=f"{snap['speed']:.0f} u/s",
                             fill=tone if limit is not None else FG)
        if "limit" in t:
            cv.itemconfigure(t["limit"], text=f"{limit:.0f} u/s" if limit is not None else "-")
        if "rate" in t:
            if snap["shots"]:
                pct = 100 * snap["hits"] / snap["shots"]
                cv.itemconfigure(t["hits"], text=f"{snap['hits']} / {snap['shots']} hit")
                cv.itemconfigure(t["rate"], text=f"{pct:.0f}%")
            else:
                cv.itemconfigure(t["hits"], text="")
                cv.itemconfigure(t["rate"], text="-")
        if "first" in t:
            text, color = first_shot_text(snap.get("first_shot"))
            cv.itemconfigure(t["first"], text=text, fill=color)

    def _loop(self):
        try:
            self.render(self.engine.snapshot())
        except Exception:
            traceback.print_exc()
        self.frame += 1
        if self.frame % 60 == 0:  # keep the overlay above the game window
            self.root.attributes("-topmost", True)
            self.root.lift()
        self.root.after(33, self._loop)

    def run(self):
        self.root.after(33, self._loop)
        self.root.mainloop()


# ------------------------------------------------------------- key overlay
KEY_BITS = {"W": 1, "A": 2, "S": 4, "D": 8, "SHIFT": 16, "CTRL": 32, "SPACE": 64}
KEY_SIZE, KEY_GAP, KEY_PAD = 38, 6, 10
# (key, column, row, width in keys): W on top, A S D under it, Shift Ctrl Space at the bottom
KEY_LAYOUT = (("W", 1, 0, 1), ("A", 0, 1, 1), ("S", 1, 1, 1), ("D", 2, 1, 1),
              ("SHIFT", 0, 2, 1), ("CTRL", 1, 2, 1), ("SPACE", 2, 2, 1))
KEY_LABELS = {"SHIFT": "Shift", "CTRL": "Ctrl", "SPACE": "Space"}
KEYS_W = KEY_PAD * 2 + 3 * KEY_SIZE + 2 * KEY_GAP
KEYS_H = KEY_PAD * 2 + 3 * KEY_SIZE + 2 * KEY_GAP


class KeysUI:
    """A small window of its own that shows the keys the watched player is holding. It is
    click-through like the overlay, has its own move mode and remembers its own position."""

    def __init__(self, parent, x=None, y=None, alpha=0.9):
        from cs2overlay.ui import qtk as tk
        self.root = tk.Toplevel(parent)
        self.root.title("Postround keys")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", alpha)
        self.root.configure(bg=KEY)
        try:
            self.root.attributes("-transparentcolor", KEY)
        except tk.TclError:
            pass
        self.editing, self.on_moved, self._drag, self.mask = False, None, None, -1
        if x is None or y is None:
            x, y = self.default_position()
        x, y = self.clamp_position(x, y)
        self.root.geometry(f"{KEYS_W}x{KEYS_H}+{x}+{y}")
        cv = self.cv = tk.Canvas(self.root, width=KEYS_W, height=KEYS_H, bg=KEY,
                                 highlightthickness=0)
        cv.pack()
        cv.create_polygon(round_points(1, 1, KEYS_W - 2, KEYS_H - 2, 14), smooth=True, fill=BG,
                          outline=PANEL_EDGE)
        self.items = {}
        for key, col, row, span in KEY_LAYOUT:
            x0 = KEY_PAD + col * (KEY_SIZE + KEY_GAP)
            y0 = KEY_PAD + row * (KEY_SIZE + KEY_GAP)
            x1 = x0 + span * KEY_SIZE + (span - 1) * KEY_GAP
            box = cv.create_polygon(round_points(x0, y0, x1, y0 + KEY_SIZE, 8), smooth=True,
                                    fill=BOX, outline=BOX_EDGE)
            label = cv.create_text((x0 + x1) / 2, y0 + KEY_SIZE / 2,
                                   text=KEY_LABELS.get(key, key), fill=DIM,
                                   font=(FONT_BOLD, 11 if len(key) == 1 else 8))
            self.items[key] = (box, label)
        for seq, fn in (("<ButtonPress-1>", self._drag_start), ("<B1-Motion>", self._drag_move),
                        ("<ButtonRelease-1>", self._drag_end)):
            cv.bind(seq, fn)
        make_click_through(self.root)
        self.root.withdraw()
        self.visible = False

    def default_position(self):  # bottom left, above where CS2 shows the radar's lower edge
        return 40, self.root.winfo_screenheight() - KEYS_H - 160

    def clamp_position(self, x, y):
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        return (int(min(max(x, 40 - KEYS_W), sw - 40)), int(min(max(y, 0), sh - 40)))

    def set_visible(self, show):
        if show and not self.visible:
            self.root.deiconify()
            make_click_through(self.root, click_through=not self.editing)
            self.root.attributes("-topmost", True)
        elif not show and self.visible:
            self.root.withdraw()
        self.visible = show

    def render(self, mask):
        """mask: the held keys (KEY_BITS), or None when unknown (all keys dim)."""
        if mask == self.mask:
            return
        self.mask = mask
        for key, (box, label) in self.items.items():
            on = mask is not None and bool(mask & KEY_BITS[key])
            self.cv.itemconfigure(box, fill=ACCENT if on else BOX,
                                  outline=ACCENT if on else BOX_EDGE)
            self.cv.itemconfigure(label, fill="#ffffff" if on else DIM)

    def set_edit(self, on):
        on = bool(on)
        if on == self.editing:
            return
        self.editing = on
        make_click_through(self.root, click_through=not on)
        if on:
            self.cv.configure(cursor="fleur")
            self.cv.create_polygon(round_points(2, 2, KEYS_W - 3, KEYS_H - 3, 14), smooth=True,
                                   fill="", outline=AMBER, width=3, tags="edit")
            self.root.attributes("-topmost", True)
            self.root.lift()
        else:
            self.cv.configure(cursor="")
            self.cv.delete("edit")
            self._drag = None
            if self.on_moved:
                self.on_moved(self.root.winfo_x(), self.root.winfo_y())

    def reset_position(self):
        x, y = self.clamp_position(*self.default_position())
        self.root.geometry(f"+{x}+{y}")
        if self.on_moved:
            self.on_moved(None, None)

    def _drag_start(self, event):
        if self.editing:
            self._drag = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _drag_move(self, event):
        if self.editing and self._drag:
            x, y = self.clamp_position(event.x_root - self._drag[0], event.y_root - self._drag[1])
            self.root.geometry(f"+{x}+{y}")

    def _drag_end(self, event):
        self._drag = None

    def keep_on_top(self):
        if self.visible:
            self.root.attributes("-topmost", True)
            self.root.lift()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="out")
    ap.add_argument("--x", type=int, default=None)
    ap.add_argument("--y", type=int, default=None)
    ap.add_argument("--bottom", type=int, default=130)
    ap.add_argument("--alpha", type=float, default=0.9)
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--window", type=float, default=5.0)
    ap.add_argument("--smooth", type=float, default=0.2)
    ap.add_argument("--tick-offset", type=int, default=4)
    ap.add_argument("--round-offset", type=int, default=0)
    ap.add_argument("--round-time", type=float, default=115.0)
    ap.add_argument("--bomb-time", type=float, default=40.0)
    args = ap.parse_args()

    set_width(max(300, args.width))
    engine = Engine(args.out, args.tick_offset, args.round_offset, args.round_time,
                    args.bomb_time, args.window, args.smooth)
    Handler.engine = engine
    server = HTTPServer((HOST, PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Listening for CS2 on http://{HOST}:{PORT}. Overlay at the bottom center of the "
          f"screen (--bottom {args.bottom}). Ctrl+C or close this window to stop.")

    try:
        OverlayUI(engine, args.x, args.y, args.bottom, args.alpha).run()
    except KeyboardInterrupt:
        pass
    print("Stopped.")


if __name__ == "__main__":
    main()
