"""
sync_test.py - lines up what CS2 tells us live (Game State Integration) with the demo's ticks.

CS2's GSI does not send the demo tick. It sends the round number, the round phase
("freezetime", "live", "bomb", "defuse", "over") and how many seconds are left in that phase.
The demo reader stored when every round started, when its freeze time ended, when the bomb was
planted and when the round ended (rounds.json), so the current tick can be worked out from those.

Used by overlay.py:
    build_rounds(rounds_json)  -> [Round, ...]  one per round played, warmup left out
    to_tick(round, phase, ends_in, tickrate, round_time, bomb_time) -> tick (float) or None
    TickData(ticks_csv)        -> .by_player {steamid: (ticks, speeds, weapons)} and .at()
    ascii_safe(text)           -> text with only plain ASCII letters
"""

import bisect
from dataclasses import dataclass, field

import numpy as np

# how long the "over" phase lasts when the demo has no next round to measure it from
# (CS2's mp_round_restart_delay)
OVER_SECONDS = 7.0
# TickData.at() gives up when the player's newest row is older than this (dead / not in demo)
MAX_GAP_SECONDS = 1.0


@dataclass
class Round:
    start: int                 # round_start tick
    freeze_end: int            # round_freeze_end tick (the round goes "live" here)
    end: int                   # round_end tick
    next_start: int = None     # the next round's round_start tick, if there is one
    plants: list = field(default_factory=list)   # bomb_planted ticks in this round
    defuses: list = field(default_factory=list)  # bomb_defused ticks in this round


def _ticks(r, name):
    return sorted(int(t) for t in (r.get(name) or []))


def build_rounds(r):
    """Turns rounds.json into one Round per round played, in order. Index 0 is the first round,
    which matches GSI's map.round (the number of rounds already finished)."""
    starts = _ticks(r, "round_start")
    freezes = _ticks(r, "round_freeze_end")
    ends = _ticks(r, "round_end")
    plants = _ticks(r, "bomb_planted")
    defuses = _ticks(r, "bomb_defused")

    rounds, prev = [], -1
    for end in ends:
        fz = [t for t in freezes if prev < t < end]
        if not fz:
            # a round end with no freeze time ending before it: warmup or a restart
            prev = end
            continue
        freeze = fz[-1]
        st = [t for t in starts if prev < t <= freeze]
        start = st[-1] if st else prev + 1
        rounds.append(Round(start=start, freeze_end=freeze, end=end,
                            plants=[t for t in plants if freeze <= t <= end],
                            defuses=[t for t in defuses if freeze <= t <= end]))
        prev = end
    for a, b in zip(rounds, rounds[1:]):
        a.next_start = b.start
    if rounds:
        later = [t for t in starts if t > rounds[-1].end]
        rounds[-1].next_start = later[0] if later else None
    return rounds


def to_tick(rnd, phase, ends_in, tickrate, round_time=115.0, bomb_time=40.0):
    """The demo tick for a GSI moment, or None when the phase is not one we follow.
    ends_in is GSI's phase_countdowns.phase_ends_in (seconds left in this phase)."""
    if rnd is None or ends_in is None:
        return None
    left = float(ends_in) * tickrate
    if phase == "freezetime":
        return rnd.freeze_end - left
    if phase == "live":
        return rnd.freeze_end + round_time * tickrate - left
    if phase == "bomb":
        if not rnd.plants:
            return None
        return rnd.plants[-1] + bomb_time * tickrate - left
    if phase == "defuse":
        # counts down the defuse kit, not the bomb: line it up with the defuse when it worked
        if rnd.defuses:
            return rnd.defuses[-1] - left
        return None
    if phase == "over":
        if rnd.next_start is not None:
            return rnd.next_start - left
        return rnd.end + OVER_SECONDS * tickrate - left
    return None


class TickData:
    """ticks.csv (tick, steamid, name, speed, weapon) split by player for fast lookups."""

    def __init__(self, path, tickrate=64.0):
        import pandas as pd
        df = pd.read_csv(path, usecols=["tick", "steamid", "speed", "weapon"],
                         dtype={"steamid": str, "weapon": str})
        df = df.dropna(subset=["tick", "steamid"])
        df["weapon"] = df["weapon"].fillna("")
        df["speed"] = pd.to_numeric(df["speed"], errors="coerce").fillna(0.0)
        df = df.sort_values(["steamid", "tick"], kind="stable")
        self.max_gap = int(MAX_GAP_SECONDS * tickrate)
        self.by_player = {}
        for sid, g in df.groupby("steamid", sort=False):
            self.by_player[str(sid)] = (g["tick"].to_numpy(dtype=np.int64),
                                        g["speed"].to_numpy(dtype=float),
                                        g["weapon"].to_numpy(dtype=object))

    def at(self, sid, tick):
        """(speed, weapon) of the player at this tick (their newest row at or before it), or
        None when there is no row close enough."""
        arr = self.by_player.get(str(sid))
        if arr is None:
            return None
        ts, sp, wp = arr
        i = int(np.searchsorted(ts, tick, side="right")) - 1
        if i < 0 or tick - ts[i] > self.max_gap:
            return None
        return float(sp[i]), str(wp[i])


def ascii_safe(text):
    """Player names can hold any characters; keep plain ASCII so every font and console copes."""
    if text is None:
        return "?"
    out = str(text).encode("ascii", "replace").decode("ascii").strip()
    return out or "?"
