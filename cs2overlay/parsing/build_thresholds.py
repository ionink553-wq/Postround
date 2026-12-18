"""
build_thresholds.py - Step 2 of the CS2 demo overlay.

Writes weapon_thresholds.json: for each weapon, its max run speed and the
"accurate speed" (the speed below which the weapon is at full accuracy).

IMPORTANT: the max speeds below are from memory of the CS:GO/CS2 weapon data
and the 0.34 factor is the classic rule of thumb. Neither has been verified
against current CS2 game files. This script prints your own demo's observed
top speeds next to the table so you can spot numbers that look off, and
everything is editable in the output JSON afterwards.

Usage (from the project's top folder; the app runs this for you):
  py -3.12 -m cs2overlay.parsing.build_thresholds --out out/
"""

import argparse
import json
import os

import pandas as pd

# Max run speed in units/second (unverified, see note above).
MAX_SPEED = {
    # rifles
    "ak47": 215, "m4a1": 225, "m4a1_silencer": 225, "famas": 220, "galilar": 215,
    "aug": 220, "sg556": 210,
    # snipers
    "awp": 200, "ssg08": 230, "scar20": 215, "g3sg1": 215,
    # pistols
    "glock": 240, "hkp2000": 240, "usp_silencer": 240, "p250": 240, "elite": 240,
    "fiveseven": 240, "tec9": 240, "cz75a": 240, "deagle": 230, "revolver": 220,
    # SMGs
    "mac10": 240, "mp9": 240, "mp7": 220, "mp5sd": 235, "ump45": 230, "p90": 230,
    "bizon": 240,
    # shotguns / machine guns
    "nova": 220, "xm1014": 215, "mag7": 225, "sawedoff": 210, "m249": 195, "negev": 150,
}

ACCURATE_FRACTION = 0.34  # classic rule of thumb; the main thing to tune


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="out")
    ap.add_argument("--fraction", type=float, default=ACCURATE_FRACTION)
    args = ap.parse_args(argv)

    result = {
        w: {"max_speed": v, "accurate_speed": round(v * args.fraction, 1)}
        for w, v in MAX_SPEED.items()
    }

    path = os.path.join(args.out, "weapon_thresholds.json")
    with open(path, "w") as f:
        json.dump(result, f, indent=2)
    print(f"Wrote {path}\n")

    ticks_path = os.path.join(args.out, "ticks.csv")
    if not os.path.exists(ticks_path):
        print("ticks.csv not found, skipping the sanity check.")
        return

    df = pd.read_csv(ticks_path, usecols=["speed", "weapon"])
    df = df[df["weapon"].isin(MAX_SPEED.keys())]
    obs = df.groupby("weapon")["speed"].quantile(0.99).round(1)

    print(f"{'weapon':<15}{'table max':>10}{'observed p99':>14}{'accurate <':>12}  note")
    for w, v in MAX_SPEED.items():
        if w not in obs.index:
            continue
        o = obs[w]
        note = "CHECK" if abs(o - v) / v > 0.10 else ""
        print(f"{w:<15}{v:>10}{o:>14}{result[w]['accurate_speed']:>12}  {note}")

    print("\nObserved p99 can run a little above the table because of jumping and")
    print("strafing. Only weapons marked CHECK differ by more than 10%.")


if __name__ == "__main__":
    main()
