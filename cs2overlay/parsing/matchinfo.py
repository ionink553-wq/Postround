"""
matchinfo.py - the match result of a demo, for the cards on the Demos page.

  summarize(parser)      final score, rounds, and each player's K / D / A, damage and headshots
  summarize_file(path)   the same for a .dem file (used for demos read before this existed)
  write / read           match.json in the demo's cache folder
  local_steam_ids()      the Steam accounts that have signed in on this PC (to know who "you" are)
  result_for(info, ids)  WIN / LOSS / TIE and your numbers, from your point of view
  hit_rate(out_dir, id)  share of your shots that hit an enemy (from shots.json)
  read_ranks(parser)     each player's Premier CS Rating or Competitive / Wingman rank
  add_ranks_file(path, info)  the same, added to a summary saved before ranks existed
  rank_label(kind, value)     18244 -> '18,244', 15 -> 'LE' (Legendary Eagle)

Ranks: Valve matchmaking demos keep each player's rank, the kind of rank, their win count and
the rank they would get for a win / loss / tie. At the end of the match a rank_update event
says what it really became. FACEIT and other third-party demos leave all of it at 0.

No GUI code in here.
"""

import json
import os
import re

MATCH_FILE = "match.json"
VERSION = 1

PLAYER_PROPS = ["team_num", "team_rounds_total", "kills_total", "deaths_total", "assists_total",
                "damage_total", "headshot_kills_total"]
MINIMAL_PROPS = ["team_num", "team_rounds_total"]

T, CT = 2, 3

RANK_PROPS = ["rank", "comp_rank_type", "comp_wins", "rank_if_win", "rank_if_loss"]
PREMIER, COMPETITIVE, WINGMAN = "premier", "competitive", "wingman"
RANK_TYPES = {11: PREMIER, 12: COMPETITIVE, 6: COMPETITIVE, 7: WINGMAN}
SKILL_GROUPS = [  # Competitive and Wingman ranks 1-18: (short, full name)
    ("S1", "Silver I"), ("S2", "Silver II"), ("S3", "Silver III"), ("S4", "Silver IV"),
    ("SE", "Silver Elite"), ("SEM", "Silver Elite Master"), ("GN1", "Gold Nova I"),
    ("GN2", "Gold Nova II"), ("GN3", "Gold Nova III"), ("GNM", "Gold Nova Master"),
    ("MG1", "Master Guardian I"), ("MG2", "Master Guardian II"),
    ("MGE", "Master Guardian Elite"), ("DMG", "Distinguished Master Guardian"),
    ("LE", "Legendary Eagle"), ("LEM", "Legendary Eagle Master"),
    ("SMFC", "Supreme Master First Class"), ("GE", "Global Elite"),
]


# ------------------------------------------------------------------ reading a demo
def _team_of(value):
    """round_end 'winner' can be 2 / 3, '2' / '3', 'T' / 'CT' depending on the parser version."""
    if value is None:
        return None
    s = str(value).strip().upper()
    if s in ("2", "T", "TERRORIST", "TERRORISTS"):
        return T
    if s in ("3", "CT", "COUNTER-TERRORIST", "COUNTER-TERRORISTS"):
        return CT
    return None


def _int(value, default=0):
    try:
        if value != value:  # NaN
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _round_ends(parser):
    """(ticks, winners) of every round_end event. Empty lists if there are none."""
    try:
        df = parser.parse_event("round_end")
    except Exception:
        return [], []
    if df is None or len(df) == 0 or "tick" not in df.columns:
        return [], []
    ticks = [int(t) for t in df["tick"].tolist()]
    winners = [_team_of(w) for w in df["winner"].tolist()] if "winner" in df.columns else []
    return ticks, winners


def _player_rows(parser, ticks):
    """parse_ticks at a few ticks, with the full stats if this parser knows them."""
    for props in (PLAYER_PROPS + RANK_PROPS, PLAYER_PROPS, MINIMAL_PROPS):
        try:
            df = parser.parse_ticks(props, ticks=sorted(set(int(t) for t in ticks)))
            if df is not None and len(df):
                return df
        except Exception:
            continue
    return None


def summarize(parser, ticks_df=None):
    """The match summary as a dict (see write()). ticks_df is parse_demo's per-tick table when it
    is at hand: it tells when each player was last seen, so a player who left early still gets
    their numbers."""
    header = {}
    try:
        header = parser.parse_header() or {}
    except Exception:
        pass
    end_ticks, winners = _round_ends(parser)

    probe = set()
    if ticks_df is not None and len(ticks_df):
        last = int(ticks_df["tick"].max())
        probe.add(last)
        probe.update(int(t) for t in ticks_df.groupby("steamid")["tick"].max().tolist())
    elif end_ticks:
        last = max(end_ticks)
        probe.update(last + d for d in (0, 1, 32, 64, 192, 640))  # missing ticks are skipped
    else:
        last = _int(header.get("playback_ticks"))
        probe.update(max(1, last - d) for d in (0, 64, 640))

    rows = _player_rows(parser, probe)
    players, score = {}, {}
    if rows is not None:
        rows = rows.sort_values("tick")
        latest_tick = int(rows["tick"].max())
        for _, r in rows.iterrows():  # sorted by tick, so each player ends on their latest row
            sid = str(r.get("steamid", ""))
            if sid in ("", "0", "nan", "None"):
                continue
            team = _int(r.get("team_num"))
            if team not in (T, CT):
                continue  # spectators / GOTV
            players[sid] = {
                "name": str(r.get("name") or ""),
                "team": team,
                "k": _int(r.get("kills_total")),
                "d": _int(r.get("deaths_total")),
                "a": _int(r.get("assists_total")),
                "dmg": _int(r.get("damage_total")),
                "hs": _int(r.get("headshot_kills_total")),
            }
        final = rows[rows["tick"] == latest_tick]
        for _, r in final.iterrows():
            team = _int(r.get("team_num"))
            if team in (T, CT):
                score[team] = max(score.get(team, 0), _int(r.get("team_rounds_total")))

    kind = _apply_ranks(players, read_ranks(parser, rows=rows))

    if sum(score.values()) == 0 and winners:  # fall back to counting round winners
        score = {T: winners.count(T), CT: winners.count(CT)}

    return {
        "version": VERSION,
        "map": str(header.get("map_name", "") or "").strip().lower(),
        "duration": round(float(header.get("playback_time") or 0), 1),
        "score": {str(T): score.get(T, 0), str(CT): score.get(CT, 0)},
        "rounds": score.get(T, 0) + score.get(CT, 0),
        "players": players,
        "ranked": kind,
        "ranks_read": True,
    }


# ------------------------------------------------------------------ ranks
def rank_kind(rank_type, value):
    """'premier' / 'competitive' / 'wingman' from m_iCompetitiveRankType (11 / 12 / 7), or
    from the number itself when the type is unknown (only Premier goes above 18)."""
    kind = RANK_TYPES.get(_int(rank_type))
    if kind:
        return kind
    value = _int(value)
    if value > len(SKILL_GROUPS):
        return PREMIER
    return COMPETITIVE if value > 0 else None


def rank_label(kind, value, full=False):
    """How a rank is written: Premier 18244 -> '18,244', Competitive 15 -> 'LE' (or
    'Legendary Eagle' with full=True). 0 -> 'Unranked'."""
    value = _int(value)
    if value <= 0:
        return "Unranked"
    if kind == PREMIER:
        return f"{value:,}"
    if 1 <= value <= len(SKILL_GROUPS):
        return SKILL_GROUPS[value - 1][1 if full else 0]
    return str(value)


def read_ranks(parser, rows=None):
    """{steamid: {'rank', 'rank_type', 'wins', 'if_win', 'if_loss', 'rank_after',
    'rank_change', 'wins_after'}}. Empty when the demo has no ranks (FACEIT, local games).
    rows is summarize's parse_ticks table when it already has the rank columns."""
    out = {}
    df = rows if rows is not None and "rank" in getattr(rows, "columns", []) else None
    if df is None:
        ends, _w = _round_ends(parser)
        if ends:  # a few round ends (ticks that don't exist are skipped by the parser)
            probe = {ends[0], ends[len(ends) // 2], ends[-1]}
        else:
            probe = {640, 6400, 32000, 64000, 128000}
        try:
            df = parser.parse_ticks(RANK_PROPS, ticks=sorted(probe))
        except Exception:
            df = None
    if df is not None and len(df):
        for _, r in df.sort_values("tick").iterrows():
            sid = str(r.get("steamid", ""))
            if sid in ("", "0", "nan", "None"):
                continue
            row = {"rank": _int(r.get("rank")), "rank_type": _int(r.get("comp_rank_type")),
                   "wins": _int(r.get("comp_wins")), "if_win": _int(r.get("rank_if_win")),
                   "if_loss": _int(r.get("rank_if_loss"))}
            old = out.get(sid)
            if old and row["rank"] == 0 and old["rank"]:
                continue  # a reconnect can show 0 for a moment: keep the real value
            out[sid] = row
    try:
        ev = parser.parse_event("rank_update")
    except Exception:
        ev = None
    if ev is not None and len(ev):
        for _, r in ev.iterrows():
            sid = str(r.get("user_steamid", ""))
            if sid in ("", "0", "nan", "None"):
                continue
            row = out.setdefault(sid, {"rank": _int(r.get("rank_old")), "wins": 0,
                                       "rank_type": _int(r.get("rank_type_id")),
                                       "if_win": 0, "if_loss": 0})
            row["rank_after"] = _int(r.get("rank_new"))
            row["rank_change"] = _int(r.get("rank_change"))
            row["wins_after"] = _int(r.get("num_wins"))
            if not row.get("rank_type"):
                row["rank_type"] = _int(r.get("rank_type_id"))
    return out


def _apply_ranks(players, ranks):
    """Copies read_ranks' numbers into the summary's players. Returns the match's kind of rank
    ('premier' / 'competitive' / 'wingman') or None when nobody has one."""
    kinds = {}
    for sid, rk in ranks.items():
        p = players.get(sid)
        if p is None:
            continue
        kind = rank_kind(rk.get("rank_type"), rk.get("rank") or rk.get("rank_after"))
        p["rank_kind"] = kind
        for key in ("rank", "wins", "if_win", "if_loss", "rank_after", "rank_change",
                    "wins_after"):
            if key in rk:
                p[key] = rk[key]
        if kind and (rk.get("rank") or rk.get("rank_after")):
            kinds[kind] = kinds.get(kind, 0) + 1
    return max(kinds, key=kinds.get) if kinds else None


def add_ranks(parser, info):
    """Adds ranks to a summary saved before ranks were read. Changes info, returns it."""
    info["ranked"] = _apply_ranks(info.get("players") or {}, read_ranks(parser))
    info["ranks_read"] = True
    return info


def add_ranks_file(path, info):
    from demoparser2 import DemoParser
    return add_ranks(DemoParser(path), info)


def needs_ranks(info):
    return bool(info) and not info.get("ranks_read")


def summarize_file(path):
    from demoparser2 import DemoParser
    return summarize(DemoParser(path))


# ------------------------------------------------------------------ match.json
def write(out_dir, info):
    os.makedirs(out_dir, exist_ok=True)
    tmp = os.path.join(out_dir, MATCH_FILE + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(info, f)
    os.replace(tmp, os.path.join(out_dir, MATCH_FILE))


def read(out_dir):
    """The saved summary, or None if there is none (or it is from an older version)."""
    try:
        with open(os.path.join(out_dir, MATCH_FILE), encoding="utf-8") as f:
            info = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict) or info.get("version") != VERSION:
        return None
    return info


# ------------------------------------------------------------------ who are "you"
STEAMID_RE = re.compile(r'"(7656\d{13})"\s*\{')


def steam_ids_in_loginusers(text):
    return STEAMID_RE.findall(text or "")


def local_steam_ids(steam_roots):
    """SteamID64s of the accounts in Steam's config\\loginusers.vdf (accounts used on this PC)."""
    ids = []
    for root in steam_roots:
        try:
            with open(os.path.join(root, "config", "loginusers.vdf"), encoding="utf-8",
                      errors="ignore") as f:
                ids += steam_ids_in_loginusers(f.read())
        except OSError:
            continue
    return list(dict.fromkeys(ids))


def pick_player(info, my_ids, fallback=None):
    """The SteamID to show the match for: one of yours if you played in it, else fallback
    (the only player with data in a one-player demo), else None."""
    players = (info or {}).get("players") or {}
    for sid in my_ids:
        if sid in players:
            return sid
    if fallback and fallback in players:
        return fallback
    return None


def result_for(info, sid):
    """{'result': 'win'/'loss'/'tie'/None, 'mine', 'theirs', 'team', player numbers...}.
    Without a player the score is given as T : CT and result is None."""
    score = (info or {}).get("score") or {}
    t, ct = _int(score.get(str(T))), _int(score.get(str(CT)))
    rounds = _int((info or {}).get("rounds")) or (t + ct)
    p = ((info or {}).get("players") or {}).get(sid) if sid else None
    if not p:
        return {"result": None, "mine": t, "theirs": ct, "team": None, "rounds": rounds,
                "player": None}
    mine, theirs = (t, ct) if p["team"] == T else (ct, t)
    result = "win" if mine > theirs else "loss" if mine < theirs else "tie"
    if rounds == 0:
        result = None
    return {"result": result, "mine": mine, "theirs": theirs, "team": p["team"],
            "rounds": rounds, "player": p}


# ------------------------------------------------------------------ hit rate
_HITS = {}


def hit_rate(out_dir, sid):
    """(hits, shots) of one player in a read demo, or None. Remembered until shots.json changes."""
    path = os.path.join(out_dir, "shots.json")
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return None
    key = (path, sid)
    hit = _HITS.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        with open(path, encoding="utf-8") as f:
            shots = json.load(f)
        mine = [s for s in shots if str(s.get("steamid")) == str(sid)]
        result = (sum(1 for s in mine if s.get("hit")), len(mine)) if mine else None
    except (OSError, ValueError, AttributeError):
        result = None
    _HITS[key] = (stamp, result)
    return result


# ------------------------------------------------------------------ map names
MAP_NAMES = {
    "de_dust2": "Dust II", "de_mirage": "Mirage", "de_inferno": "Inferno", "de_nuke": "Nuke",
    "de_ancient": "Ancient", "de_anubis": "Anubis", "de_vertigo": "Vertigo",
    "de_overpass": "Overpass", "de_train": "Train", "cs_office": "Office", "cs_italy": "Italy",
    "de_cache": "Cache", "de_basalt": "Basalt", "de_edin": "Edin", "de_palais": "Palais",
    "de_whistle": "Whistle", "de_jura": "Jura", "de_grail": "Grail", "de_thera": "Thera",
    "de_mills": "Mills", "de_assembly": "Assembly", "de_memento": "Memento",
    "cs_agency": "Agency", "de_golden": "Golden", "de_rooftop": "Rooftop",
    "de_sanctum": "Sanctum", "de_poseidon": "Poseidon", "de_shortdust": "Shortdust",
}


def map_label(name):
    """de_dust2 -> 'Dust II'; unknown maps lose their prefix: de_foo_bar -> 'Foo Bar'."""
    if not name:
        return "Unknown map"
    name = str(name).replace("\\", "/").split("/")[-1].lower()
    if name in MAP_NAMES:
        return MAP_NAMES[name]
    stem = re.sub(r"^(de|cs|ar|dz|gd)_", "", name)
    return stem.replace("_", " ").title() or name
