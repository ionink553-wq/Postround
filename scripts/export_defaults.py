"""
export_defaults.py - turns the demos you have read into the data that ships with the app.

Run it on your own PC after you have read plenty of demos:

    py -3.12 scripts\\export_defaults.py      (from the project's top folder)

It writes a "defaults" folder in the assets folder with two small files:

    speed_hist.json   how long players spent at each running speed with each weapon
    gun_stats.json    shots / hits per weapon (still and moving), added up over all players

Both hold only totals per weapon: no player names, no Steam IDs, no demo names.
The installer build (build_app.bat) puts this folder inside the app. The installed app adds
these numbers to whatever the user's own demos measure.

Options:  --cache FOLDER   where your read demos are (default: the app's cache folder)
          --out FOLDER     where to write (default: assets\\defaults)
"""

import argparse
import json
import os
import sys
import time

import numpy as np

# let "py scripts\export_defaults.py" find the cs2overlay package in the top folder
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cs2overlay.stats import gundata  # noqa: E402
from cs2overlay import paths  # noqa: E402
from cs2overlay.stats import speeddata  # noqa: E402
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default=paths.cache_dir())
    ap.add_argument("--out", default=paths.defaults_dir())
    args = ap.parse_args(argv)

    dirs = speeddata.processed_dirs(args.cache)
    if not dirs:
        raise SystemExit(f"No read demos found in {args.cache}. Read some demos in the app first.")
    os.makedirs(args.out, exist_ok=True)

    weapons, meta = speeddata.pool(dirs)
    hist = {"version": 1, "bins": speeddata_bins(weapons), "ground_filter": meta["ground_filter"],
            "weapons": {w: {"counts": c.tolist(), "ticks": int(c.sum())}
                        for w, c in sorted(weapons.items())}}
    with open(os.path.join(args.out, "speed_hist.json"), "w", encoding="utf-8") as f:
        json.dump(hist, f)

    rows, gmeta = gundata.aggregate(dirs, shipped=False)
    stats = {"version": 1, "made": time.strftime("%Y-%m-%d"), "demos": gmeta["demos"],
             "weapons": {r["weapon"]: {
                 "shots": r["shots"], "hits": r["hits"],
                 "still_shots": r["still_shots"], "still_hits": r["still_hits"],
                 "moving_shots": r["moving_shots"], "moving_hits": r["moving_hits"],
                 "demos": r["demos"]} for r in rows if r["shots"]}}
    with open(os.path.join(args.out, "gun_stats.json"), "w", encoding="utf-8") as f:
        json.dump(stats, f)

    ticks = sum(int(c.sum()) for c in weapons.values())
    print(f"Read {meta['demos']} demo(s): {len(weapons)} weapons with speed data "
          f"({ticks} ticks), {gmeta['shots']} shots on {len(stats['weapons'])} weapons.")
    if meta["demos_without_data"]:
        print(f"Note: {meta['demos_without_data']} demo(s) were read before speed data was "
              f"recorded; re-read them in the app to include them.")
    print(f"Wrote {args.out}")


def speeddata_bins(weapons):
    return max((len(c) for c in weapons.values()), default=300)


if __name__ == "__main__":
    main()
