"""
parse_demo.py - Step 1 of the CS2 demo overlay.

Parses a CS2 .dem file and writes these files next to --out:
  ticks.csv       one row per player per tick: tick, steamid, name, speed, weapon
  shots.json      every bullet-weapon shot: tick, shooter, weapon, speed, hit (True/False)
  rounds.json     round_start / freeze_end / round_end ticks, for GSI -> tick syncing later
  hurts.json      every time a player took damage: tick, victim, damage, weapon (getting hit
                  slows a player down, so the overlay marks it on the speed line)
  keys_v2.json    which movement keys each player held (W A S D, Shift, Ctrl, Space), saved
                  only when they change, for the key overlay
  match.json      final score, rounds and each player's K / D / A (for the Demos page cards)
  speed_hist.json for each weapon, how many ticks players spent at each ground speed
                  (1 u/s steps). Added up over many demos this gives the weapons' true
                  running speeds. Only grounded, alive players are counted.

Usage:
  pip install demoparser2 pandas
  py -3.12 -m cs2overlay.parsing.parse_demo my_match.dem --out out/
  (from the project's top folder; the app runs this for you)

A shot counts as a "hit" if a player_hurt event from the same attacker with the
same weapon, against an enemy, lands on the shot tick or within --window ticks after.
"""

import argparse
import json
import os
import re
import sys
from collections import Counter

import numpy as np
import pandas as pd
from demoparser2 import DemoParser

from cs2overlay.parsing import matchinfo
from cs2overlay.stats import matchstats
# Weapons that fire a weapon_fire event but are not bullet shots.
NON_BULLET = {
    "knife", "knife_t", "knife_ct", "bayonet",
    "hegrenade", "flashbang", "smokegrenade", "molotov", "incgrenade",
    "decoy", "inferno", "taser", "c4", "planted_c4",
}


def norm_weapon(name):
    """weapon_ak47 -> ak47 so fire events and hurt events compare equal."""
    if not isinstance(name, str):
        return ""
    name = name.replace("weapon_", "").lower()
    # Skinned knives show up as knife_karambit, knife_falchion, bayonet, etc.
    if "knife" in name or "bayonet" in name:
        return "knife"
    return name


# Per-tick weapon names come back as display names ("AK-47", "Glock-18").
# Map them to the internal names used by weapon_fire events and the threshold table.
DISPLAY_ALIASES = {
    "m4a1s": "m4a1_silencer", "m4a4": "m4a1", "glock18": "glock",
    "deserteagle": "deagle", "usps": "usp_silencer", "p2000": "hkp2000",
    "dualberettas": "elite", "ppbizon": "bizon", "cz75auto": "cz75a",
    "r8revolver": "revolver", "sg553": "sg556",
    "incendiarygrenade": "incgrenade", "zeusx27": "taser", "c4explosive": "c4",
    "decoygrenade": "decoy",
}


def tick_weapon(name):
    if not isinstance(name, str):
        return ""
    s = name.replace("weapon_", "").lower()
    if "knife" in s or "bayonet" in s or "karambit" in s:
        return "knife"
    if "_" in s:  # already an internal name like m4a1_silencer
        return s
    compact = re.sub(r"[\s\-]", "", s)
    return DISPLAY_ALIASES.get(compact, compact)


def match_key(w):
    """Fire events and hurt events name the silenced M4/USP differently; compare them by one key."""
    return {"m4a1_silencer": "m4a1", "usp_silencer": "hkp2000"}.get(w, w)


def pick(df, *candidates):
    """Return the first column name that exists (demoparser2 naming varies by version)."""
    for c in candidates:
        if c in df.columns:
            return c
    raise KeyError(f"None of {candidates} found. Columns available: {list(df.columns)}")


def parse_player_ticks(parser):
    props = ["velocity_X", "velocity_Y", "active_weapon_name", "team_num", "health"]
    try:
        df = parser.parse_ticks(props + ["velocity_Z"])
    except Exception as exc:
        print(f"warning: vertical speed is unavailable ({exc}); measured running speeds "
              f"may include air strafing", file=sys.stderr)
        df = parser.parse_ticks(props)

    sid = pick(df, "steamid")
    df["speed"] = (df["velocity_X"] ** 2 + df["velocity_Y"] ** 2) ** 0.5
    if "velocity_Z" in df.columns:
        # standing or running on flat ground: no vertical movement at all
        df["grounded"] = df["velocity_Z"].abs() < 0.5
    df["weapon"] = df["active_weapon_name"].map(tick_weapon)
    df = df.rename(columns={sid: "steamid"})
    df["steamid"] = df["steamid"].astype(str)
    return df


SPEED_BINS = 300  # 1 u/s wide bins from 0 to 299; anything faster counts in the last bin


def speed_histograms(df):
    """{weapon: {"counts": [...], "ticks": n}} of horizontal speed while alive and on the ground.
    Returns (histograms, ground_filter_was_used)."""
    use = df[df["weapon"] != ""]
    if "health" in use.columns:
        use = use[use["health"] > 0]
    ground = "grounded" in use.columns
    if ground:
        use = use[use["grounded"]]
    bins = np.rint(use["speed"].to_numpy(dtype=float)).clip(0, SPEED_BINS - 1).astype(int)
    out = {}
    for weapon, idx in use.reset_index(drop=True).groupby("weapon").indices.items():
        counts = np.bincount(bins[idx], minlength=SPEED_BINS)
        out[weapon] = {"counts": counts.tolist(), "ticks": int(counts.sum())}
    return out, ground


CORE_ROUND_EVENTS = ("round_start", "round_freeze_end", "round_end")
OPTIONAL_ROUND_EVENTS = ("bomb_planted", "bomb_defused", "bomb_exploded")


def detect_tickrate(parser, default=64.0):
    try:
        h = parser.parse_header()
        ticks = float(h.get("playback_ticks"))
        secs = float(h.get("playback_time"))
        if ticks > 0 and secs > 0:
            rate = ticks / secs
            if abs(rate - 64) < 4:
                return 64.0
            if abs(rate - 128) < 8:
                return 128.0
            return round(rate, 2)
    except Exception as exc:
        print(f"warning: could not read tick rate from header ({exc}); assuming {default}",
              file=sys.stderr)
    return default


def parse_rounds(parser):
    out = {}
    for ev in CORE_ROUND_EVENTS + OPTIONAL_ROUND_EVENTS:
        try:
            e = parser.parse_event(ev)
            out[ev] = [int(t) for t in e["tick"].tolist()]
        except Exception as exc:  # event missing in this demo
            if ev in CORE_ROUND_EVENTS:
                print(f"warning: could not read {ev}: {exc}", file=sys.stderr)
            out[ev] = []
    out["tickrate"] = detect_tickrate(parser)
    return out


def build_shots(parser, ticks_df, window):
    fires = parser.parse_event("weapon_fire")
    hurts = parser.parse_event("player_hurt", player=["team_num"], other=[])

    f_sid = pick(fires, "user_steamid")
    h_att = pick(hurts, "attacker_steamid")
    h_vic = pick(hurts, "user_steamid")

    fires = fires.copy()
    fires["shooter"] = fires[f_sid].astype(str)
    fires["weapon_n"] = fires["weapon"].map(norm_weapon)
    fires = fires[~fires["weapon_n"].isin(NON_BULLET)].reset_index(drop=True)
    fires["key"] = fires["weapon_n"].map(match_key)
    fires["hit"] = False

    # Team lookup so we can ignore team damage and self damage.
    team_at = (
        ticks_df[["tick", "steamid", "team_num"]]
        .drop_duplicates(["tick", "steamid"])
        .set_index(["tick", "steamid"])["team_num"]
    )

    hurts = hurts.copy()
    hurts["attacker"] = hurts[h_att].astype(str)
    hurts["victim"] = hurts[h_vic].astype(str)
    hurts["weapon_n"] = hurts["weapon"].map(norm_weapon)
    hurts = hurts[~hurts["weapon_n"].isin(NON_BULLET)]
    hurts["key"] = hurts["weapon_n"].map(match_key)

    # Index fires by (shooter, weapon) for quick lookup.
    fire_groups = {k: g for k, g in fires.groupby(["shooter", "key"])}

    diag = {"hurts": 0, "no_fire_group": Counter(), "delta": Counter(), "no_fire_near": 0}

    for _, h in hurts.iterrows():
        if h["attacker"] in ("", "0", "nan", "None") or h["attacker"] == h["victim"]:
            continue
        t = int(h["tick"])
        try:
            if team_at.loc[(t, h["attacker"])] == team_at.loc[(t, h["victim"])]:
                continue  # team damage is not an accurate shot
        except KeyError:
            pass  # team unknown at that tick; keep the hit

        g = fire_groups.get((h["attacker"], h["key"]))
        diag["hurts"] += 1
        if g is None:
            diag["no_fire_group"][h["key"]] += 1
            continue
        near = g[(g["tick"] >= t - 16) & (g["tick"] <= t + 16)]
        if len(near):
            closest = (near["tick"] - t).abs().idxmin()
            diag["delta"][int(near.loc[closest, "tick"]) - t] += 1
        else:
            diag["no_fire_near"] += 1
        cand = g[(g["tick"] <= t) & (g["tick"] >= t - window)]
        if len(cand):
            fires.loc[cand.index[-1], "hit"] = True  # most recent matching shot

    print("--- diagnostics ---")
    print("enemy bullet hurt events checked:", diag["hurts"])
    print("hurts with no fire event of that weapon at all:", dict(diag["no_fire_group"]))
    print("hurts with no matching fire within +-16 ticks:", diag["no_fire_near"])
    print("closest fire tick minus hurt tick (negative = fire came first):",
          dict(sorted(diag["delta"].items())))
    print("--- end diagnostics ---")

    # Attach shooter speed at the moment of the shot.
    spd = ticks_df[["tick", "steamid", "speed", "name"]].drop_duplicates(["tick", "steamid"])
    fires = fires.merge(
        spd, left_on=["tick", "shooter"], right_on=["tick", "steamid"], how="left"
    )
    return fires


HURTS_FILE = "hurts.json"


def build_hurts(parser):
    """[{tick, steamid (who was hit), attacker, dmg, weapon}] for every player_hurt event."""
    hurts = parser.parse_event("player_hurt")
    if hurts is None or len(hurts) == 0:
        return []
    vic = pick(hurts, "user_steamid")
    att = pick(hurts, "attacker_steamid") if "attacker_steamid" in hurts.columns else None
    dmg = next((c for c in ("dmg_health", "dmg") if c in hurts.columns), None)
    out = []
    for _, h in hurts.iterrows():
        sid = str(h[vic])
        if sid in ("", "0", "nan", "None"):
            continue
        out.append({
            "tick": int(h["tick"]),
            "steamid": sid,
            "attacker": "" if att is None else str(h[att]),
            "dmg": 0 if dmg is None or pd.isna(h[dmg]) else int(h[dmg]),
            "weapon": norm_weapon(h.get("weapon")),
        })
    return out


def write_hurts(parser, out_dir):
    with open(os.path.join(out_dir, HURTS_FILE), "w") as f:
        json.dump(build_hurts(parser), f)


KEYS_FILE = "keys_v2.json"  # v2: walking also comes from the player's walking state
KEY_BITS = {"W": 1, "A": 2, "S": 4, "D": 8, "SHIFT": 16, "CTRL": 32, "SPACE": 64}
# the parser's names for those keys, and the same keys as bits of the raw "buttons" mask
KEY_PROPS = (("FORWARD", "W"), ("LEFT", "A"), ("BACK", "S"), ("RIGHT", "D"), ("WALK", "SHIFT"),
             ("DUCK", "CTRL"), ("JUMP", "SPACE"))
BUTTON_MASK = (("W", 1 << 3), ("S", 1 << 4), ("A", 1 << 9), ("D", 1 << 10),
               ("SHIFT", 1 << 16), ("CTRL", 1 << 2), ("SPACE", 1 << 1))


def build_keys(parser):
    """{steamid: [[tick, mask], ...]} with a row each time the player's held keys change.
    mask bits: KEY_BITS."""
    df, how = None, ""
    attempts = (([p for p, _ in KEY_PROPS] + ["is_walking"], "named"),
                ([p for p, _ in KEY_PROPS], "named"),
                (["buttons", "is_walking"], "mask"), (["buttons"], "mask"))
    for props, how in attempts:
        try:
            df = parser.parse_ticks(props)
            break
        except Exception:
            df = None
    if df is None:
        return {}
    if df is None or len(df) == 0:
        return {}
    mask = np.zeros(len(df), dtype=np.int64)
    if how == "named":
        for prop, key in KEY_PROPS:
            if prop in df.columns:
                mask |= df[prop].fillna(False).astype(bool).to_numpy() * KEY_BITS[key]
    else:
        raw = df["buttons"].fillna(0).astype(np.int64).to_numpy()
        for key, bit in BUTTON_MASK:
            mask |= ((raw & bit) != 0) * KEY_BITS[key]
    if "is_walking" in df.columns:  # the walk button is not always in the demo; this state is
        mask |= df["is_walking"].fillna(False).astype(bool).to_numpy() * KEY_BITS["SHIFT"]
    df = pd.DataFrame({"tick": df["tick"].astype(int).to_numpy(),
                       "steamid": df["steamid"].astype(str).to_numpy(), "mask": mask})
    out = {}
    for sid, g in df.sort_values("tick").groupby("steamid"):
        if sid in ("", "0", "nan", "None"):
            continue
        m = g["mask"].to_numpy()
        change = np.ones(len(m), dtype=bool)
        change[1:] = m[1:] != m[:-1]
        out[sid] = [[int(t), int(v)] for t, v in zip(g["tick"].to_numpy()[change], m[change])]
    return out


def write_keys(parser, out_dir):
    with open(os.path.join(out_dir, KEYS_FILE), "w") as f:
        json.dump(build_keys(parser), f)


def keys_for_demo(demo, out_dir):
    """Adds the keys file to a demo read before it existed (one quick pass over the demo)."""
    write_keys(DemoParser(demo), out_dir)


# files added after the first version, and how to add them to demos read before
EXTRA_FILES = ((HURTS_FILE, "hurts_for_demo"), (KEYS_FILE, "keys_for_demo"),
               (matchstats.STATS_FILE, "stats_for_demo"))


def stats_for_demo(demo, out_dir):
    """Adds stats.json (the match page's numbers) to a demo read before it existed."""
    matchstats.stats_for_demo(demo, out_dir)


def hurts_for_demo(demo, out_dir):
    """Adds hurts.json to a demo read before it existed (one quick pass over the demo)."""
    write_hurts(DemoParser(demo), out_dir)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("demo")
    ap.add_argument("--out", default="out")
    ap.add_argument("--window", type=int, default=2,
                    help="ticks after a shot in which a hurt event still counts as that shot's hit")
    args = ap.parse_args(argv)

    os.makedirs(args.out, exist_ok=True)
    parser = DemoParser(args.demo)

    print("Parsing per-tick player data...")
    ticks = parse_player_ticks(parser)

    hist, ground = speed_histograms(ticks)
    with open(os.path.join(args.out, "speed_hist.json"), "w") as f:
        json.dump({"version": 1, "bins": SPEED_BINS, "ground_filter": ground,
                   "weapons": hist}, f)
    print(f"Movement speed data: {len(hist)} weapons"
          f"{'' if ground else ' (no ground state, so air strafing is included)'}")

    print("Parsing rounds...")
    rounds = parse_rounds(parser)
    print("Tick rate:", rounds["tickrate"])

    print("Matching shots to hits...")
    shots = build_shots(parser, ticks, args.window)

    ticks[["tick", "steamid", "name", "speed", "weapon"]].round({"speed": 1}).to_csv(
        os.path.join(args.out, "ticks.csv"), index=False
    )

    shots_out = [
        {
            "tick": int(r["tick"]),
            "steamid": r["shooter"],
            "name": r.get("name"),
            "weapon": r["weapon_n"],
            "speed": None if pd.isna(r["speed"]) else round(float(r["speed"]), 1),
            "hit": bool(r["hit"]),
        }
        for _, r in shots.iterrows()
    ]
    with open(os.path.join(args.out, "shots.json"), "w") as f:
        json.dump(shots_out, f)
    with open(os.path.join(args.out, "rounds.json"), "w") as f:
        json.dump(rounds, f)

    try:  # when players took damage, for the overlay
        write_hurts(parser, args.out)
    except Exception as exc:
        print(f"warning: could not read damage taken ({exc})", file=sys.stderr)

    try:  # held keys, for the key overlay
        write_keys(parser, args.out)
    except Exception as exc:
        print(f"warning: could not read the held keys ({exc})", file=sys.stderr)

    try:  # the match result for the Demos page; never let it stop the rest from working
        info = matchinfo.summarize(parser, ticks)
        matchinfo.write(args.out, info)
    except Exception as exc:
        info = None
        print(f"warning: could not read the match result ({exc})", file=sys.stderr)

    try:  # the full breakdown for the match page
        matchstats.write(args.out, matchstats.build(parser, info))
    except Exception as exc:
        print(f"warning: could not work out the match stats ({exc})", file=sys.stderr)

    total = len(shots_out)
    hits = sum(s["hit"] for s in shots_out)
    print(f"Done. {total} shots, {hits} hits ({hits / total:.1%})" if total else "Done. No shots found.")
    print("Weapons seen:", sorted({s["weapon"] for s in shots_out}))
    print(f"Output written to {args.out}/")


if __name__ == "__main__":
    main()
