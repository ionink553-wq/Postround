"""
profiles.py - public Steam profile facts for the players in a match (for the Unusual stats view).

Uses the user's own Steam Web API key (the one in Settings > Match import). Without a key
nothing is fetched and the match page just leaves the profile part out.

  configure(data_dir, key_fn)   where to keep the cache, and how to read the key
  get(steamids)                 {steamid: profile} from the cache; starts a background fetch
                                for players missing or older than REFRESH_HOURS
  state()                       "no_key", "loading", "ok" or an error message
  busy()                        True while a fetch runs

A profile: name, created (unix time, None when the profile hides it), public (bool),
level, cs2_hours (None when hidden), vac_bans, game_bans, days_since_ban, community_ban,
fetched (unix time).

Steam calls (all official Web API, https://api.steampowered.com):
  ISteamUser/GetPlayerSummaries/v2   up to 100 players at once: name, created, visibility
  ISteamUser/GetPlayerBans/v1        up to 100 players at once: VAC / game bans
  IPlayerService/GetSteamLevel/v1    one player each
  IPlayerService/GetOwnedGames/v1    one player each, only CS2 (app 730): hours played
"""

import json
import os
import threading
import time
import urllib.error
import urllib.parse

from cs2overlay.steam import matchhistory

API = "https://api.steampowered.com"
CACHE_FILE = "steam_profiles.json"
REFRESH_HOURS = 12
CS2_APP = 730

_DATA_DIR = None
_KEY_FN = None
_LOCK = threading.Lock()
_STATE = {"state": "no_key", "job": None}
_CACHE = None


def configure(data_dir, key_fn):
    """key_fn() returns the Steam Web API key ('' when none is saved)."""
    global _DATA_DIR, _KEY_FN, _CACHE
    _DATA_DIR, _KEY_FN, _CACHE = data_dir, key_fn, None


def is_steamid(sid):
    s = str(sid or "")
    return len(s) == 17 and s.isdigit() and s.startswith("7656")


def _key():
    try:
        return (_KEY_FN() or "").strip() if _KEY_FN else ""
    except Exception:
        return ""


def _path():
    return os.path.join(_DATA_DIR, CACHE_FILE) if _DATA_DIR else None


def _load():
    global _CACHE
    if _CACHE is None:
        _CACHE = {}
        path = _path()
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    _CACHE = data
            except (OSError, ValueError):
                pass
    return _CACHE


def _save():
    path = _path()
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_CACHE, f)
        os.replace(tmp, path)
    except OSError as exc:
        print(f"could not save Steam profiles: {exc}")


def state():
    if not _key():
        return "no_key"
    return _STATE["state"]


def busy():
    job = _STATE["job"]
    return job is not None and job.is_alive()


def get(steamids):
    """Cached profiles for these players. Fetches missing or old ones in the background."""
    ids = [s for s in dict.fromkeys(steamids) if is_steamid(s)]
    with _LOCK:
        cache = _load()
        now = time.time()
        stale = [s for s in ids
                 if now - float((cache.get(s) or {}).get("fetched") or 0) > REFRESH_HOURS * 3600]
        out = {s: cache[s] for s in ids if s in cache}
        key = _key()
        if stale and key and not busy() and _STATE.get("failed") != (key, frozenset(stale)):
            _STATE["state"] = "loading"
            job = threading.Thread(target=_fetch_all, args=(key, stale), daemon=True)
            _STATE["job"] = job
            job.start()
    return out


def _call(path, params):
    query = urllib.parse.urlencode(params)
    with matchhistory._http_get(f"{API}/{path}?{query}", timeout=15,
                                accept="application/json") as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def fetch(key, steamids):
    """{steamid: profile} straight from Steam (no cache). Raises on a bad key or no network."""
    out = {s: {"fetched": time.time(), "name": "", "created": None, "public": False,
               "level": None, "cs2_hours": None, "vac_bans": 0, "game_bans": 0,
               "days_since_ban": None, "community_ban": False} for s in steamids}
    for i in range(0, len(steamids), 100):
        chunk = ",".join(steamids[i:i + 100])
        data = _call("ISteamUser/GetPlayerSummaries/v2/", {"key": key, "steamids": chunk})
        for pl in (data.get("response") or {}).get("players") or []:
            p = out.get(str(pl.get("steamid")))
            if p is None:
                continue
            p["name"] = pl.get("personaname") or ""
            p["public"] = int(pl.get("communityvisibilitystate") or 0) == 3
            p["created"] = int(pl["timecreated"]) if pl.get("timecreated") else None
        data = _call("ISteamUser/GetPlayerBans/v1/", {"key": key, "steamids": chunk})
        for pl in data.get("players") or []:
            p = out.get(str(pl.get("SteamId")))
            if p is None:
                continue
            p["vac_bans"] = int(pl.get("NumberOfVACBans") or 0)
            p["game_bans"] = int(pl.get("NumberOfGameBans") or 0)
            p["community_ban"] = bool(pl.get("CommunityBanned"))
            if p["vac_bans"] or p["game_bans"]:
                p["days_since_ban"] = int(pl.get("DaysSinceLastBan") or 0)
    for sid, p in out.items():
        try:
            data = _call("IPlayerService/GetSteamLevel/v1/", {"key": key, "steamid": sid})
            lvl = (data.get("response") or {}).get("player_level")
            p["level"] = int(lvl) if lvl is not None else None
        except (urllib.error.URLError, OSError, ValueError):
            pass
        try:
            data = _call("IPlayerService/GetOwnedGames/v1/",
                         {"key": key, "steamid": sid, "include_played_free_games": 1,
                          "appids_filter[0]": CS2_APP})
            games = (data.get("response") or {}).get("games") or []
            mins = next((g.get("playtime_forever") for g in games
                         if int(g.get("appid") or 0) == CS2_APP), None)
            p["cs2_hours"] = round(int(mins) / 60) if mins is not None else None
        except (urllib.error.URLError, OSError, ValueError):
            pass
    return out


def _fetch_all(key, steamids):
    try:
        found = fetch(key, steamids)
    except urllib.error.HTTPError as exc:
        _STATE["state"] = ("Steam refused the Web API key (check it in Settings)"
                           if exc.code in (401, 403) else f"Steam answered {exc.code}")
        _STATE["failed"] = (key, frozenset(steamids))
        return
    except (urllib.error.URLError, OSError, ValueError) as exc:
        _STATE["state"] = f"couldn't reach Steam ({exc})"
        _STATE["failed"] = (key, frozenset(steamids))
        return
    with _LOCK:
        _load().update(found)
        _save()
        _STATE["state"] = "ok"
        _STATE.pop("failed", None)
