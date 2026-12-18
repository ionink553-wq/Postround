"""
gundata.py - combines the shot data of many demos into one table per weapon.

For every demo the app has read, the shots (with the shooter's speed at the moment of the
shot and whether it hit) are already in <cache>/<demo>/shots.json. This module adds them up:

    per weapon:  shots, hits, hit %, hit % while standing / counter-strafed ("still": under the
                 weapon's accurate-speed limit), hit % while moving, how many demos it appears in,
                 and how much data there is (so you can see which weapons are still incomplete).

A "hit" is any bullet that damaged an enemy (wallbangs included), as everywhere else in the app.
Each demo's totals are cached in gun_summary.json inside its folder, so adding up many demos
is fast. No GUI code here.
"""

import csv
import json
import math
import os

from cs2overlay.overlay import overlay
try:  # the full list of guns, so guns with no data yet can be listed as missing
    from build_thresholds import MAX_SPEED as ALL_GUNS
except Exception:  # pragma: no cover - build_thresholds needs pandas
    ALL_GUNS = {}

SUMMARY_VERSION = 1
MIN_SOME = 30    # below this, a hit rate says very little
MIN_GOOD = 100   # from here on it is reasonably steady

from cs2overlay import paths
COUNTERS = ("shots", "hits", "still_shots", "still_hits", "moving_shots", "moving_hits")


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _mtime(path):
    return os.path.getmtime(path) if path and os.path.exists(path) else 0


_SUMMARIES = {}  # gun_summary.json path -> (stamp, weapons)


def summarize_demo(out_dir, thresholds_path=None):
    """{weapon: {steamid: counters}} for one processed demo, or None if it has no shot data.
    thresholds_path: the measured speeds file; its limits replace the demo's own where present.
    The result is cached in gun_summary.json and redone only if an input changes."""
    shots_path = os.path.join(out_dir, "shots.json")
    if not os.path.exists(shots_path):
        return None
    thr_path = os.path.join(out_dir, "weapon_thresholds.json")
    stamp = [os.path.getmtime(shots_path), _mtime(thr_path), _mtime(thresholds_path)]
    cache_path = os.path.join(out_dir, "gun_summary.json")
    mem = _SUMMARIES.get(cache_path)  # read before: no need to load the file again
    if mem is not None and mem[0] == stamp:
        return mem[1]
    try:
        cached = _read_json(cache_path)
        if cached.get("version") == SUMMARY_VERSION and cached.get("stamp") == stamp:
            _SUMMARIES[cache_path] = (stamp, cached["weapons"])
            return cached["weapons"]
    except Exception:
        pass

    shots = _read_json(shots_path)
    thresholds = _read_json(thr_path) if os.path.exists(thr_path) else {}
    if thresholds_path and os.path.exists(thresholds_path):
        try:
            thresholds = {**thresholds, **_read_json(thresholds_path)}
        except ValueError:
            pass
    weapons = {}
    for s in shots:
        weapon = s["weapon"]
        sid = str(s["steamid"])
        c = weapons.setdefault(weapon, {}).setdefault(
            sid, {"name": s.get("name") or sid, **{k: 0 for k in COUNTERS}})
        hit = 1 if s["hit"] else 0
        c["shots"] += 1
        c["hits"] += hit
        speed = s.get("speed")
        limit = thresholds.get(weapon, {}).get("accurate_speed")
        if speed is not None and limit is not None:
            kind = "still" if speed < limit else "moving"
            c[kind + "_shots"] += 1
            c[kind + "_hits"] += hit
    try:
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump({"version": SUMMARY_VERSION, "stamp": stamp, "weapons": weapons}, f)
    except OSError:
        pass
    _SUMMARIES[cache_path] = (stamp, weapons)
    return weapons


MIN_SHOOTER_SHOTS = 5    # a player needs this many shots to count as "has data"
MIN_SHOTS_TO_JUDGE = 20  # fewer shots than this in a demo says nothing


def single_player(rows):
    """(steamid, name) when the shots of a demo come from one player only, else None.
    That is what a player-view demo looks like: the recorder's shots are complete and other
    players' shots are missing. A normal match demo has shots from every player."""
    counts, names = {}, {}
    for s in rows:
        sid = str(s["steamid"])
        counts[sid] = counts.get(sid, 0) + 1
        names.setdefault(sid, s.get("name") or sid)
    if sum(counts.values()) < MIN_SHOTS_TO_JUDGE:
        return None
    shooters = [sid for sid, n in counts.items() if n >= MIN_SHOOTER_SHOTS]
    if len(shooters) != 1:
        return None
    return shooters[0], names[shooters[0]]


_COVERAGE = {}


def demo_single_player(out_dir):
    """single_player() for a processed demo folder, remembered until shots.json changes."""
    path = os.path.join(out_dir, "shots.json")
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return None
    hit = _COVERAGE.get(path)
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        result = single_player(_read_json(path))
    except (OSError, ValueError, KeyError):
        result = None
    _COVERAGE[path] = (stamp, result)
    return result


def processed_demo_dirs(cache_root):
    """Every demo folder in the cache that has been read completely."""
    try:
        names = sorted(os.listdir(cache_root))
    except OSError:
        return []
    return [os.path.join(cache_root, n) for n in names
            if os.path.exists(os.path.join(cache_root, n, "done.json"))
            and os.path.exists(os.path.join(cache_root, n, "shots.json"))]


def quality(shots):
    if shots <= 0:
        return "none"
    if shots < MIN_SOME:
        return "few"
    return "some" if shots < MIN_GOOD else "good"


def margin(hits, shots):
    """95% margin of error of a hit rate, in percentage points. None when there are too few
    shots for it to mean anything."""
    if shots < MIN_SOME:
        return None
    p = hits / shots
    return 1.96 * math.sqrt(p * (1 - p) / shots) * 100


def pct(hits, shots):
    return None if shots <= 0 else 100.0 * hits / shots


SHIPPED_FILE = "gun_stats.json"


def load_shipped():
    """Hit-rate totals shipped with the app: {weapon: counters + demos}, or {}."""
    folder = paths.shipped_dir()
    if not folder:
        return {}
    try:
        data = _read_json(os.path.join(folder, SHIPPED_FILE))
        return data.get("weapons", {}) if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def aggregate(demo_dirs, steamid=None, thresholds_path=None, shipped=True):
    """Adds up the demos. steamid limits it to one player.

    Returns (rows, meta):
      rows  one dict per weapon, most shots first, then the guns that have no data yet
      meta  demos, shots, players [(steamid, name, shots)], missing [gun names with no shots]"""
    total = {}
    players = {}
    demos_used = 0
    for d in demo_dirs:
        summary = summarize_demo(d, thresholds_path)
        if summary is None:
            continue
        demos_used += 1
        only = demo_single_player(d)  # a player-view demo: only the recorder's shots are complete
        for weapon, by_player in summary.items():
            for sid, c in by_player.items():
                if only and sid != only[0]:
                    continue
                p = players.setdefault(sid, {"name": c["name"], "shots": 0})
                p["name"] = c["name"]
                p["shots"] += c["shots"]
                if steamid and sid != steamid:
                    continue
                t = total.setdefault(weapon, {**{k: 0 for k in COUNTERS}, "demos": set()})
                for k in COUNTERS:
                    t[k] += c[k]
                t["demos"].add(d)

    shipped_demos = 0
    if shipped and not steamid:
        for weapon, c in load_shipped().items():
            t = total.setdefault(weapon, {**{k: 0 for k in COUNTERS}, "demos": set()})
            for k in COUNTERS:
                t[k] += int(c.get(k, 0))
            n = int(c.get("demos", 0))
            t["demos"].update(f"shipped-{i}" for i in range(n))
            shipped_demos = max(shipped_demos, n)

    rows = []
    for weapon, t in total.items():
        rows.append({
            "weapon": weapon, "name": overlay.pretty(weapon),
            "shots": t["shots"], "hits": t["hits"], "pct": pct(t["hits"], t["shots"]),
            "margin": margin(t["hits"], t["shots"]),
            "still_shots": t["still_shots"], "still_pct": pct(t["still_hits"], t["still_shots"]),
            "moving_shots": t["moving_shots"],
            "moving_pct": pct(t["moving_hits"], t["moving_shots"]),
            "still_hits": t["still_hits"], "moving_hits": t["moving_hits"],
            "demos": len(t["demos"]), "quality": quality(t["shots"]),
        })
    rows.sort(key=lambda r: -r["shots"])
    missing = sorted(overlay.pretty(g) for g in ALL_GUNS if g not in total)
    for g in sorted(ALL_GUNS, key=overlay.pretty):
        if g not in total:
            rows.append({
                "weapon": g, "name": overlay.pretty(g), "shots": 0, "hits": 0, "pct": None,
                "margin": None, "still_shots": 0, "still_pct": None, "moving_shots": 0,
                "moving_pct": None, "demos": 0, "quality": "none"})
    meta = {
        "demos": demos_used,
        "shipped_demos": shipped_demos,
        "shots": sum(r["shots"] for r in rows),
        "hits": sum(r["hits"] for r in rows),
        "players": sorted(((sid, p["name"], p["shots"]) for sid, p in players.items()),
                          key=lambda x: -x[2]),
        "missing": missing,
        "thin": [r["name"] for r in rows if r["quality"] in ("few", "some")],
    }
    return rows, meta


def to_csv(rows, path):
    cols = (("weapon", "weapon"), ("shots", "shots"), ("hits", "hits"), ("hit_pct", "pct"),
            ("margin_pts", "margin"), ("still_shots", "still_shots"),
            ("still_hit_pct", "still_pct"), ("moving_shots", "moving_shots"),
            ("moving_hit_pct", "moving_pct"), ("demos", "demos"), ("data", "quality"))
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([c[0] for c in cols])
        for r in rows:
            w.writerow(["" if r[k] is None else (f"{r[k]:.1f}" if isinstance(r[k], float) else r[k])
                        for _, k in cols])
