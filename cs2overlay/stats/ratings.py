"""
ratings.py - three 0-100 ratings for every player in a match: Utility, Aim and Positioning.

Our own formulas. Each rating is made of a few parts. Every part is turned into a 0-100 score
by a straight line between two reference values (`zero` scores 0, `full` scores 100, anything
past either end is held at 0 or 100), then the parts are averaged with the weights below.
When a part can't be measured (for example no rifle bursts for counter-strafing, or no flashes
thrown for flash assists) it is left out and the other weights are scaled up to fill its place,
so a missing part never counts as zero. The reference values were picked so that a typical
matchmaking game lands around 50; tune them here if the numbers feel off.

Everything comes from stats.json (matchstats.py version 4), so changing a formula here needs
no re-reading of demos.

  compute(player)         {"utility": rating, "aim": rating, "positioning": rating}
                          rating = {"score": 0-100 or None, "parts": [part, ...]}
                          part = {"label", "value" (text), "score" (0-100 or None), "weight"}
  scores(player)          {"utility": n, "aim": n, "positioning": n} (just the numbers)
  average(list of (scores, rounds))   rounds-weighted average of several matches
  CATEGORIES              [(key, title)] in display order

Utility (how much, what it did, what was left over)
  Grenades thrown      25   grenades per round, decoys not counted      0.3 -> 1.5
  Enemies flashed      15   enemies blinded 1 s+ per round              0   -> 0.8
  Flash assists         8   per round                                   0   -> 0.12
  Grenade damage       14   HE + fire damage per round                  0   -> 10
  Smoke blocks          8   enemies blocked per smoke                   0.3 -> 3
  Useful grenades      10   % of grenades that blinded, hurt or blocked 30  -> 85 %
  Unused at death      20   grenades still held when dying, per round   0.6 -> 0 (fewer is better)
  (a player who threw nothing at all scores 0 on the middle five instead of having them left out)

Aim
  Accuracy (enemy spotted)  20   hits / shots fired with an enemy spotted    15 -> 50 %
  Head accuracy             15   head hits / hits, AWP left out              5  -> 40 %
  Counter-strafing          15   first rifle bullets fired standing under
                                 34 % of top speed                           40 -> 95 %
  Spray accuracy            15   hits / bullets in rifle sprays of 3+
                                 with an enemy spotted                       10 -> 40 %
  Crosshair placement       20   median degrees off the enemy when spotted   8 -> 1 deg
  Time to damage            15   median ms from spotted to damage (< 1 s)    650 -> 150 ms
  (raw accuracy of all shots is not used)

Positioning (round-by-round win-probability swings, see matchstats.win_prob)
  Kills           35   win % your kills added, per round                  2  -> 16
  Damage          30   win % of kills, shared out by damage dealt, /round 2  -> 16
  Traded deaths   20   win % your deaths cost, minus what a trade won back,
                       per round (less is better)                         -12 -> -2
  Flash assists   15   win % of kills you flashed for, per round          0  -> 1.5

No GUI code in here.
"""

CATEGORIES = [("utility", "Utility"), ("aim", "Aim"), ("positioning", "Positioning")]

MIN_SHOTS = 10       # fewer spotted shots than this: accuracy is left out
MIN_HITS = 5
MIN_CS = 5
MIN_SPRAY = 9
MIN_FIGHTS = 3


def _line(value, zero, full):
    """0-100 on a straight line from zero to full (works for either direction)."""
    if value is None:
        return None
    t = (value - zero) / (full - zero)
    return max(0.0, min(100.0, 100.0 * t))


def _ratio(a, b, need=1):
    try:
        return 100.0 * a / b if b and b >= need else None
    except TypeError:
        return None


def _num(p, key, default=0):
    v = p.get(key)
    return default if v is None else v


def _combine(parts):
    have = [(pt["score"], pt["weight"]) for pt in parts if pt["score"] is not None]
    total = sum(w for _s, w in have)
    if not total:
        return None
    return int(round(sum(s * w for s, w in have) / total))


def _part(label, value, text, zero, full, weight):
    score = _line(value, zero, full)
    return {"label": label, "value": text if value is not None else "-",
            "score": None if score is None else int(round(score)), "weight": weight}


def has_data(p):
    """True when the player dict holds the version 4 numbers the ratings need."""
    return isinstance(p, dict) and "spot_shots" in p and "pos_kill" in p


def utility(p):
    rounds = _num(p, "rounds") or 0
    if not rounds:
        return {"score": None, "parts": []}
    th = p.get("thrown") or {}
    flashes, smokes = _num(th, "flash"), _num(th, "smoke")
    he, molly = _num(th, "he"), _num(th, "molly")
    total = flashes + smokes + he + molly
    none = total == 0  # threw nothing at all: the "what it did" parts score 0

    def eff(have, value):
        if none:
            return 0.0
        return value if have else None

    wasted = _num(p, "flash_wasted") + _num(p, "he_wasted") + _num(p, "molly_wasted") + \
        _num(p, "smoke_wasted")
    useful = 100.0 * (total - wasted) / total if total else None
    flashed = _num(p, "flashed") / rounds
    fa = _num(p, "flash_assists") / rounds
    nade_dmg = (_num(p, "he_dmg") + _num(p, "molly_dmg")) / rounds
    per_smoke = _num(p, "smoke_enemies") / smokes if smokes else None
    unused = _num(p, "unused") / rounds
    parts = [
        _part("Grenades thrown", total / rounds, f"{total / rounds:.1f} / round", 0.3, 1.5, 25),
        _part("Enemies flashed", eff(flashes, flashed), f"{flashed:.2f} / round", 0, 0.8, 15),
        _part("Flash assists", eff(flashes, fa), f"{_num(p, 'flash_assists')} total", 0, 0.12, 8),
        _part("Grenade damage", eff(he + molly, nade_dmg), f"{nade_dmg:.1f} / round", 0, 10, 14),
        _part("Smoke blocks", eff(smokes, per_smoke),
              f"{per_smoke:.1f} / smoke" if per_smoke is not None else "-", 0.3, 3, 8),
        _part("Useful grenades", eff(total, useful),
              f"{useful:.0f}%" if useful is not None else "-", 30, 85, 10),
        _part("Unused at death", unused, f"{_num(p, 'unused')} grenades", 0.6, 0, 20),
    ]
    return {"score": _combine(parts), "parts": parts}


def aim(p):
    spot = _ratio(_num(p, "spot_hits"), _num(p, "spot_shots"), MIN_SHOTS)
    head = _ratio(_num(p, "head_noawp"), _num(p, "hits_noawp"), MIN_HITS)
    cs = _ratio(_num(p, "cs_good"), _num(p, "cs_shots"), MIN_CS)
    spray = _ratio(_num(p, "spray_hits"), _num(p, "spray_shots"), MIN_SPRAY)
    pre = p.get("preaim") if _num(p, "fights") >= MIN_FIGHTS else None
    ttd = p.get("ttd_fast") if _num(p, "ttd_fights") >= MIN_FIGHTS else None

    def pct(v):
        return f"{v:.0f}%" if v is not None else "-"

    parts = [
        _part("Accuracy (enemy spotted)", spot, pct(spot), 15, 50, 20),
        _part("Head accuracy", head, pct(head), 5, 40, 15),
        _part("Counter-strafing", cs, pct(cs), 40, 95, 15),
        _part("Spray accuracy", spray, pct(spray), 10, 40, 15),
        _part("Crosshair placement", pre, f"{pre:.1f}°" if pre is not None else "-", 8, 1, 20),
        _part("Time to damage", ttd, f"{ttd:.0f} ms" if ttd is not None else "-", 650, 150, 15),
    ]
    return {"score": _combine(parts), "parts": parts}


def positioning(p):
    rounds = _num(p, "rounds") or 0
    if not rounds:
        return {"score": None, "parts": []}
    kill = _num(p, "pos_kill") / rounds
    dmg = _num(p, "pos_dmg") / rounds
    death = _num(p, "pos_death") / rounds
    th = p.get("thrown") or {}
    flash = _num(p, "pos_flash") / rounds if _num(th, "flash") else None
    parts = [
        _part("Kills", kill, f"+{kill:.1f}% / round", 2, 16, 35),
        _part("Damage", dmg, f"+{dmg:.1f}% / round", 2, 16, 30),
        _part("Traded deaths", death, f"{death:.1f}% / round", -12, -2, 20),
        _part("Flash assists", flash, f"+{flash:.1f}% / round" if flash is not None else "-",
              0, 1.5, 15),
    ]
    return {"score": _combine(parts), "parts": parts}


def compute(p):
    """All three ratings for one player of one match (a player dict from stats.json)."""
    if not has_data(p):
        none = {"score": None, "parts": []}
        return {"utility": dict(none), "aim": dict(none), "positioning": dict(none)}
    return {"utility": utility(p), "aim": aim(p), "positioning": positioning(p)}


def scores(p):
    r = compute(p)
    return {k: r[k]["score"] for k, _t in CATEGORIES}


def average(items):
    """items: [(scores dict, rounds)]. Rounds-weighted average of each rating (None if none)."""
    out = {}
    for key, _t in CATEGORIES:
        have = [(s.get(key), max(1, r or 0)) for s, r in items if s and s.get(key) is not None]
        w = sum(r for _v, r in have)
        out[key] = int(round(sum(v * r for v, r in have) / w)) if w else None
    return out

