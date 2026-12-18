"""
matchhistory.py - finds your recent Valve matchmaking games and their demo download links.

How it works
  * Valve only hands out a match's demo link to a Steam account that is logged in to CS2's game
    servers (the "game coordinator"). This app does that through the Steam app already running
    on your PC, with a small helper program called boiler-writter (by akiver, MIT licence, the
    same helper CS Demo Manager uses). The helper does not touch CS2 or read game memory. It
    asks Steam for your match list, writes it to a file and quits. While it runs (a few seconds)
    Steam shows you as playing Counter-Strike 2.
  * With no extra setup that gives your most recent matches (about the last 8).
  * Optional, for older matches: with your game authentication code, one match share code and a
    Steam Web API key, Steam's official match history API lists every match after that share
    code, and the helper turns each one into a demo link.

Valve deletes match demos after about a month, so only recent games can be downloaded.

    helper = Helper(data_dir)
    helper.installed() / helper.install()
    steamid, matches = helper.recent_matches()     # [{matchid, matchtime, demo_url, share_code, ...}]
    steamid, matches = helper.match_for_code("CSGO-xxxxx-...")
    next_share_code(api_key, steamid, auth_code, known_code)   # newer code, or None

Only the Python standard library is used.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

USER_AGENT = "Postround (match import)"
HELPER_REPO = "akiver/boiler-writter"
HELPER_RELEASES = f"https://api.github.com/repos/{HELPER_REPO}/releases/latest"
HELPER_PAGE = f"https://github.com/{HELPER_REPO}/releases"
NEXT_CODE_URL = "https://api.steampowered.com/ICSGOPlayers_730/GetNextMatchSharingCode/v1"
AUTH_CODE_PAGE = ("https://help.steampowered.com/en/wizard/HelpWithGameIssue/"
                  "?appid=730&issueid=128")
API_KEY_PAGE = "https://steamcommunity.com/dev/apikey"
IS_WINDOWS = sys.platform == "win32"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0  # CREATE_NO_WINDOW: no console flashing up

# where the app keeps its data; app.py sets this at start (used for pasted share codes)
DATA_DIR = None


class HistoryError(Exception):
    """A problem with a message that can be shown as it is."""


# ------------------------------------------------------------------ share codes
DICTIONARY = "ABCDEFGHJKLMNOPQRSTUVWXYZabcdefhijkmnopqrstuvwxyz23456789"
SHARE_CODE_RE = re.compile(r"CSGO(?:-[A-Za-z0-9]{5}){5}")


def clean_share_code(text):
    """The CSGO-xxxxx-... code inside some text (a steam:// link works too), or None."""
    m = SHARE_CODE_RE.search((text or "").strip())
    return m.group(0) if m else None


def decode_share_code(code):
    """(matchid, outcomeid, token) from a match share code. Raises HistoryError."""
    found = clean_share_code(code)
    if not found:
        raise HistoryError("That isn't a match share code (they look like CSGO-xxxxx-xxxxx-"
                           "xxxxx-xxxxx-xxxxx)")
    chars = found[5:].replace("-", "")
    big = 0
    for c in reversed(chars):
        i = DICTIONARY.find(c)
        if i < 0:
            raise HistoryError("That share code has a character that can't be in one")
        big = big * len(DICTIONARY) + i
    try:
        raw = big.to_bytes(18, "big")
    except OverflowError:
        raise HistoryError("That share code is not valid") from None
    matchid = int.from_bytes(raw[0:8], "little")
    outcomeid = int.from_bytes(raw[8:16], "little")
    token = int.from_bytes(raw[16:18], "little")
    return matchid, outcomeid, token


def encode_share_code(matchid, outcomeid, token):
    """The share code for a match (token: the match's tv port; only its low 16 bits count)."""
    raw = (int(matchid).to_bytes(8, "little") + int(outcomeid).to_bytes(8, "little")
           + (int(token) & 0xFFFF).to_bytes(2, "little"))
    big = int.from_bytes(raw, "big")
    out = ""
    for _ in range(25):
        big, r = divmod(big, len(DICTIONARY))
        out += DICTIONARY[r]
    return "CSGO-" + "-".join(out[i:i + 5] for i in range(0, 25, 5))


# ------------------------------------------------------------------ reading the match list
def _varint(data, i):
    shift = result = 0
    while True:
        if i >= len(data):
            raise ValueError("cut off")
        b = data[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7
        if shift > 70:
            raise ValueError("bad number")


def _fields(data):
    """(field number, value) for each field of a protobuf message. Numbers come back as int,
    text and sub-messages as bytes."""
    i, n = 0, len(data)
    while i < n:
        key, i = _varint(data, i)
        num, kind = key >> 3, key & 7
        if kind == 0:
            value, i = _varint(data, i)
        elif kind == 1:
            value, i = int.from_bytes(data[i:i + 8], "little"), i + 8
        elif kind == 2:
            size, i = _varint(data, i)
            value, i = data[i:i + size], i + size
        elif kind == 5:
            value, i = int.from_bytes(data[i:i + 4], "little"), i + 4
        else:
            raise ValueError(f"unknown field type {kind}")
        if i > n:
            raise ValueError("cut off")
        yield num, value


def _ints(value):
    """A repeated number field: one number, or a packed run of them."""
    if isinstance(value, int):
        return [value]
    out, i = [], 0
    while i < len(value):
        v, i = _varint(value, i)
        out.append(v)
    return out


def _signed(v):
    return v - (1 << 64) if v >= 1 << 63 else v


def _round_stats(data):
    out = {"reservationid": 0, "map": "", "team_scores": [], "duration": 0, "map_id": 0}
    for num, value in _fields(data):
        if num == 1:
            out["reservationid"] = value
        elif num == 3:
            out["map"] = value.decode("utf-8", "replace")
        elif num == 12:
            out["team_scores"] += [_signed(v) for v in _ints(value)]
        elif num == 15:
            out["duration"] = _signed(value)
        elif num == 32:
            out["map_id"] = _signed(value)
    return out


def _watchable(data):
    out = {"tv_port": 0, "game_map": "", "game_type": 0}
    for num, value in _fields(data):
        if num == 2:
            out["tv_port"] = value
        elif num == 8:
            out["game_type"] = value
        elif num == 10:
            out["game_map"] = value.decode("utf-8", "replace")
    return out


def parse_match_list(data):
    """Reads the CMsgGCCStrike15_v2_MatchList the helper writes. Returns a list of matches:
    {matchid, matchtime, demo_url, share_code, map, team_scores, duration}."""
    matches = []
    try:
        for num, value in _fields(data):
            if num != 4:
                continue
            info = {"matchid": 0, "matchtime": 0, "watch": None, "rounds": []}
            for n2, v2 in _fields(value):
                if n2 == 1:
                    info["matchid"] = v2
                elif n2 == 2:
                    info["matchtime"] = v2
                elif n2 == 3:
                    info["watch"] = _watchable(v2)
                elif n2 in (4, 5):
                    info["rounds"].append(_round_stats(v2))
            last = info["rounds"][-1] if info["rounds"] else {}
            watch = info["watch"] or {}
            url = last.get("map", "")
            code = ""
            if info["matchid"] and last.get("reservationid"):
                code = encode_share_code(info["matchid"], last["reservationid"],
                                         watch.get("tv_port", 0))
            matches.append({
                "matchid": str(info["matchid"]),
                "matchtime": info["matchtime"],
                "demo_url": url if url.startswith("http") else "",
                "share_code": code,
                "map": watch.get("game_map", ""),
                "team_scores": last.get("team_scores", []),
                "duration": last.get("duration", 0),
            })
    except ValueError as exc:
        raise HistoryError(f"Could not read the match list Steam sent ({exc})") from None
    return matches


# ------------------------------------------------------------------ the helper program
EXIT_MESSAGES = {
    1: "The Steam helper hit an error. Try again in a minute.",
    2: "The Steam helper was started the wrong way (please report this).",
    3: "Could not talk to CS2's servers. Try again in a minute.",
    4: "CS2's servers didn't answer. Close CS2 if it is open, then try again.",
    5: "Steam needs a restart. Restart Steam, then try again.",
    6: "Steam isn't running. Start Steam and sign in, then try again.",
    7: "Steam is in offline mode. Go online in Steam, then try again.",
    9: "The Steam helper could not write its file.",
}
NO_MATCHES = 8


def cs2_running():
    """True when cs2.exe is running (then the helper can't ask for matches)."""
    if not IS_WINDOWS:
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq cs2.exe", "/NH"],
                             capture_output=True, text=True, timeout=10,
                             creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "cs2.exe" in out.lower()


def _http_get(url, timeout=30, accept="*/*"):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    return urllib.request.urlopen(req, timeout=timeout)


class Helper:
    """The boiler-writter helper, kept in <data>/tools/boiler-writter."""

    def __init__(self, data_dir, cs2_dirs_fn=None):
        self.folder = os.path.join(data_dir, "tools", "boiler-writter")
        self.cs2_dirs_fn = cs2_dirs_fn  # CS2 install folders, to borrow steam_api64.dll
        self.lock = threading.Lock()

    def exe(self):
        """The helper's .exe (or program on Linux / macOS), or None."""
        try:
            names = os.listdir(self.folder)
        except OSError:
            return None
        for n in sorted(names):
            low = n.lower()
            if "boiler" in low and (low.endswith(".exe") or (not IS_WINDOWS and "." not in n)):
                return os.path.join(self.folder, n)
        return None

    def installed(self):
        exe = self.exe()
        if not exe:
            return False
        return not IS_WINDOWS or os.path.exists(os.path.join(self.folder, "steam_api64.dll"))

    def install(self, progress=None):
        """Downloads the latest helper from its GitHub releases. Raises HistoryError."""
        try:
            with _http_get(HELPER_RELEASES, accept="application/vnd.github+json") as r:
                release = json.loads(r.read(2 * 1024 * 1024).decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise HistoryError(f"Could not reach GitHub to get the Steam helper ({exc}). You "
                               f"can also download it yourself from {HELPER_PAGE} and unzip "
                               f"it into {self.folder}") from None
        asset = self._pick_asset(release.get("assets") or [])
        if not asset:
            raise HistoryError(f"No download of the Steam helper fits this PC. Get it from "
                               f"{HELPER_PAGE} and unzip it into {self.folder}")
        os.makedirs(self.folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(suffix=".part", dir=self.folder)
        try:
            with os.fdopen(fd, "wb") as out, _http_get(asset["browser_download_url"],
                                                       timeout=60) as r:
                total = int(r.headers.get("Content-Length") or 0) or None
                done = 0
                while True:
                    block = r.read(256 * 1024)
                    if not block:
                        break
                    out.write(block)
                    done += len(block)
                    if progress:
                        progress(done, total)
            name = asset["name"]
            if zipfile.is_zipfile(tmp):
                with zipfile.ZipFile(tmp) as z:
                    for item in z.infolist():
                        base = os.path.basename(item.filename)
                        if not base or item.is_dir():
                            continue
                        with z.open(item) as src, open(os.path.join(self.folder, base),
                                                       "wb") as dst:
                            shutil.copyfileobj(src, dst)
            else:
                target = os.path.join(self.folder, name if "boiler" in name.lower()
                                      else "boiler-writter" + (".exe" if IS_WINDOWS else ""))
                shutil.copyfile(tmp, target)
        except (urllib.error.URLError, OSError, zipfile.BadZipFile) as exc:
            raise HistoryError(f"Downloading the Steam helper failed ({exc})") from None
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        self._finish_setup()
        if not self.installed():
            raise HistoryError(f"The Steam helper download was missing a file "
                               f"(steam_api64.dll). Get it from {HELPER_PAGE} and unzip it "
                               f"into {self.folder}")

    @staticmethod
    def _pick_asset(assets):
        want = ("win",) if IS_WINDOWS else (("mac", "darwin", "osx") if sys.platform ==
                                            "darwin" else ("linux",))
        scored = []
        for a in assets:
            name = (a.get("name") or "").lower()
            if not a.get("browser_download_url"):
                continue
            score = 0
            if any(w in name for w in want):
                score += 2
            if IS_WINDOWS and name.endswith(".exe"):
                score += 1
            if "arm" in name and "arm" not in os.environ.get("PROCESSOR_ARCHITECTURE",
                                                             "").lower():
                score -= 1
            if score > 0:
                scored.append((score, a))
        scored.sort(key=lambda s: -s[0])
        return scored[0][1] if scored else None

    def _finish_setup(self):
        """steam_appid.txt (730 = CS2) next to the helper, the Steam library if it's missing,
        and the run permission on Linux / macOS."""
        appid = os.path.join(self.folder, "steam_appid.txt")
        if not os.path.exists(appid):
            with open(appid, "w") as f:
                f.write("730")
        dll = os.path.join(self.folder, "steam_api64.dll")
        if IS_WINDOWS and not os.path.exists(dll) and self.cs2_dirs_fn:
            for d in self.cs2_dirs_fn() or []:
                src = os.path.join(d, "game", "bin", "win64", "steam_api64.dll")
                if os.path.exists(src):
                    shutil.copyfile(src, dll)
                    break
        exe = self.exe()
        if exe and not IS_WINDOWS:
            os.chmod(exe, 0o755)

    def run(self, *match):
        """Runs the helper. Returns (steamid or None, matches). match = (matchid, outcomeid,
        token) for one match, nothing for your recent matches. Raises HistoryError."""
        exe = self.exe()
        if not exe:
            raise HistoryError("The Steam helper isn't installed yet")
        self._finish_setup()
        with self.lock, tempfile.TemporaryDirectory() as tmp:
            out_file = os.path.join(tmp, "matches.bin")
            try:
                proc = subprocess.run([exe, out_file] + [str(m) for m in match],
                                      cwd=self.folder, capture_output=True, text=True,
                                      timeout=90, creationflags=NO_WINDOW)
            except subprocess.TimeoutExpired:
                raise HistoryError("Steam took too long to answer. Try again in a minute.") \
                    from None
            except OSError as exc:
                raise HistoryError(f"Could not start the Steam helper ({exc})") from None
            m = re.search(r"STEAMID:(\d+)", proc.stdout or "")
            steamid = m.group(1) if m else None
            if proc.returncode == NO_MATCHES:
                return steamid, []
            if proc.returncode != 0:
                text = EXIT_MESSAGES.get(proc.returncode,
                                         f"The Steam helper stopped with code {proc.returncode}.")
                detail = (proc.stderr or "").strip().splitlines()
                raise HistoryError(text + (f" ({detail[-1][:160]})" if detail else ""))
            try:
                with open(out_file, "rb") as f:
                    data = f.read()
            except OSError:
                return steamid, []
        return steamid, parse_match_list(data)

    def recent_matches(self):
        return self.run()

    def match_for_code(self, code):
        return self.run(*decode_share_code(code))


# ------------------------------------------------------------------ Steam's match history API
def next_share_code(api_key, steamid, auth_code, known_code, timeout=20):
    """The share code of the match after known_code, or None when known_code is the newest.
    Raises HistoryError with a readable message."""
    query = urllib.parse.urlencode({"key": api_key.strip(), "steamid": steamid,
                                    "steamidkey": auth_code.strip(),
                                    "knowncode": known_code.strip()})
    try:
        with _http_get(f"{NEXT_CODE_URL}?{query}", timeout=timeout,
                       accept="application/json") as r:
            status, body = r.status, r.read(64 * 1024)
    except urllib.error.HTTPError as exc:
        status, body = exc.code, b""
    except (urllib.error.URLError, OSError) as exc:
        raise HistoryError(f"Could not reach Steam's match history ({getattr(exc, 'reason', exc)})"
                           ) from None
    if status == 202:
        return None
    if status == 200:
        try:
            code = json.loads(body.decode("utf-8"))["result"]["nextcode"]
        except (ValueError, KeyError, TypeError):
            raise HistoryError("Steam's match history sent an answer the app can't read") \
                from None
        return clean_share_code(code)
    if status in (401, 403):
        raise HistoryError("Steam refused the match history: check the Steam Web API key and "
                           "the game authentication code (and that you're signed in with the "
                           "same account they belong to)")
    if status == 412:
        raise HistoryError("Steam doesn't know that share code for your account. Paste the share "
                           "code of one of your own recent matches.")
    if status in (429, 503):
        raise HistoryError("Steam's match history is busy. The app tries again later.")
    raise HistoryError(f"Steam's match history answered with error {status}")


# ------------------------------------------------------------------ for pasted share codes
def demo_url_for_code(code, data_dir=None):
    """The demo download link for a share code (used by demolinks). Raises HistoryError."""
    data_dir = data_dir or DATA_DIR
    if not data_dir:
        raise HistoryError("Share codes can't be looked up yet")
    helper = Helper(data_dir)
    if not helper.installed():
        helper.install()
    if cs2_running():
        raise HistoryError("Close CS2 first: Steam can only look up a share code while CS2 "
                           "isn't running")
    _, matches = helper.match_for_code(code)
    if not matches:
        raise HistoryError("Steam found no match for that share code")
    url = matches[0]["demo_url"]
    if not url:
        raise HistoryError("Steam has no demo for that match any more (Valve keeps match "
                           "demos for about a month)")
    return url


# ------------------------------------------------------------------ automatic import
def import_settings(settings):
    """The 'match_import' part of settings.json, with defaults filled in."""
    raw = settings.get("match_import") if isinstance(settings, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    return {"auto": raw.get("auto", True) is not False,
            "api_key": str(raw.get("api_key") or ""),
            "auth_code": str(raw.get("auth_code") or ""),
            "known_code": str(raw.get("known_code") or ""),
            "max_per_check": int(raw.get("max_per_check") or 8)}


class Importer:
    """Checks for new matchmaking games and downloads their demos, on a background thread.

    The window polls .job for progress and takes finished demo paths from .take_ready().
    What was already imported is kept in <data>/match_import.json (by match id), so a demo is
    downloaded once; removing its card in the app doesn't bring it back."""

    MAX_CHAIN = 40  # share codes followed through the match history API in one check

    def __init__(self, data_dir, download_fn, steamid_fn, cs2_dirs_fn=None, log=print):
        self.data_dir = data_dir
        self.download_fn = download_fn   # (url, folder, progress, cancel) -> path of the .dem
        self.steamid_fn = steamid_fn     # the signed-in SteamID (or None)
        self.log = log
        self.helper = Helper(data_dir, cs2_dirs_fn)
        self.state_path = os.path.join(data_dir, "match_import.json")
        self.folder = os.path.join(data_dir, "downloaded demos")
        self.job = None
        self.last_check = 0.0
        self.last_result = ("", None)    # (message, tone: ok / warn / error / None)
        self._ready = []
        self._lock = threading.Lock()

    # ---- saved state
    def load_state(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.setdefault("matches", {})
        data.setdefault("last_code", "")
        data.setdefault("last_code_time", 0)
        return data

    def save_state(self, data):
        os.makedirs(self.data_dir, exist_ok=True)
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, self.state_path)

    def busy(self):
        return bool(self.job and not self.job["finished"])

    def take_ready(self):
        with self._lock:
            out, self._ready = self._ready, []
        return out

    def cancel(self):
        if self.busy():
            self.job["cancel"] = True

    # ---- one check
    def start(self, settings, manual=False):
        """Starts a check in the background. Returns False when one is already running."""
        if self.busy():
            return False
        self.job = {"phase": "start", "text": "Checking for new matches...", "index": 0,
                    "count": 0, "done": 0, "total": None, "started": time.time(),
                    "cancel": False, "finished": False, "manual": manual}
        threading.Thread(target=self._run, args=(import_settings(settings), manual),
                         daemon=True).start()
        return True

    def _set(self, **kw):
        self.job.update(kw)

    def _run(self, cfg, manual):
        job = self.job
        try:
            message, tone = self._check(cfg, manual)
        except HistoryError as exc:
            message, tone = str(exc), "warn"
        except Exception as exc:  # never let a check take the app down
            import traceback
            traceback.print_exc()
            message, tone = f"Match import failed ({exc})", "error"
        self.last_check = time.time()
        self.last_result = (message, tone)
        try:
            self.log("match import: " + message)
        except Exception:
            pass
        job.update(finished=True, text=message, tone=tone)

    def _check(self, cfg, manual):
        if cs2_running():
            return ("CS2 is open, so Steam can't list your matches right now. The app checks "
                    "again after you close it.", "warn")
        if not self.helper.installed():
            self._set(phase="helper", text="Getting the Steam helper (one time)...")
            self.helper.install(progress=lambda d, t: self._set(done=d, total=t))
        self._set(phase="list", text="Asking Steam for your recent matches...", done=0,
                  total=None)
        steamid, matches = self.helper.recent_matches()
        me = self.steamid_fn() if self.steamid_fn else None
        note = ""
        if me and steamid and str(me) != str(steamid):
            note = (" (Note: Steam on this PC is signed in to a different account than the one "
                    "you signed in with in this app; these are that account's matches.)")
        state = self.load_state()
        seen = {m["matchid"] for m in matches}

        # older matches through the match history API (only when all three are filled in)
        chain_note = ""
        sid = steamid or me
        if cfg["api_key"] and cfg["auth_code"] and sid:
            known = state.get("last_code") or cfg["known_code"]
            if cfg["known_code"] and cfg["known_code"] != state.get("start_code"):
                known = cfg["known_code"]  # the user pasted a new starting point
                state["start_code"] = cfg["known_code"]
            if known:
                try:
                    extra = self._follow_chain(cfg, sid, known, seen, state)
                    matches += extra
                except HistoryError as exc:
                    chain_note = f" Older matches: {exc}"

        # remember the newest share code, so the next check starts from there
        newest = max((m for m in matches if m.get("share_code")),
                     key=lambda m: m.get("matchtime", 0), default=None)
        if newest and newest["matchtime"] >= state.get("last_code_time", 0):
            state["last_code"], state["last_code_time"] = newest["share_code"], \
                newest["matchtime"]

        todo = [m for m in matches if m["matchid"] not in state["matches"]]
        todo.sort(key=lambda m: m.get("matchtime", 0), reverse=True)
        todo = todo[:max(1, cfg["max_per_check"])]
        self.save_state(state)
        if not todo:
            when = "" if not matches else f" ({len(matches)} recent match(es) already imported)"
            return f"No new matches{when}.{note}{chain_note}", "ok"

        got, expired, failed = 0, 0, []
        count = sum(1 for m in todo if m["demo_url"])
        i = 0
        for m in todo:
            if self.job["cancel"]:
                break
            if m["demo_url"]:
                i += 1
            label = f"match {i} of {count}"
            record = {"share_code": m.get("share_code", ""), "matchtime": m.get("matchtime", 0),
                      "when": int(time.time())}
            if not m["demo_url"]:
                record["status"] = "expired"
                expired += 1
                state["matches"][m["matchid"]] = record
                self.save_state(state)
                continue
            self._set(phase="download", text=f"Downloading {label}", index=i, count=count,
                      done=0, total=None)

            def progress(phase, done, total, label=label):
                self._set(phase=phase, done=done, total=total,
                          text=("Downloading " if phase == "download" else "Unpacking ")
                          + label)
            try:
                path = self.download_fn(m["demo_url"], self.folder, progress,
                                        lambda: self.job["cancel"])
            except Exception as exc:
                text = str(exc)
                if "isn't there any more" in text:
                    record["status"] = "expired"
                    expired += 1
                    state["matches"][m["matchid"]] = record
                    self.save_state(state)
                elif "cancelled" not in text.lower():
                    failed.append(text)  # not saved: tried again at the next check
                continue
            if m.get("matchtime"):
                try:
                    os.utime(path, (m["matchtime"], m["matchtime"]))  # cards sort by date
                except OSError:
                    pass
            record.update(status="imported", path=path)
            state["matches"][m["matchid"]] = record
            self.save_state(state)
            with self._lock:
                self._ready.append(path)
            got += 1

        parts = []
        if got:
            parts.append(f"Imported {got} new match(es), reading them now.")
        if expired:
            parts.append(f"{expired} match(es) are too old (Valve has deleted the demo).")
        if failed:
            parts.append(f"{len(failed)} download(s) failed, tried again next time "
                         f"({failed[0]}).")
        if self.job["cancel"]:
            parts.append("Stopped.")
        tone = "ok" if got and not failed else ("error" if failed and not got else "warn")
        return " ".join(parts or ["Nothing to import."]) + note + chain_note, tone

    def _follow_chain(self, cfg, steamid, known, seen, state):
        """Matches after `known` from Steam's match history API, turned into demo links."""
        out = []
        code = known
        for _ in range(self.MAX_CHAIN):
            if self.job["cancel"]:
                break
            self._set(phase="history", text="Looking through your match history...")
            nxt = next_share_code(cfg["api_key"], steamid, cfg["auth_code"], code)
            if not nxt:
                break
            code = nxt
            try:
                matchid = str(decode_share_code(code)[0])
            except HistoryError:
                continue
            if matchid in seen or matchid in state["matches"]:
                continue
            _, found = self.helper.match_for_code(code)
            for m in found:
                if m["matchid"] not in seen:
                    m["share_code"] = m.get("share_code") or code
                    out.append(m)
                    seen.add(m["matchid"])
            time.sleep(0.3)  # be gentle with Steam
        state["last_code"] = code
        return out


# ------------------------------------------------------------------ when a match was played
# A .dem file has no date inside it, so the app finds the match date from, in this order:
#   1. this app's own match import (match_import.json knows each imported match's time)
#   2. the "<demo>.dem.info" file CS2 saves next to demos it downloads (it holds the match time)
#   3. the file's own date (for downloaded links that is the server's date of the demo, which
#      demolinks sets when it saves the file)
_import_times = {"stamp": None, "paths": {}, "ids": {}}
_MATCHID_IN_NAME = re.compile(r"(\d{15,24})")


def _imported_times(data_dir):
    path = os.path.join(data_dir, "match_import.json")
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return {}, {}
    if _import_times["stamp"] != stamp:
        paths, ids = {}, {}
        try:
            with open(path, encoding="utf-8") as f:
                matches = (json.load(f) or {}).get("matches") or {}
            for matchid, rec in matches.items():
                t = int(rec.get("matchtime") or 0)
                if t:
                    ids[str(matchid)] = t
                    if rec.get("path"):
                        paths[os.path.normcase(os.path.abspath(rec["path"]))] = t
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        _import_times.update(stamp=stamp, paths=paths, ids=ids)
    return _import_times["paths"], _import_times["ids"]


def info_file_time(demo_path):
    """The match time from CS2's '<demo>.dem.info' file next to the demo, or None."""
    try:
        with open(demo_path + ".info", "rb") as f:
            data = f.read(4 * 1024 * 1024)
        for num, value in _fields(data):
            if num == 2 and isinstance(value, int) and value > 1_300_000_000:
                return value
    except (OSError, ValueError):
        pass
    return None


def played_time(demo_path, data_dir=None):
    """When the match in this demo was played (unix time), or None when only the file's own
    date is known."""
    data_dir = data_dir or DATA_DIR
    if data_dir:
        paths, ids = _imported_times(data_dir)
        t = paths.get(os.path.normcase(os.path.abspath(demo_path)))
        if t:
            return t
        for m in _MATCHID_IN_NAME.findall(os.path.basename(demo_path)):
            t = ids.get(str(int(m)))
            if t:
                return t
    return info_file_time(demo_path)
