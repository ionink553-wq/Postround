"""
speeddata.py - measures each weapon's running speed from your demos.

parse_demo.py stores, for every demo, how many ticks players spent at each ground speed while
holding each weapon (speed_hist.json). This module adds those histograms together over all
demos and finds the weapon's top running speed from them:

  A player running flat out in a straight line sits at exactly the weapon's speed cap for
  many ticks in a row, so the histogram has a sharp peak there. The measured speed is the top
  of that peak. Only players who are alive and on the ground are counted, so jumping and air
  strafing (which can go faster than the cap) do not inflate it.

The result is written to <cache>/weapon_speeds.json, which the overlay reads:
    {weapon: {"max_speed", "accurate_speed", "source", "samples", ...}}

accurate_speed = max_speed * accurate_fraction. The fraction (default 0.34, the long-standing
rule that a weapon is at full accuracy up to about a third of its max speed) is a game rule,
not something a demo can measure, so it is a setting. Individual weapons can be forced by
editing <cache>/speed_overrides.json, e.g. {"ak47": {"accurate_speed": 77}}.
No GUI code here.
"""

import json
import os

import numpy as np

from cs2overlay import paths
try:
    from build_thresholds import MAX_SPEED as TABLE
except Exception:  # pragma: no cover - build_thresholds needs pandas
    TABLE = {}

DEFAULT_FRACTION = 0.34
MIN_SAMPLES = 300        # running ticks needed before a measurement is trusted (about 5 s)
GOOD_SAMPLES = 3000      # from here on it is solid
REGION_START = 0.6       # only look at speeds above this share of the expected top speed
PEAK_SHARE = 0.5         # the top speed is the highest bin with at least this much of the peak
BIG_DIFFERENCE = 0.10    # flag a measurement that differs from the table by more than 10 %
SPEEDS_FILE = "weapon_speeds.json"
OVERRIDES_FILE = "speed_overrides.json"


_HISTS = {}  # speed_hist.json path -> (file time, data): each file is read from disk once


def load_hist(out_dir):
    path = os.path.join(out_dir, "speed_hist.json")
    try:
        stamp = os.path.getmtime(path)
        mem = _HISTS.get(path)
        if mem is not None and mem[0] == stamp:
            return mem[1]
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        _HISTS[path] = (stamp, data)
        return data
    except (OSError, ValueError):
        return None


def pool(demo_dirs):
    """Adds the histograms of all demos. Returns (weapons, meta).
    weapons: {weapon: np.array of counts}; meta: demos used, demos missing speed data, ground flag."""
    weapons = {}
    used = missing = 0
    ground_all = True
    for d in demo_dirs:
        h = load_hist(d)
        if not h:
            missing += 1
            continue
        used += 1
        ground_all = ground_all and bool(h.get("ground_filter"))
        for w, rec in h.get("weapons", {}).items():
            counts = np.asarray(rec["counts"], dtype=np.int64)
            if w in weapons:
                n = max(len(weapons[w]), len(counts))
                acc = np.zeros(n, dtype=np.int64)
                acc[:len(weapons[w])] += weapons[w]
                acc[:len(counts)] += counts
                weapons[w] = acc
            else:
                weapons[w] = counts
    return weapons, {"demos": used, "demos_without_data": missing,
                     "ground_filter": ground_all if used else False}


def estimate_top_speed(counts, expected=None):
    """Top running speed from a pooled histogram, or (None, samples) if there is too little data.

    Returns (speed, samples) where samples is the number of ticks spent running in the region
    that was examined."""
    counts = np.asarray(counts)
    start = int(REGION_START * (expected if expected else 230))
    region = counts[start:]
    samples = int(region.sum())
    if samples < MIN_SAMPLES:
        return None, samples
    peak = int(region.max())
    top = int(np.flatnonzero(region >= PEAK_SHARE * peak)[-1])
    return float(start + top), samples


def build_speeds(weapons, fraction=DEFAULT_FRACTION, overrides=None, ground_filter=True):
    """The table the overlay uses. Weapons without enough data fall back to the built-in table."""
    overrides = overrides or {}
    out = {}
    for w in sorted(set(TABLE) | set(weapons)):
        table = TABLE.get(w)
        measured, samples = (estimate_top_speed(weapons[w], table) if w in weapons
                             else (None, 0))
        if measured is not None:
            max_speed, source = measured, "measured"
        elif table is not None:
            max_speed, source = float(table), "table"
        else:
            continue  # unknown weapon with no usable data (grenades, c4 ...)
        rec = {
            "max_speed": max_speed,
            "accurate_speed": round(max_speed * fraction, 1),
            "source": source, "samples": samples, "table_max": table,
            "measured": measured, "ground_filter": ground_filter,
            "differs": bool(measured is not None and table
                            and abs(measured - table) / table > BIG_DIFFERENCE),
            "confidence": ("none" if measured is None
                           else "good" if samples >= GOOD_SAMPLES else "some"),
        }
        ov = overrides.get(w) or {}
        if "max_speed" in ov:
            rec["max_speed"], rec["source"] = float(ov["max_speed"]), "override"
            rec["accurate_speed"] = round(rec["max_speed"] * fraction, 1)
        if "accurate_speed" in ov:
            rec["accurate_speed"], rec["source"] = float(ov["accurate_speed"]), "override"
        out[w] = rec
    return out


def read_overrides(cache_root):
    try:
        with open(os.path.join(cache_root, OVERRIDES_FILE), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def processed_dirs(cache_root):
    try:
        names = sorted(os.listdir(cache_root))
    except OSError:
        return []
    return [os.path.join(cache_root, n) for n in names
            if os.path.exists(os.path.join(cache_root, n, "done.json"))]


def _merge(a, b):
    out = dict(a)
    for w, counts in b.items():
        if w in out:
            n = max(len(out[w]), len(counts))
            acc = np.zeros(n, dtype=np.int64)
            acc[:len(out[w])] += out[w]
            acc[:len(counts)] += counts
            out[w] = acc
        else:
            out[w] = counts
    return out


def compute(cache_root, fraction=DEFAULT_FRACTION, shipped=True):
    """Pools every processed demo (plus the data shipped with the app) and returns
    (speeds, meta). Does not write anything."""
    weapons, meta = pool(processed_dirs(cache_root))
    meta["shipped"] = False
    folder = paths.shipped_dir() if shipped else None
    if folder and os.path.exists(os.path.join(folder, "speed_hist.json")):
        extra, extra_meta = pool([folder])
        weapons = _merge(weapons, extra)
        meta["shipped"] = True
        meta["ground_filter"] = (meta["ground_filter"] or not meta["demos"]) and \
            extra_meta["ground_filter"]
    speeds = build_speeds(weapons, fraction, read_overrides(cache_root), meta["ground_filter"])
    meta["fraction"] = fraction
    return speeds, meta


def write_speeds(cache_root, fraction=DEFAULT_FRACTION):
    """Recomputes <cache>/weapon_speeds.json. The file is only replaced when its content
    changes, so the overlay does not reload it for nothing. Returns (speeds, meta)."""
    speeds, meta = compute(cache_root, fraction)
    path = os.path.join(cache_root, SPEEDS_FILE)
    new_text = json.dumps(speeds, sort_keys=True)
    try:
        with open(path, encoding="utf-8") as f:
            same = json.dumps(json.load(f), sort_keys=True) == new_text
    except (OSError, ValueError):
        same = False
    if not same:
        os.makedirs(cache_root, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(speeds, f, indent=1)
        os.replace(tmp, path)  # the overlay never sees a half-written file
    return speeds, meta


# ---- the accurate-speed percentage lives in settings.json next to the other app settings
def read_fraction(cache_root):
    try:
        with open(os.path.join(cache_root, "settings.json"), encoding="utf-8") as f:
            value = float(json.load(f).get("accurate_fraction", DEFAULT_FRACTION))
        return value if 0.05 <= value <= 1.0 else DEFAULT_FRACTION
    except (OSError, ValueError, TypeError, AttributeError):
        return DEFAULT_FRACTION


def save_fraction(cache_root, fraction):
    """Stores the fraction without touching the other settings."""
    path = os.path.join(cache_root, "settings.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data["accurate_fraction"] = float(fraction)
    os.makedirs(cache_root, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
