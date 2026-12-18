"""
matchstats.py - the full match breakdown for the match page (stats.json in a demo's cache folder).

  build(parser, info=None)   everything the match page shows, as a dict (see below)
  stats_for_demo(demo, out)  builds and writes stats.json for a .dem file
  read(out_dir)              the saved breakdown, or None

What it works out for every player:
  K / D / A, +/-, ADR, HS%, KAST%, a rating (the public HLTV 1.0 formula), opening kills and
  deaths, trade kills, 2k-5k rounds, utility damage, enemies flashed, flash assists,
  accuracy (bullets that hit an enemy / bullets fired), head accuracy (head hits / hits),
  pre-aim and time to damage, and the damage done each round.

Utility (added in version 2): grenades thrown of each kind, enemies and teammates flashed,
how long enemies stayed blind, HE and fire damage, flashes / HEs / molotovs that did nothing
(no enemy blinded or hurt), and grenades still held when the player died ("unused").

Opening duels (version 2): the first kill of each round is the opening duel. Saved per player
as won / lost, split by T and CT side, and how many rounds the team won after their opening
kill. The match also keeps a list of every round's opening duel.

Smokes (version 3): for every smoke a player threw, how long it stood between an enemy and the
thrower's team while that enemy was looking their way. Worked out from where everyone stands
and looks, sampled 8 times a second while the smoke is up. A teammate the
enemy could see anyway (CS2's own "spotted" flag, the one the radar uses) doesn't count. "Vision denied" adds up those
seconds over every enemy, "enemies blocked" counts enemies that had at least half a second of
it. The demo has no map walls, so a smoke still gets credit when a wall already hid the
teammate: read these as a good estimate, not exact. The match keeps a list of every smoke.

Pre-aim is an estimate: when an enemy first shows up for a player (CS2's own "spotted" flag,
the one the radar uses), how many degrees the crosshair was away from that enemy. Time to
damage is how long it took from that moment to the first hit. Lower is better for both.

Unusual stats data (version 5): raw numbers the "Unusual stats" view (suspicion.py) judges.
  Kills through smoke, through walls (wallbangs) and while the killer was flashed (CS2 writes
  these on every kill). Fast reactions: fights where the first hit came under 150 ms after
  the enemy showed up. Snaps: the first hit of a fight came right after the crosshair jumped
  30+ degrees in 2 ticks and then stopped dead. Hidden-enemy tracking: the crosshair stayed
  on an enemy the player could not see (CS2's "spotted" flag) for a second or more while
  that enemy moved across their view. Each of these is also kept as a moment with a tick, so
  it can be looked at in the demo. None of this proves anything: it only points at moments
  worth watching.

Ratings data (version 4): the raw numbers the 0-100 Utility / Aim / Positioning ratings
(ratings.py) are made from.
  Aim: every gun shot is checked for whether the shooter had an enemy spotted at that moment
  (CS2's "spotted" flag again) and whether it hit (an enemy hurt by that player on the shot
  tick or the 2 ticks after). From that: accuracy with an enemy spotted; counter-strafing
  (first bullet of each rifle burst, standing, enemy spotted: was the shooter under 34 % of
  the rifle's top speed); spray accuracy (rifle bursts of 3+ bullets with an enemy spotted);
  head accuracy without the AWP; time to damage counting only fights under 1 second.
  Positioning: a simple win-probability model (players alive on each side and whether the
  bomb is down, see win_prob) is stepped through every kill of every round. Each kill's swing
  is credited to the killer, shared out among everyone who damaged the victim (by damage),
  given to the flash assister, and charged to the victim (given back if they were traded).

No GUI code in here.
"""

import json
import math
import os
import threading

from cs2overlay.parsing import matchinfo
STATS_FILE = "stats.json"
VERSION = 5  # 2 = utility details and opening duels, 3 = smokes, 4 = rating data,
            # 5 = unusual stats
TICKRATE = 64
T, CT = matchinfo.T, matchinfo.CT

TRADE_TICKS = 5 * TICKRATE       # a death counts as traded if the killer dies within 5 s
ENGAGE_GAP = 3 * TICKRATE        # damage after 3 s of none on that enemy starts a new fight
LOOK_BACK = 3 * TICKRATE         # how far back to look for when the enemy was first seen
SPOT_GAP = 16                    # ticks the "seen" flag may flicker off within one sighting
FLASH_MIN = 1.0                  # seconds of blindness that count as "flashed"

NOT_GUNS = {"", "world", "knife", "knife_t", "bayonet", "taser", "hegrenade", "flashbang",
            "smokegrenade", "decoy", "molotov", "incgrenade", "inferno", "c4", "planted_c4"}
UTILITY = {"hegrenade", "molotov", "incgrenade", "inferno"}

GRENADES = {"flashbang": "flash", "smokegrenade": "smoke", "hegrenade": "he",
            "molotov": "molly", "incgrenade": "molly", "decoy": "decoy"}
# names in the "inventory" prop -> (kind, price)
HELD = {"flashbang": ("flash", 200), "high explosive grenade": ("he", 300),
        "smoke grenade": ("smoke", 300), "molotov": ("molly", 400),
        "incendiary grenade": ("molly", 500), "decoy grenade": ("decoy", 50)}
NADE_KINDS = ("flash", "smoke", "he", "molly", "decoy")

# smokes: the cloud is treated as a squashed ball over the spot where the grenade popped
SMOKE_R = 128            # units across from the middle (CS2 smokes are a little wider; edges are thin)
SMOKE_HALF_H = 88        # half its height
SMOKE_LIFT = 72          # middle of the cloud above the grenade
SMOKE_BLOOM = 1 * TICKRATE       # a smoke takes about a second to fill out
SMOKE_FADE = int(1.5 * TICKRATE)  # and starts thinning this long before it is gone
SMOKE_STEP = 8           # look every 8 ticks (8 times a second)
SMOKE_VIEW = 50          # degrees off the crosshair an enemy can still see someone
SMOKE_RANGE = 3500       # farther than this doesn't count as a sightline
SMOKE_MIN_SAMPLES = 4    # half a second before an enemy counts as "blocked"

# aim (version 4)
RIFLES = {"ak47": 215, "m4a1": 225, "m4a1_silencer": 225, "famas": 220, "galilar": 215,
          "aug": 220, "sg556": 210}  # top running speed of each rifle (units / s)
STOPPED = 0.34           # counter-strafed: under 34 % of the rifle's top speed
SEQ_GAP = 16             # ticks (a quarter second) between bullets of one burst / spray
SPRAY_MIN = 3            # bullets that make a burst a spray
HIT_WINDOW = 2           # a hurt this many ticks after a shot still belongs to it
SPOT_LOOK = range(-32, 9, 8)  # the "spotted" flag is rough, so it counts if it was on at any
                              # of these ticks around the shot (half a second before to 1/8 after)
TTD_MAX = 1000           # time to damage only counts fights under 1 s

# win probability (version 4): side A's chance = A^K / (A^K + B^K) with players alive, the
# Ts counting PLANT_BOOST times over while the bomb is down
WP_K = 2.5
PLANT_BOOST = 1.25
DEFUSE_LEFT = 0.75       # bomb down, every T dead: CTs still have to defuse in time

# unusual stats (version 5)
FAST_REACT = 150         # ms from the enemy showing up to the first hit counts as very fast
SNAP_DEG = 30            # crosshair turned this many degrees in the 2 ticks before the shot
SNAP_DEG_SNIPER = 45     # (snipers flick further for real, so they need more)
SNAP_SETTLE = 3          # and then moved less than this in the 4 ticks after the shot
HIDDEN_STEP = 8          # look 8 times a second
HIDDEN_DEG = 4           # crosshair this close to an enemy the player couldn't see
HIDDEN_MIN = 8           # for this many looks in a row (1 second)
HIDDEN_SWEEP = 10        # while the enemy moved this many degrees across the player's view
HIDDEN_RANGE = 3000      # only enemies closer than this
SNIPERS = {"awp", "ssg08", "scar20", "g3sg1"}

REASONS = {1: "bomb", 7: "defuse", 8: "elim", 9: "elim", 12: "time"}


# ------------------------------------------------------------------ small helpers
def _sid(value):
    s = str(value if value is not None else "").strip()
    if s.endswith(".0"):
        s = s[:-2]
    return "" if s in ("", "0", "nan", "None") else s


def _weapon(value):
    w = str(value if value is not None else "").strip().lower()
    return w[7:] if w.startswith("weapon_") else w


def is_gun(weapon):
    w = _weapon(weapon)
    return w not in NOT_GUNS and not w.startswith("knife")


def _event(parser, name):
    try:
        df = parser.parse_event(name)
    except Exception:
        return []
    if df is None or len(df) == 0:
        return []
    return df.to_dict("records")


def _reason(value):
    try:
        return REASONS.get(int(value), "elim")
    except (TypeError, ValueError):
        s = str(value).lower()
        for key, name in (("bomb", "bomb"), ("explod", "bomb"), ("defus", "defuse"),
                          ("time", "time"), ("saved", "time")):
            if key in s:
                return name
        return "elim"


def _median(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def rating(k, d, rounds, multi):
    """HLTV rating 1.0 (the published formula). multi: {1: n, 2: n, ...} rounds with n kills."""
    if rounds <= 0:
        return 0.0
    kill = k / rounds / 0.679
    survival = (rounds - d) / rounds / 0.317
    mk = sum(n * n * multi.get(n, 0) for n in range(1, 6)) / rounds / 1.277
    return round((kill + 0.7 * survival + mk) / 2.7, 2)


def _angle(att, vic):
    """Degrees between where att is aiming and vic's upper body. Rows hold X Y Z pitch yaw."""
    try:
        duck_a = float(att.get("duck_amount") or 0)
        duck_v = float(vic.get("duck_amount") or 0)
        ex, ey, ez = float(att["X"]), float(att["Y"]), float(att["Z"]) + 64 - 18 * duck_a
        tx, ty, tz = float(vic["X"]), float(vic["Y"]), float(vic["Z"]) + 58 - 18 * duck_v
        dx, dy, dz = tx - ex, ty - ey, tz - ez
        n = math.sqrt(dx * dx + dy * dy + dz * dz)
        if n < 1:
            return None
        p, y = math.radians(float(att["pitch"])), math.radians(float(att["yaw"]))
        fx, fy, fz = math.cos(p) * math.cos(y), math.cos(p) * math.sin(y), -math.sin(p)
        dot = (fx * dx + fy * dy + fz * dz) / n
        return math.degrees(math.acos(max(-1.0, min(1.0, dot))))
    except (KeyError, TypeError, ValueError):
        return None


# ------------------------------------------------------------------ building
def _rounds(parser):
    """[(start_tick, end_tick, winner_side, reason)] for every round played (warmup skipped)."""
    start = 0
    for e in _event(parser, "begin_new_match") + _event(parser, "round_announce_match_start"):
        start = max(start, int(e.get("tick") or 0))
    ends = [e for e in _event(parser, "round_end") if int(e.get("tick") or 0) > start]
    ends.sort(key=lambda e: int(e["tick"]))
    out, prev = [], start
    for e in ends:
        side = matchinfo._team_of(e.get("winner"))
        if side is None:
            continue
        tick = int(e["tick"])
        out.append((prev, tick, side, _reason(e.get("reason"))))
        prev = tick
    return out, start


def _sides(parser, ticks):
    """{tick: {steamid: side}} at the given ticks."""
    out = {}
    if not ticks:
        return out
    try:
        df = parser.parse_ticks(["team_num"], ticks=sorted(set(ticks)))
    except Exception:
        return out
    for r in df.to_dict("records"):
        sid, team = _sid(r.get("steamid")), matchinfo._int(r.get("team_num"))
        if sid and team in (T, CT):
            out.setdefault(int(r["tick"]), {})[sid] = team
    return out


def _round_index(rounds, tick):
    """Which round a tick belongs to (kills up to 3 s after a round ends count for that round)."""
    for i, (start, end, _s, _r) in enumerate(rounds):
        if start < tick <= end + 3 * TICKRATE:
            return i
    return None


def _preaim(parser, hurts, side_at):
    """{steamid: ([degrees], [ms])} from the first hit of every fight."""
    fights, last = [], {}
    for h in sorted(hurts, key=lambda h: h["tick"]):
        k = (h["att"], h["vic"])
        if h["tick"] - last.get(k, -10 ** 9) > ENGAGE_GAP:
            fights.append((h["tick"], h["att"], h["vic"]))
        last[k] = h["tick"]
    out = {}
    if not fights:
        return out
    ticks = sorted({t for tick, _a, _v in fights for t in range(max(1, tick - LOOK_BACK), tick + 1)})
    try:
        df = parser.parse_ticks(["X", "Y", "Z", "pitch", "yaw", "approximate_spotted_by",
                                 "duck_amount"], ticks=ticks)
    except Exception:
        return out
    rows = {}
    for r in df.to_dict("records"):
        rows[(int(r["tick"]), _sid(r.get("steamid")))] = r
    for tick, att, vic in fights:
        start, gap = None, 0
        for t in range(tick, max(0, tick - LOOK_BACK) - 1, -1):
            row = rows.get((t, vic))
            if row is None:
                continue
            seen_by = row.get("approximate_spotted_by")
            seen = seen_by is not None and att in {_sid(x) for x in list(seen_by)}
            if seen:
                start, gap = t, 0
            else:
                gap += 1
                if gap > SPOT_GAP:
                    break
        if start is None:
            continue
        a, v = rows.get((start, att)), rows.get((start, vic))
        if a is None or v is None:
            continue
        deg = _angle(a, v)
        if deg is None:
            continue
        degs, ms, events = out.setdefault(att, ([], [], []))
        degs.append(deg)
        ms.append((tick - start) * 1000.0 / TICKRATE)
        events.append((tick, vic, ms[-1]))
    return out


def _fights(hurts):
    """[(tick, attacker, victim)]: the first hit of every fight."""
    fights, last = [], {}
    for h in sorted(hurts, key=lambda h: h["tick"]):
        k = (h["att"], h["vic"])
        if h["tick"] - last.get(k, -10 ** 9) > ENGAGE_GAP:
            fights.append((h["tick"], h["att"], h["vic"]))
        last[k] = h["tick"]
    return fights


def _wasted_utility(parser, match_start, player, good_flash, nade_hurts):
    """Counts flashes that blinded no enemy, HEs that hurt no enemy and molotovs whose fire
    hurt no enemy. good_flash: {(thrower, entityid)}; nade_hurts: [(tick, thrower, weapon)]."""
    for e in _event(parser, "flashbang_detonate"):
        sid = _sid(e.get("user_steamid"))
        if sid and int(e.get("tick") or 0) > match_start and \
                (sid, e.get("entityid")) not in good_flash:
            player(sid)["flash_wasted"] += 1
    he_hits = {(t, a) for t, a, w in nade_hurts if w == "hegrenade"}
    for e in _event(parser, "hegrenade_detonate"):
        sid, tick = _sid(e.get("user_steamid")), int(e.get("tick") or 0)
        if sid and tick > match_start and \
                not any((t, sid) in he_hits for t in range(tick - 2, tick + 3)):
            player(sid)["he_wasted"] += 1
    ends = {}
    for e in _event(parser, "inferno_expire"):
        ends[e.get("entityid")] = int(e.get("tick") or 0)
    fire = [(t, a) for t, a, w in nade_hurts if w != "hegrenade"]
    for e in _event(parser, "inferno_startburn"):
        sid, tick = _sid(e.get("user_steamid")), int(e.get("tick") or 0)
        if not sid or tick <= match_start:
            continue
        end = ends.get(e.get("entityid"), tick + 7 * TICKRATE) + TICKRATE
        if not any(a == sid and tick <= t <= end for t, a in fire):
            player(sid)["molly_wasted"] += 1


def _unused_utility(parser, deaths, player):
    """Grenades each player was still holding when they died (from the inventory prop)."""
    ticks = sorted({max(1, int(d["tick"]) - 1) for d in deaths})
    if not ticks:
        return
    try:
        df = parser.parse_ticks(["inventory"], ticks=ticks)
    except Exception:
        return
    held = {}
    for r in df.to_dict("records"):
        held[(int(r["tick"]), _sid(r.get("steamid")))] = r.get("inventory")
    for d in deaths:
        vic = _sid(d.get("user_steamid"))
        items = held.get((max(1, int(d["tick"]) - 1), vic))
        if not vic or items is None:
            continue
        for item in list(items):
            kind = HELD.get(str(item).strip().lower())
            if kind:
                player(vic)["unused"] += 1
                player(vic)["unused_value"] += kind[1]


def _seg_hits_smoke(a, b, c):
    """True when the line from a to b (x, y, z) goes through the smoke whose middle is c."""
    k = SMOKE_R / SMOKE_HALF_H  # stretch heights so the cloud becomes a plain ball
    ax, ay, az = a[0] - c[0], a[1] - c[1], (a[2] - c[2]) * k
    dx, dy, dz = b[0] - a[0], b[1] - a[1], (b[2] - a[2]) * k
    dd = dx * dx + dy * dy + dz * dz
    if dd < 1:
        return ax * ax + ay * ay + az * az <= SMOKE_R * SMOKE_R
    t = max(0.0, min(1.0, -(ax * dx + ay * dy + az * dz) / dd))
    px, py, pz = ax + t * dx, ay + t * dy, az + t * dz
    return px * px + py * py + pz * pz <= SMOKE_R * SMOKE_R


def _smoke_list(parser, rounds, match_start):
    """[(thrower, start_tick, end_tick, (x, y, z middle), round_index, pop_tick)]."""
    expires = {}
    for e in _event(parser, "smokegrenade_expired"):
        expires.setdefault(e.get("entityid"), []).append(int(e.get("tick") or 0))
    out = []
    for e in sorted(_event(parser, "smokegrenade_detonate"), key=lambda e: int(e["tick"])):
        sid, tick = _sid(e.get("user_steamid")), int(e.get("tick") or 0)
        if not sid or tick <= match_start:
            continue
        try:
            mid = (float(e["x"]), float(e["y"]), float(e["z"]) + SMOKE_LIFT)
        except (KeyError, TypeError, ValueError):
            continue
        # entity numbers get reused, so take the first "gone" after this smoke popped
        end = min([t for t in expires.get(e.get("entityid"), []) if t > tick],
                  default=tick + 22 * TICKRATE)
        ri = _round_index(rounds, tick) if rounds else None
        if ri is not None and ri + 1 < len(rounds):
            end = min(end, rounds[ri + 1][0] + 5 * TICKRATE)  # cleared for the next round
        start, end = tick + SMOKE_BLOOM, end - SMOKE_FADE
        if end > start:
            out.append((sid, start, end, mid, ri, tick))
    return out


def _smokes(parser, rounds, match_start, player):
    """Works out what every smoke blocked. Adds smoke_* numbers to the players and returns the
    match's list of smokes."""
    smokes = _smoke_list(parser, rounds, match_start)
    if not smokes:
        return []
    freezes = sorted(int(e.get("tick") or 0) for e in _event(parser, "round_freeze_end"))
    ticks = sorted({t for _s, a, b, _m, _r, _p in smokes for t in range(a, b + 1, SMOKE_STEP)})
    try:
        df = parser.parse_ticks(["X", "Y", "Z", "pitch", "yaw", "team_num", "is_alive",
                                 "duck_amount", "approximate_spotted_by"], ticks=ticks)
    except Exception as exc:
        print(f"could not read player positions for smokes: {exc}")
        return []
    at = {}
    for r in df.to_dict("records"):
        if r.get("is_alive") is False:
            continue
        team = matchinfo._int(r.get("team_num"))
        sid = _sid(r.get("steamid"))
        if team not in (T, CT) or not sid:
            continue
        try:
            x, y, z = float(r["X"]), float(r["Y"]), float(r["Z"])
            duck = float(r.get("duck_amount") or 0)
            p, yaw = math.radians(float(r["pitch"])), math.radians(float(r["yaw"]))
        except (KeyError, TypeError, ValueError):
            continue
        eye = (x, y, z + 64 - 18 * duck)
        body = (x, y, z + 40 - 12 * duck)
        look = (math.cos(p) * math.cos(yaw), math.cos(p) * math.sin(yaw), -math.sin(p))
        seen = r.get("approximate_spotted_by")
        seen = {_sid(s) for s in list(seen)} if seen is not None else set()
        at.setdefault(int(r["tick"]), []).append((sid, team, eye, body, look, seen))

    cos_view = math.cos(math.radians(SMOKE_VIEW))
    denied = {}  # thrower -> {(tick, enemy)} so two of their smokes at once count once
    out = []
    for sid, start, end, mid, ri, pop in smokes:
        side = None
        blocked = {}  # enemy -> samples
        for t in range(start, end + 1, SMOKE_STEP):
            rows = at.get(t) or []
            if side is None:
                side = next((team for s, team, *_ in rows if s == sid), None)
            if side is None:
                continue
            mates = [r for r in rows if r[1] == side]
            for e_sid, team, eye, _body, look, _seen in rows:
                if team == side:
                    continue
                for _m, _t, _eye, body, _look, seen in mates:
                    if e_sid in seen:
                        continue  # the enemy could see this teammate anyway
                    dx, dy, dz = body[0] - eye[0], body[1] - eye[1], body[2] - eye[2]
                    n = math.sqrt(dx * dx + dy * dy + dz * dz)
                    if n < 1 or n > SMOKE_RANGE:
                        continue
                    if (look[0] * dx + look[1] * dy + look[2] * dz) / n < cos_view:
                        continue
                    if _seg_hits_smoke(eye, body, mid):
                        blocked[e_sid] = blocked.get(e_sid, 0) + 1
                        denied.setdefault(sid, set()).add((t, e_sid))
                        break
        secs = sum(blocked.values()) * SMOKE_STEP / TICKRATE
        enemies = sum(1 for n in blocked.values() if n >= SMOKE_MIN_SAMPLES)
        p = player(sid)
        p["smokes"] += 1
        p["smoke_enemies"] += enemies
        if secs < 1.0:
            p["smoke_wasted"] += 1
        freeze = max((f for f in freezes if f <= pop), default=None)
        out.append({"thrower": sid, "round": (ri + 1) if ri is not None else None,
                    "tick": pop, "goto_tick": max(1, pop - 2 * TICKRATE),
                    "time": round((pop - freeze) / TICKRATE) if freeze is not None else None, "x": round(mid[0]), "y": round(mid[1]),
                    "secs": round(secs, 1), "enemies": enemies})
    for sid, keys in denied.items():
        player(sid)["smoke_denied"] += len(keys) * SMOKE_STEP / TICKRATE
    return out


def win_prob(ct, t, planted=False):
    """The CTs' chance (0-1) to win the round with ct and t players alive. A simple model:
    5v4 is about 64 %, 2v1 about 85 %, 1v1 50 % (64 % for the T after the plant)."""
    if ct <= 0:
        return 0.0
    if t <= 0:
        return DEFUSE_LEFT if planted else 1.0
    tt = t * PLANT_BOOST if planted else t
    a, b = ct ** WP_K, tt ** WP_K
    return a / (a + b)


def _aim_details(parser, shots, hurt_ticks, player):
    """Spotted accuracy, counter-strafing and spray accuracy (adds to the players).
    shots: [(tick, steamid, weapon)] gun shots; hurt_ticks: {(attacker, tick)} gun hits."""
    if not shots:
        return
    ticks = sorted({t for t, _s, _w in shots})
    look = sorted({t + o for t in ticks for o in SPOT_LOOK if t + o > 0})
    try:
        # speed comes from how far the player moved since the tick before (demoparser2's
        # own velocity props only work when every tick is read)
        df = parser.parse_ticks(["X", "Y", "duck_amount", "team_num"],
                                ticks=sorted(set(ticks) | {t - 1 for t in ticks if t > 1}))
        seen_df = parser.parse_ticks(["team_num", "is_alive", "approximate_spotted_by"],
                                     ticks=look)
    except Exception as exc:
        print(f"could not read shot details: {exc}")
        return
    rows, spotters = {}, {}
    for r in df.to_dict("records"):
        sid = _sid(r.get("steamid"))
        if sid:
            rows[(int(r["tick"]), sid)] = r
    for r in seen_df.to_dict("records"):
        if r.get("is_alive") is False:
            continue
        seen = r.get("approximate_spotted_by")
        team = matchinfo._int(r.get("team_num"))
        for s in (list(seen) if seen is not None else []):
            spotters.setdefault(int(r["tick"]), set()).add((_sid(s), team))

    def spotted(sid, tick, team):
        return any(s == sid and other != team
                   for o in SPOT_LOOK for s, other in spotters.get(tick + o, ()))

    def hit(sid, tick):
        return any((sid, t) in hurt_ticks for t in range(tick, tick + HIT_WINDOW + 1))

    by_player = {}
    for t, sid, w in sorted(shots):
        by_player.setdefault(sid, []).append((t, w))
    for sid, lst in by_player.items():
        p = player(sid)
        seqs, cur = [], []
        for t, w in lst:
            if cur and (t - cur[-1][0] > SEQ_GAP or w != cur[-1][1]):
                seqs.append(cur)
                cur = []
            cur.append((t, w))
        if cur:
            seqs.append(cur)
        for seq in seqs:
            info = []
            for i, (t, w) in enumerate(seq):
                r = rows.get((t, sid)) or {}
                team = matchinfo._int(r.get("team_num"))
                h = hit(sid, t)
                # a bullet that hurt an enemy had one in sight (wallbangs aside)
                sp = h or (team in (T, CT) and spotted(sid, t, team))
                info.append((sp, h))
                if sp:
                    p["spot_shots"] += 1
                    p["spot_hits"] += 1 if h else 0
                if i == 0 and w in RIFLES:  # counter-strafing: first bullet of a rifle burst
                    prev = rows.get((t - 1, sid))
                    try:
                        duck = float(r.get("duck_amount") or 0)
                        speed = math.hypot(float(r["X"]) - float(prev["X"]),
                                           float(r["Y"]) - float(prev["Y"])) * TICKRATE
                    except (KeyError, TypeError, ValueError):
                        continue
                    if duck < 0.5 and speed == speed and speed < 400:  # 400+: a respawn / jump in position
                        p["cs_shots"] += 1
                        if speed < STOPPED * RIFLES[w]:
                            p["cs_good"] += 1
            if len(seq) >= SPRAY_MIN and seq[0][1] in RIFLES and any(sp for sp, _h in info):
                p["spray_shots"] += len(seq)
                p["spray_hits"] += sum(1 for _sp, h in info if h)


# ------------------------------------------------------------------ unusual stats (version 5)
def _turn(a, b):
    """Degrees between two view directions (rows with pitch and yaw)."""
    try:
        out = []
        for r in (a, b):
            p, y = math.radians(float(r["pitch"])), math.radians(float(r["yaw"]))
            out.append((math.cos(p) * math.cos(y), math.cos(p) * math.sin(y), -math.sin(p)))
    except (KeyError, TypeError, ValueError):
        return None
    dot = sum(x * y for x, y in zip(*out))
    return math.degrees(math.acos(max(-1.0, min(1.0, dot))))


def _snaps(parser, fights, shots, player, moment):
    """Finds fights opened by a crosshair snap: 30+ degrees in 2 ticks, then dead still.
    fights: [(hit_tick, att, vic)]; shots: [(tick, steamid, weapon)]."""
    by_player = {}
    for t, sid, w in shots:
        by_player.setdefault(sid, []).append((t, w))
    items = []
    for tick, att, vic in fights:
        shot = max(((t, w) for t, w in by_player.get(att, ())
                    if tick - HIT_WINDOW <= t <= tick), default=None)
        if shot is not None:
            items.append((shot[0], att, vic, shot[1]))
    if not items:
        return
    ticks = sorted({s + o for s, _a, _v, _w in items for o in (-2, 0, 4) if s + o > 0})
    try:
        df = parser.parse_ticks(["pitch", "yaw"], ticks=ticks)
    except Exception as exc:
        print(f"could not read crosshair snaps: {exc}")
        return
    rows = {(int(r["tick"]), _sid(r.get("steamid"))): r for r in df.to_dict("records")}
    for shot, att, vic, w in items:
        before, at, after = rows.get((shot - 2, att)), rows.get((shot, att)), \
            rows.get((shot + 4, att))
        if before is None or at is None or after is None:
            continue
        turn, settle = _turn(before, at), _turn(at, after)
        if turn is None or settle is None:
            continue
        p = player(att)
        p["snap_checked"] += 1
        if turn >= (SNAP_DEG_SNIPER if w in SNIPERS else SNAP_DEG) and settle <= SNAP_SETTLE:
            p["snaps"] += 1
            moment(att, "snap", shot, victim=vic, value=round(turn),
                   text=f"crosshair jumped {turn:.0f}° in 2 ticks onto the enemy, then hit")


def _hidden_aim(parser, rounds, freezes, gun_hurts, player, moment):
    """Seconds each player's crosshair followed an enemy they could not see."""
    ticks = []
    for start, end, _w, _r in rounds:
        go = min((f for f in freezes if start <= f < end), default=start)
        ticks.extend(range(go, end, HIDDEN_STEP))
    if not ticks:
        return
    try:
        df = parser.parse_ticks(["X", "Y", "Z", "pitch", "yaw", "duck_amount", "is_alive",
                                 "team_num", "approximate_spotted_by"], ticks=ticks)
    except Exception as exc:
        print(f"could not read hidden-enemy aim: {exc}")
        return
    alive, seen = {}, {}
    for r in df.to_dict("records"):
        sid, team = _sid(r.get("steamid")), matchinfo._int(r.get("team_num"))
        if not sid or team not in (T, CT) or r.get("is_alive") is False:
            continue
        t = int(r["tick"])
        alive.setdefault(t, []).append((sid, team, r))
        by = r.get("approximate_spotted_by")
        seen[(t, sid)] = {_sid(x) for x in (list(by) if by is not None else [])}
    hurts = {}
    for h in gun_hurts:
        hurts.setdefault((h["att"], h["vic"]), []).append(h["tick"])

    def finish(a, b, run):
        start, end, lo, hi = run
        if (end - start) // HIDDEN_STEP + 1 < HIDDEN_MIN or hi - lo < HIDDEN_SWEEP:
            return
        if any(start - TICKRATE <= t <= end + TICKRATE for t in hurts.get((a, b), ())):
            return  # they shot each other, so the enemy was in sight after all
        secs = (end - start + HIDDEN_STEP) / TICKRATE
        p = player(a)
        p["hidden_tracks"] += 1
        p["hidden_secs"] += secs
        moment(a, "hidden", start, victim=b, value=round(secs, 1),
               text=f"crosshair followed a hidden enemy for {secs:.1f}s "
                    f"as they moved {hi - lo:.0f}° across")

    runs = {}
    for t in ticks:
        now = alive.get(t, ())
        live = set()
        for a, ta, ra in now:
            for b, tb, rb in now:
                if ta == tb:
                    continue
                try:
                    dx, dy = float(rb["X"]) - float(ra["X"]), float(rb["Y"]) - float(ra["Y"])
                except (KeyError, TypeError, ValueError):
                    continue
                if dx * dx + dy * dy > HIDDEN_RANGE * HIDDEN_RANGE:
                    continue
                # hidden: the "spotted" flag is off now and on the looks either side
                if any(a in seen.get((t + o, b), ()) for o in (-HIDDEN_STEP, 0, HIDDEN_STEP)):
                    continue
                off = _angle(ra, rb)
                if off is None or off > HIDDEN_DEG:
                    continue
                key = (a, b)
                bearing = math.degrees(math.atan2(dy, dx))
                run = runs.get(key)
                if run is not None and run[1] == t - HIDDEN_STEP:
                    last = run[4]
                    bearing = last + ((bearing - last + 180) % 360 - 180)  # unwrap
                    run[1], run[2], run[3], run[4] = t, min(run[2], bearing), \
                        max(run[3], bearing), bearing
                else:
                    if run is not None:
                        finish(a, b, run[:4])
                    runs[key] = [t, t, bearing, bearing, bearing]
                live.add(key)
        for key in [k for k in runs if k not in live and runs[k][1] < t]:
            finish(key[0], key[1], runs.pop(key)[:4])
    for key, run in runs.items():
        finish(key[0], key[1], run[:4])


def _swings(rounds, per_round, round_hurts, plants, side, names, player, n_rounds):
    """Steps the win-probability model through every round. Adds pos_kill / pos_dmg /
    pos_death / pos_flash (in percentage points) and round_swing to the players."""
    for ri, kills in enumerate(per_round):
        if ri >= len(rounds):
            break
        start, end = rounds[ri][0], rounds[ri][1]
        alive = {T: 0, CT: 0}
        for sid in names:
            s = side(sid, ri)
            if s in alive:
                alive[s] += 1
        if not alive[T] or not alive[CT]:
            continue
        plant = min((t for t in plants if start < t <= end), default=None)
        dmg_on = {}  # victim -> {attacker: damage}
        hurts = round_hurts.get(ri, [])
        hi = 0
        recent = []  # (tick, killer, victim side, victim, swing)
        for d in kills:
            tick = int(d["tick"])
            while hi < len(hurts) and hurts[hi][0] <= tick:
                _t, a, v, dmg = hurts[hi]
                dmg_on.setdefault(v, {})
                dmg_on[v][a] = dmg_on[v].get(a, 0) + dmg
                hi += 1
            vic, att, ast = _sid(d.get("user_steamid")), _sid(d.get("attacker_steamid")), \
                _sid(d.get("assister_steamid"))
            vs = side(vic, ri)
            if vs not in alive or alive[vs] <= 0:
                continue
            planted = plant is not None and plant <= tick
            before = win_prob(alive[CT], alive[T], planted)
            alive[vs] -= 1
            after = win_prob(alive[CT], alive[T], planted)
            swing = abs(before - after) * 100  # what the victim's team lost
            if vic in names:
                player(vic)["pos_death"] -= swing
                player(vic)["round_swing"][ri] -= swing
            enemy_kill = att and att != vic and side(att, ri) not in (None, vs)
            if enemy_kill:
                player(att)["pos_kill"] += swing
                player(att)["round_swing"][ri] += swing
                # a trade: this victim had just killed one of att's teammates
                for rt, killer, k_side, first_vic, lost in reversed(recent):
                    if killer == vic and tick - rt <= TRADE_TICKS and k_side == side(att, ri):
                        back = min(swing, lost)
                        player(first_vic)["pos_death"] += back
                        player(first_vic)["round_swing"][ri] += back
                        break
                recent.append((tick, att, vs, vic, swing))
            dealt = {a: x for a, x in dmg_on.get(vic, {}).items() if side(a, ri) not in (None, vs)}
            total = sum(dealt.values())
            for a, x in dealt.items():
                player(a)["pos_dmg"] += swing * x / total
            if ast and d.get("assistedflash") is True and side(ast, ri) not in (None, vs):
                player(ast)["pos_flash"] += swing
                player(ast)["round_swing"][ri] += swing


def build(parser, info=None):
    """The match page's numbers. info is matchinfo's summary (names, teams, score) if at hand."""
    if info is None:
        info = matchinfo.summarize(parser)
    rounds, match_start = _rounds(parser)
    n_rounds = len(rounds) or int(info.get("rounds") or 0)
    names = {sid: p.get("name", "") for sid, p in info.get("players", {}).items()}
    final_team = {sid: p.get("team") for sid, p in info.get("players", {}).items()}

    # which side everyone was on in each round (sides swap at half time)
    sides = _sides(parser, [max(1, end - 2) for _s, end, _w, _r in rounds])
    side_in = [sides.get(max(1, end - 2), {}) for _s, end, _w, _r in rounds]

    def side(sid, ri):
        if ri is not None and ri < len(side_in) and sid in side_in[ri]:
            return side_in[ri][sid]
        return final_team.get(sid)

    def enemies(a, b, ri):
        sa, sb = side(a, ri), side(b, ri)
        return sa is not None and sb is not None and sa != sb

    P = {}

    def player(sid):
        if sid not in P:
            P[sid] = {"k": 0, "d": 0, "a": 0, "dmg": 0, "hs": 0, "entry_k": 0, "entry_d": 0,
                      "trades": 0, "multi": {}, "util": 0, "flashed": 0, "flash_assists": 0,
                      "shots": 0, "hits": 0, "head_hits": 0, "kast": 0,
                      "thrown": {k: 0 for k in NADE_KINDS}, "he_dmg": 0, "molly_dmg": 0,
                      "blind_time": 0.0, "team_flashed": 0, "flash_wasted": 0,
                      "he_wasted": 0, "molly_wasted": 0, "unused": 0, "unused_value": 0,
                      "entry_t": [0, 0], "entry_ct": [0, 0], "entry_wins": 0,
                      "smokes": 0, "smoke_enemies": 0, "smoke_denied": 0.0,
                      "smoke_wasted": 0, "round_dmg": [0] * n_rounds,
                      "spot_shots": 0, "spot_hits": 0, "cs_shots": 0, "cs_good": 0,
                      "spray_shots": 0, "spray_hits": 0, "hits_noawp": 0, "head_noawp": 0,
                      "pos_kill": 0.0, "pos_dmg": 0.0, "pos_death": 0.0, "pos_flash": 0.0,
                      "round_swing": [0.0] * n_rounds,
                      "kills_smoke": 0, "kills_wall": 0, "kills_blind": 0, "fast_reacts": 0,
                      "snaps": 0, "snap_checked": 0, "hidden_tracks": 0, "hidden_secs": 0.0}
        return P[sid]

    for sid in names:
        player(sid)

    freezes = sorted(int(e.get("tick") or 0) for e in _event(parser, "round_freeze_end"))
    unusual = []  # moments worth a look (version 5)

    def moment(sid, kind, tick, victim=None, value=None, text=""):
        ri = _round_index(rounds, tick) if rounds else None
        freeze = max((f for f in freezes if f <= tick), default=None)
        unusual.append({"player": sid, "kind": kind, "tick": tick,
                        "goto_tick": max(1, tick - 3 * TICKRATE),
                        "round": (ri + 1) if ri is not None else None,
                        "time": round((tick - freeze) / TICKRATE) if freeze is not None else None,
                        "victim": victim, "value": value, "text": text})

    # ---- kills, rounds, trades, KAST
    deaths = [d for d in _event(parser, "player_death") if int(d.get("tick") or 0) > match_start]
    deaths.sort(key=lambda d: int(d["tick"]))
    per_round = [[] for _ in range(n_rounds)]
    openings = []
    for d in deaths:
        ri = _round_index(rounds, int(d["tick"])) if rounds else None
        if ri is not None:
            per_round[ri].append(d)

    for ri, kills in enumerate(per_round):
        killed, kast_ok, kills_by = set(), set(), {}
        first = True
        for d in kills:
            vic, att, ast = _sid(d.get("user_steamid")), _sid(d.get("attacker_steamid")), \
                _sid(d.get("assister_steamid"))
            if not vic:
                continue
            player(vic)["d"] += 1
            killed.add(vic)
            enemy_kill = att and att != vic and enemies(att, vic, ri)
            if enemy_kill:
                p = player(att)
                p["k"] += 1
                p["hs"] += 1 if d.get("headshot") is True else 0
                kills_by[att] = kills_by.get(att, 0) + 1
                kast_ok.add(att)
                if is_gun(d.get("weapon")):
                    t_kill = int(d["tick"])
                    if d.get("thrusmoke") is True:
                        p["kills_smoke"] += 1
                        moment(att, "smoke_kill", t_kill, vic, text="kill through a smoke")
                    if matchinfo._int(d.get("penetrated")) > 0:
                        p["kills_wall"] += 1
                        moment(att, "wall_kill", t_kill, vic, text="kill through a wall")
                    if d.get("attackerblind") is True:
                        p["kills_blind"] += 1
                        moment(att, "blind_kill", t_kill, vic, text="kill while flashed")
                if first:
                    p["entry_k"] += 1
                    player(vic)["entry_d"] += 1
                    first = False
                    s_att, s_vic = side(att, ri), side(vic, ri)
                    player(att)["entry_t" if s_att == T else "entry_ct"][0] += 1
                    player(vic)["entry_t" if s_vic == T else "entry_ct"][1] += 1
                    won = ri < len(rounds) and rounds[ri][2] == s_att
                    if won:
                        p["entry_wins"] += 1
                    openings.append({"round": ri + 1, "killer": att, "victim": vic,
                                     "weapon": _weapon(d.get("weapon")), "won": bool(won),
                                     "tick": int(d["tick"])})
                # traded: the killer dies to one of vic's teammates soon after
                for later in kills:
                    t = int(later["tick"])
                    if int(d["tick"]) < t <= int(d["tick"]) + TRADE_TICKS and \
                            _sid(later.get("user_steamid")) == att:
                        avenger = _sid(later.get("attacker_steamid"))
                        if avenger and avenger != vic and not enemies(avenger, vic, ri):
                            kast_ok.add(vic)
                            player(avenger)["trades"] += 1
                        break
            if ast and enemies(ast, vic, ri):
                player(ast)["a"] += 1
                kast_ok.add(ast)
                if d.get("assistedflash") is True:
                    player(ast)["flash_assists"] += 1
        for sid in names:
            if side(sid, ri) is None:
                continue
            if sid in kast_ok or sid not in killed:
                player(sid)["kast"] += 1
        for sid, n in kills_by.items():
            m = player(sid)["multi"]
            m[min(n, 5)] = m.get(min(n, 5), 0) + 1

    # ---- damage, accuracy, utility
    gun_hurts, hit_keys, nade_hurts = [], set(), []
    hurt_ticks, round_hurts, shots = set(), {}, []
    for h in _event(parser, "player_hurt"):
        tick = int(h.get("tick") or 0)
        if tick <= match_start:
            continue
        att, vic = _sid(h.get("attacker_steamid")), _sid(h.get("user_steamid"))
        ri = _round_index(rounds, tick) if rounds else None
        if not att or att == vic or not enemies(att, vic, ri):
            continue
        p = player(att)
        dmg = matchinfo._int(h.get("dmg_health"))
        p["dmg"] += dmg
        if ri is not None and ri < n_rounds:
            p["round_dmg"][ri] += dmg
            round_hurts.setdefault(ri, []).append((tick, att, vic, dmg))
        weapon = _weapon(h.get("weapon"))
        if weapon in UTILITY:
            p["util"] += dmg
            if weapon == "hegrenade":
                p["he_dmg"] += dmg
            else:
                p["molly_dmg"] += dmg
            nade_hurts.append((tick, att, weapon))
        elif is_gun(weapon):
            key = (att, vic, tick)
            if key not in hit_keys:  # shotgun pellets in one tick are one shot
                hit_keys.add(key)
                p["hits"] += 1
                head = str(h.get("hitgroup", "")).lower() == "head"
                if head:
                    p["head_hits"] += 1
                if weapon != "awp":
                    p["hits_noawp"] += 1
                    p["head_noawp"] += 1 if head else 0
                gun_hurts.append({"tick": tick, "att": att, "vic": vic})
            hurt_ticks.add((att, tick))

    for f in _event(parser, "weapon_fire"):
        if int(f.get("tick") or 0) <= match_start:
            continue
        sid = _sid(f.get("user_steamid"))
        if not sid:
            continue
        weapon = _weapon(f.get("weapon"))
        if weapon in GRENADES:
            player(sid)["thrown"][GRENADES[weapon]] += 1
        elif is_gun(weapon):
            player(sid)["shots"] += 1
            shots.append((int(f["tick"]), sid, weapon))

    good_flash = set()  # flashbang entities that blinded an enemy
    for b in _event(parser, "player_blind"):
        tick = int(b.get("tick") or 0)
        att, vic = _sid(b.get("attacker_steamid")), _sid(b.get("user_steamid"))
        if tick <= match_start or not att or att == vic:
            continue
        ri = _round_index(rounds, tick) if rounds else None
        secs = float(b.get("blind_duration") or 0)
        if enemies(att, vic, ri):
            if secs >= FLASH_MIN:
                player(att)["flashed"] += 1
                good_flash.add((att, b.get("entityid")))
            player(att)["blind_time"] += secs
        elif secs >= FLASH_MIN and side(att, ri) is not None and side(att, ri) == side(vic, ri):
            player(att)["team_flashed"] += 1
    _wasted_utility(parser, match_start, player, good_flash, nade_hurts)
    _unused_utility(parser, deaths, player)
    smokes = _smokes(parser, rounds, match_start, player)

    aim = _preaim(parser, gun_hurts, side)
    _aim_details(parser, shots, hurt_ticks, player)
    for sid, (_d, _m, events) in aim.items():
        for tick, vic, ms_ in events:
            if ms_ < FAST_REACT:
                player(sid)["fast_reacts"] += 1
                moment(sid, "fast", tick, vic, value=round(ms_),
                       text=f"hit {ms_:.0f} ms after the enemy showed up")
    _snaps(parser, _fights(gun_hurts), shots, player, moment)
    _hidden_aim(parser, rounds, freezes, gun_hurts, player, moment)
    for lst in round_hurts.values():
        lst.sort()
    plants = sorted(int(e.get("tick") or 0) for e in _event(parser, "bomb_planted"))
    _swings(rounds, per_round, round_hurts, plants, side, names, player, n_rounds)

    # ---- per player results
    players = {}
    for sid, p in P.items():
        if sid not in names:
            continue  # bots / spectators that never showed up on the scoreboard
        base = info["players"][sid]
        k, d, a = base.get("k", p["k"]), base.get("d", p["d"]), base.get("a", p["a"])
        dmg = base.get("dmg") or p["dmg"]
        degs, ms, _events = aim.get(sid, ([], [], []))
        shots = max(p["shots"], p["hits"])
        players[sid] = {
            "name": names[sid], "team": final_team.get(sid),
            "k": k, "d": d, "a": a, "diff": k - d,
            "adr": round(dmg / n_rounds, 1) if n_rounds else 0.0,
            "hs_pct": round(100 * base.get("hs", p["hs"]) / k) if k else 0,
            "kast": round(100 * p["kast"] / len(rounds)) if rounds else None,
            "rating": rating(k, d, n_rounds, p["multi"]),
            "entry_k": p["entry_k"], "entry_d": p["entry_d"], "trades": p["trades"],
            "multi": {str(n): p["multi"].get(n, 0) for n in range(2, 6)},
            "util_dmg": p["util"], "flashed": p["flashed"], "flash_assists": p["flash_assists"],
            "shots": shots, "hits": p["hits"],
            "accuracy": round(100 * p["hits"] / shots, 1) if shots else None,
            "head_acc": round(100 * p["head_hits"] / p["hits"], 1) if p["hits"] else None,
            "preaim": round(_median(degs), 1) if degs else None,
            "ttd": round(_median(ms)) if ms else None,
            "fights": len(degs),
            "round_dmg": p["round_dmg"],
            # version 2
            "thrown": p["thrown"], "he_dmg": p["he_dmg"], "molly_dmg": p["molly_dmg"],
            "blind_time": round(p["blind_time"], 1), "team_flashed": p["team_flashed"],
            "flash_wasted": p["flash_wasted"], "he_wasted": p["he_wasted"],
            "molly_wasted": p["molly_wasted"], "unused": p["unused"],
            "unused_value": p["unused_value"],
            "entry_t": p["entry_t"], "entry_ct": p["entry_ct"], "entry_wins": p["entry_wins"],
            "kast_rounds": p["kast"], "rounds": n_rounds, "dmg": dmg,
            "hs": base.get("hs", p["hs"]), "head_hits": p["head_hits"],
            "multi_all": {str(n): p["multi"].get(n, 0) for n in range(1, 6)},
            # version 3
            "smokes": p["smokes"], "smoke_enemies": p["smoke_enemies"],
            "smoke_denied": round(p["smoke_denied"], 1), "smoke_wasted": p["smoke_wasted"],
            # version 4 (ratings)
            "spot_shots": p["spot_shots"], "spot_hits": p["spot_hits"],
            "cs_shots": p["cs_shots"], "cs_good": p["cs_good"],
            "spray_shots": p["spray_shots"], "spray_hits": p["spray_hits"],
            "hits_noawp": p["hits_noawp"], "head_noawp": p["head_noawp"],
            "ttd_fast": round(_median([m for m in ms if m <= TTD_MAX])) if any(
                m <= TTD_MAX for m in ms) else None,
            "ttd_fights": sum(1 for m in ms if m <= TTD_MAX),
            "pos_kill": round(p["pos_kill"], 1), "pos_dmg": round(p["pos_dmg"], 1),
            "pos_death": round(p["pos_death"], 1), "pos_flash": round(p["pos_flash"], 1),
            "round_swing": [round(x, 1) for x in p["round_swing"]],
            # version 5 (unusual stats)
            "kills_smoke": p["kills_smoke"], "kills_wall": p["kills_wall"],
            "kills_blind": p["kills_blind"], "fast_reacts": p["fast_reacts"],
            "snaps": p["snaps"], "snap_checked": p["snap_checked"],
            "hidden_tracks": p["hidden_tracks"], "hidden_secs": round(p["hidden_secs"], 1),
        }

    # ---- round history, from the point of view of the final teams
    history = []
    for ri, (_s, _e, winner, reason) in enumerate(rounds):
        group = None
        for sid, team in final_team.items():
            now = side_in[ri].get(sid) if ri < len(side_in) else None
            if now is not None:
                group = team if now == winner else (CT if team == T else T)
                break
        history.append({"winner": group if group is not None else winner, "side": winner,
                        "reason": reason})

    return {"version": VERSION, "map": info.get("map", ""), "score": info.get("score", {}),
            "rounds": n_rounds, "duration": info.get("duration", 0), "players": players,
            "history": history, "openings": openings, "smokes": smokes,
            "unusual": sorted(unusual, key=lambda m: m["tick"])}


# ------------------------------------------------------------------ files
def write(out_dir, stats):
    os.makedirs(out_dir, exist_ok=True)
    tmp = os.path.join(out_dir, f"{STATS_FILE}.{os.getpid()}.{threading.get_ident()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(stats, f)
    os.replace(tmp, os.path.join(out_dir, STATS_FILE))


def read(out_dir):
    """The saved breakdown, or None if there is none, it is from an older version, or reading
    it failed earlier (then the file is {} so it isn't tried again and again)."""
    try:
        with open(os.path.join(out_dir, STATS_FILE), encoding="utf-8") as f:
            stats = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(stats, dict) or stats.get("version") != VERSION:
        return None
    return stats


def failed(out_dir):
    """True when a stats.json exists but holds nothing (building it failed before)."""
    try:
        with open(os.path.join(out_dir, STATS_FILE), encoding="utf-8") as f:
            return not json.load(f)
    except (OSError, ValueError):
        return False


def stats_for_demo(demo, out_dir):
    """Builds stats.json for a .dem file (also used for demos read before this existed)."""
    from demoparser2 import DemoParser
    with _LOCK:  # the match page and the background filler may ask at the same time
        if read(out_dir) is not None:
            return
        parser = DemoParser(demo)
        info = matchinfo.read(out_dir) or matchinfo.summarize(parser)
        write(out_dir, build(parser, info))


_LOCK = threading.Lock()
