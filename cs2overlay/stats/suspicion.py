"""
suspicion.py - the "Unusual stats" view: which numbers in one match are far outside what is
normal, plus what a player's public Steam profile says. Formulas only, no GUI code.

  judge(p, lobby, profile=None, match_time=None)
      p        one player's stats.json dict (matchstats VERSION 5)
      lobby    every player's dict in the same match (some checks compare against them)
      profile  steam/profiles.py profile, or None
      match_time  unix time the match was played (to tell a ban that came after it)
  -> {"score": 0-100, "level": 0 / 1 / 2, "label": text, "checks": [check], "profile": {...},
      "flag": bool (highlight on the scoreboard), "banned_after": bool}

A check: key, title, value (text), note (text), level (0 normal, 1 unusual, 2 very unusual),
enough (False when there were too few fights / shots to say anything).

This is NOT cheat detection. One match is a small sample, a strong player has unusual
numbers too, and the demo has no map walls. The page words it as "unusual stats" worth
watching in the demo, never as an accusation. Valve's real Trust Factor is secret; the
profile part here is our own rough estimate from public facts.
"""

import time

# points a check adds to the 0-100 score: (unusual, very unusual)
WEIGHT = {"light": (8, 18), "normal": (12, 26), "strong": (18, 40)}
SOME, MANY = 20, 45          # score from which the label says "a few" / "many"

DAY = 86400


def _lvl(value, unusual, very, higher=True):
    if value is None:
        return 0
    if higher:
        return 2 if value >= very else 1 if value >= unusual else 0
    return 2 if value <= very else 1 if value <= unusual else 0


def _median(values):
    values = sorted(values)
    if not values:
        return 0.0
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def _check(key, title, value, note, level, enough=True, weight="normal"):
    return {"key": key, "title": title, "value": value, "note": note,
            "level": level if enough else 0, "enough": enough, "weight": weight}


def demo_checks(p, lobby):
    rounds = max(1, int(p.get("rounds") or 1))
    out = []

    # reaction time: enemy seen -> first hit
    fights = int(p.get("ttd_fights") or 0)
    ttd = p.get("ttd_fast")
    fast = int(p.get("fast_reacts") or 0)
    share = fast / fights if fights else 0
    lv = max(_lvl(ttd, 160, 120, higher=False), _lvl(share, 0.5, 0.7))
    out.append(_check("reaction", "Reaction time",
                      f"{ttd} ms" if ttd is not None else "-",
                      f"median, enemy seen to first hit · {fast} of {fights} under 150 ms",
                      lv, fights >= 8))

    # head accuracy (no AWP) and headshot kills
    hits, head = int(p.get("hits_noawp") or 0), int(p.get("head_noawp") or 0)
    hacc = 100 * head / hits if hits else None
    k = int(p.get("k") or 0)
    hs = p.get("hs_pct")
    lv_acc = _lvl(hacc, 45, 60) if hits >= 25 else 0
    lv_hs = _lvl(hs, 75, 90) if k >= 15 else 0
    out.append(_check("headshots", "Head accuracy",
                      f"{hacc:.0f}%" if hacc is not None else "-",
                      f"of hits to the head (typical 20-30%) · {hs or 0}% headshot kills",
                      max(lv_acc, lv_hs), hits >= 25 or k >= 15))

    # accuracy while an enemy was in sight
    ss, sh = int(p.get("spot_shots") or 0), int(p.get("spot_hits") or 0)
    sacc = 100 * sh / ss if ss else None
    out.append(_check("accuracy", "Accuracy in fights",
                      f"{sacc:.0f}%" if sacc is not None else "-",
                      f"{sh} of {ss} bullets hit with an enemy in sight",
                      _lvl(sacc, 50, 62), ss >= 50))

    # crosshair already on the enemy when they showed up
    pre, pf = p.get("preaim"), int(p.get("fights") or 0)
    out.append(_check("preaim", "Crosshair placement",
                      f"{pre:.1f}°" if pre is not None else "-",
                      f"off target when the enemy showed up · {pf} fights",
                      _lvl(pre, 0.6, 0.3, higher=False), pf >= 10, "light"))

    # snaps onto the target
    sn, sc = int(p.get("snaps") or 0), int(p.get("snap_checked") or 0)
    sshare = sn / sc if sc else 0
    lv = 2 if sn >= 4 and sshare >= 0.25 else 1 if sn >= 2 and sshare >= 0.15 else 0
    out.append(_check("snaps", "Snaps onto enemies", str(sn),
                      f"of {sc} fights opened by a 30°+ jump in 2 ticks that stopped dead",
                      lv, sc >= 5, "strong"))

    # crosshair following enemies the player couldn't see, compared with the lobby
    secs = float(p.get("hidden_secs") or 0)
    per10 = secs * 10 / rounds
    others = [float(o.get("hidden_secs") or 0) * 10 / max(1, int(o.get("rounds") or 1))
              for o in lobby if o is not p]
    base = max(_median(others), 1.0)
    lv = 2 if per10 >= 25 and per10 >= 5 * base else \
        1 if per10 >= 12 and per10 >= 3 * base else 0
    out.append(_check("hidden", "Aim on hidden enemies", f"{secs:.0f}s",
                      f"crosshair followed enemies they couldn't see · lobby typical "
                      f"{base * rounds / 10:.0f}s", lv, rounds >= 5, "strong"))

    # kills through smoke / walls / while flashed
    sm, wl, bl = (int(p.get(x) or 0) for x in ("kills_smoke", "kills_wall", "kills_blind"))
    odd = sm + wl + bl
    oshare = odd / k if k else 0
    lv = 2 if odd >= 6 and oshare >= 0.45 else 1 if odd >= 4 and oshare >= 0.3 else 0
    out.append(_check("odd_kills", "Kills through smoke or walls", str(odd),
                      f"{sm} through smoke · {wl} through walls · {bl} while flashed", lv,
                      k >= 5, "light"))
    return out


def profile_part(profile, match_time=None):
    """{"level": 0 / 1 / 2 (0 = nothing odd), "label", "facts": [(title, value, tone, note)],
    "banned_after": bool} or None without a profile."""
    if not profile:
        return None
    now = time.time()
    facts, points = [], 0
    created = profile.get("created")
    if created:
        years = (now - created) / (365 * DAY)
        txt = f"{years:.1f} years" if years >= 1 else f"{(now - created) / DAY / 30:.0f} months"
        tone = "RED" if years < 0.25 else "AMBER" if years < 1 else None
        points += 2 if years < 0.25 else 1 if years < 1 else 0
        facts.append(("Account age", txt, tone, "since the Steam account was made"))
    else:
        facts.append(("Account age", "hidden", None, "the profile hides it"))
    level = profile.get("level")
    if level is not None:
        tone = "AMBER" if level < 5 else None
        points += 1 if level < 5 else 0
        facts.append(("Steam level", str(level), tone, "new or throwaway accounts are low"))
    hours = profile.get("cs2_hours")
    if hours is not None:
        tone = "AMBER" if hours < 100 else None
        points += 1 if hours < 100 else 0
        facts.append(("CS2 hours", f"{hours:,}", tone, "played on this account"))
    else:
        facts.append(("CS2 hours", "hidden", None, "the profile hides game time"))
    if not profile.get("public"):
        points += 1
    facts.append(("Profile", "public" if profile.get("public") else "private", None
                  if profile.get("public") else "AMBER", "Steam profile visibility"))
    vac, game = int(profile.get("vac_bans") or 0), int(profile.get("game_bans") or 0)
    banned_after = False
    if vac or game:
        days = profile.get("days_since_ban")
        if match_time and days is not None:
            banned_after = days <= (now - match_time) / DAY + 1  # the ban came after the match
        parts = [f"{vac} VAC" if vac else "", f"{game} game" if game else ""]
        when = "the last one came after this match" if banned_after else \
            f"last one {days} days ago" if days is not None else ""
        facts.append(("Bans", " + ".join(x for x in parts if x), "RED", when))
        points += 3
    else:
        facts.append(("Bans", "none", "GREEN", "no VAC or game bans"))
    lvl = 2 if points >= 3 else 1 if points >= 2 else 0
    label = ("Low trust" if lvl == 2 else "Some doubt" if lvl == 1 else "Looks normal")
    return {"level": lvl, "label": label, "facts": facts, "banned_after": banned_after}


def judge(p, lobby, profile=None, match_time=None):
    checks = demo_checks(p, lobby)
    score = 0
    for c in checks:
        if c["level"]:
            score += WEIGHT[c["weight"]][c["level"] - 1]
    score = min(100, score)
    level = 2 if score >= MANY else 1 if score >= SOME else 0
    label = ("Many unusual stats" if level == 2 else "A few unusual stats" if level == 1
             else "Nothing unusual")
    prof = profile_part(profile, match_time)
    banned_after = bool(prof and prof["banned_after"])
    flag = level == 2 or banned_after or (level == 1 and prof is not None and prof["level"] == 2)
    return {"score": score, "level": level, "label": label, "checks": checks,
            "profile": prof, "flag": flag, "banned_after": banned_after}
