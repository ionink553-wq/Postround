"""
badmoments.py - finds the "bad moments" in a demo, so you can jump straight to them.

A bad moment is one burst of shooting (shots less than BURST_GAP seconds apart, same gun):

  moving       at least one bullet was fired while the shooter was clearly faster than the
               gun's accurate-speed limit (running, walking too fast, jumping): over GRACE
               times the same limit the overlay uses.
  missed_spray a long spray (SPRAY_MIN bullets or more) where not one bullet hit an enemy.

It works from files the demo reader already made (shots.json, rounds.json and the speed
limits), so demos read before this existed get bad moments too, without reading them again.
The result is saved as bad_moments.json in the demo's folder and redone only when one of
those files changes (for example when the measured speeds are updated).

  build(out_dir, speeds_path=None)   {"version", "tickrate", "players": {steamid: [moment]}}
  read(out_dir, speeds_path=None)    the same, from the saved file when it is up to date
  counts(data)                       {steamid: number of moments}
  goto_command(moment)               "demo_gototick 12345" (a little before the shot)

Each moment: kind, round (1 = first round), tick, goto_tick, secs (seconds into the round,
counted from the end of freeze time), weapon, bullets, moving (bullets fired too fast),
hits, speed (the first too-fast bullet's speed, or the first bullet's), limit.

No GUI code in here.
"""

import json
import os
import threading

FILE = "bad_moments.json"
VERSION = 1
BURST_GAP = 0.5        # seconds without shooting that end a burst (same as the overlay)
SPRAY_MIN = 8          # bullets in a row with no hit that count as a missed spray
LEAD_SECONDS = 2.0     # the jump command lands this long before the shot, to see it coming
AFTER_ROUND = 3.0      # shots this long after a round ends still belong to that round
GRACE = 1.10           # a bullet counts as "too fast" from 10 % over the limit; just over it
                       # costs almost no accuracy and would flood the list

KINDS = {
    "moving": "Shot while moving",
    "missed_spray": "Missed spray",
}

_LOCK = threading.Lock()


_MEMORY = {}  # bad_moments.json path -> (input stamp, file time, data): read each file once


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _mtime(path):
    try:
        return os.path.getmtime(path) if path else 0
    except OSError:
        return 0


def limits(out_dir, speeds_path=None):
    """{weapon: accurate speed}: the demo's own table, with the measured speeds on top
    (exactly how the overlay picks them)."""
    table = dict(_read_json(os.path.join(out_dir, "weapon_thresholds.json"), {}) or {})
    measured = _read_json(speeds_path, {}) if speeds_path else {}
    if isinstance(measured, dict):
        table.update(measured)
    out = {}
    for weapon, row in table.items():
        try:
            out[weapon] = float(row.get("accurate_speed"))
        except (AttributeError, TypeError, ValueError):
            pass
    return out


def round_table(rounds, played=None):
    """[(start_tick, freeze_end_tick, end_tick)] for each round, warmup left out.
    played: how many rounds the match had (from stats.json); extra early round ends (warmup)
    are dropped so the numbers match the match page."""
    ends = sorted(int(t) for t in rounds.get("round_end") or [])
    starts = sorted(int(t) for t in rounds.get("round_start") or [])
    freezes = sorted(int(t) for t in rounds.get("round_freeze_end") or [])
    if played and len(ends) > played:
        ends = ends[-played:]
    out, prev = [], 0
    for end in ends:
        fz = [t for t in freezes if prev <= t < end]
        freeze = fz[-1] if fz else prev
        st = [t for t in starts if prev <= t <= freeze]
        start = st[-1] if st else prev
        out.append((start, freeze, end))
        prev = end
    return out


def too_fast(speed, limit):
    return limit is not None and speed is not None and float(speed) > limit * GRACE


def _round_of(table, tick, after):
    for i, (start, _freeze, end) in enumerate(table):
        if start <= tick <= end + after:
            return i
    return None


def build(out_dir, speeds_path=None):
    shots = _read_json(os.path.join(out_dir, "shots.json"), []) or []
    rounds = _read_json(os.path.join(out_dir, "rounds.json"), {}) or {}
    stats = _read_json(os.path.join(out_dir, "stats.json"), {}) or {}
    rate = float(rounds.get("tickrate") or 64.0)
    table = round_table(rounds, stats.get("rounds") if isinstance(stats, dict) else None)
    lim = limits(out_dir, speeds_path)
    gap = BURST_GAP * rate

    by_player = {}
    for s in shots:
        by_player.setdefault(str(s.get("steamid")), []).append(s)

    players, names = {}, {}
    for sid, lst in by_player.items():
        lst.sort(key=lambda s: s["tick"])
        names[sid] = next((s.get("name") for s in lst if s.get("name")), sid)
        bursts, cur = [], []
        for s in lst:
            if cur and (s["tick"] - cur[-1]["tick"] > gap or s["weapon"] != cur[-1]["weapon"]):
                bursts.append(cur)
                cur = []
            cur.append(s)
        if cur:
            bursts.append(cur)

        moments = []
        for b in bursts:
            weapon = b[0]["weapon"]
            limit = lim.get(weapon)
            fast = [s for s in b if too_fast(s.get("speed"), limit)]
            hits = sum(1 for s in b if s.get("hit"))
            if fast:
                kind, first = "moving", fast[0]
            elif len(b) >= SPRAY_MIN and hits == 0:
                kind, first = "missed_spray", b[0]
            else:
                continue
            tick = int(first["tick"])
            ri = _round_of(table, tick, AFTER_ROUND * rate) if table else None
            if table and ri is None:
                continue  # warmup or between matches: not part of the game
            freeze = table[ri][1] if ri is not None else 0
            moments.append({
                "kind": kind,
                "round": None if ri is None else ri + 1,
                "tick": tick,
                "goto_tick": max(0, tick - int(LEAD_SECONDS * rate)),
                "secs": max(0, round((tick - freeze) / rate)) if ri is not None else None,
                "weapon": weapon,
                "bullets": len(b),
                "moving": len(fast),
                "hits": hits,
                "speed": None if first.get("speed") is None else round(float(first["speed"])),
                "limit": None if limit is None else round(limit),
            })
        if moments:
            players[sid] = moments
    return {"version": VERSION, "tickrate": rate, "names": names, "players": players}


def _stamp(out_dir, speeds_path):
    return [_mtime(os.path.join(out_dir, n)) for n in
            ("shots.json", "rounds.json", "stats.json", "weapon_thresholds.json")] + \
        [_mtime(speeds_path)]


def read(out_dir, speeds_path=None):
    """The bad moments of a demo; worked out again only when an input file changed.
    None if the demo has no shot data."""
    if not out_dir or not os.path.exists(os.path.join(out_dir, "shots.json")):
        return None
    path = os.path.join(out_dir, FILE)
    stamp = _stamp(out_dir, speeds_path)
    with _LOCK:
        mem = _MEMORY.get(path)  # already read: no need to load the file again
        if mem is not None and mem[0] == stamp and mem[1] == _mtime(path):
            return mem[2]
        cached = _read_json(path)
        if isinstance(cached, dict) and cached.get("version") == VERSION \
                and cached.get("stamp") == stamp:
            _MEMORY[path] = (stamp, _mtime(path), cached)
            return cached
        data = build(out_dir, speeds_path)
        data["stamp"] = stamp
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, path)
            _MEMORY[path] = (stamp, _mtime(path), data)
        except OSError:
            pass
        return data


def counts(data):
    """{steamid: {"moving": n, "missed_spray": n, "total": n}}"""
    out = {}
    for sid, moments in ((data or {}).get("players") or {}).items():
        c = {k: 0 for k in KINDS}
        for m in moments:
            c[m["kind"]] = c.get(m["kind"], 0) + 1
        c["total"] = len(moments)
        out[sid] = c
    return out


def goto_command(moment):
    return f"demo_gototick {int(moment['goto_tick'])}"


def clock(secs):
    """23 -> '0:23' (time since freeze time ended)."""
    if secs is None:
        return ""
    secs = int(secs)
    return f"{secs // 60}:{secs % 60:02d}"


def flagged_ticks(shots, lim):
    """For the overlay: {steamid: sorted list of ticks of bullets fired too fast}.
    shots: rows of shots.json; lim: {weapon: accurate speed}."""
    out = {}
    for s in shots:
        if too_fast(s.get("speed"), lim.get(s.get("weapon"))):
            out.setdefault(str(s.get("steamid")), []).append(int(s["tick"]))
    for v in out.values():
        v.sort()
    return out


if __name__ == "__main__":  # quick look: py -3.12 -m cs2overlay.stats.badmoments <demo cache folder> [speeds file]
    import sys
    d = build(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    for sid, ms in d["players"].items():
        c = counts(d)[sid]
        print(f"{d['names'].get(sid, sid)}: {c['moving']} moving, {c['missed_spray']} missed sprays")
        for m in ms[:4]:
            print(f"   round {m['round']} {clock(m['secs'])} {m['weapon']} {KINDS[m['kind']]}"
                  f" {m['speed']}/{m['limit']} u/s  {m['moving']}/{m['bullets']} fast  "
                  f"{goto_command(m)}")
