"""
app.py - Postround app.

One window to manage your demos and run the overlay:

  * Drag a .dem file (or a folder of them) onto the drop zone, or click it to browse.
  * Or paste a demo download link (Valve replay .dem.bz2, FACEIT, ...) under the drop zone
    (or press Ctrl+V on the Demos page). It is saved to "downloaded demos" in the data folder.
  * Each demo gets a status in the list:
        Recognized  - it is a CS2 demo and the map was read; waiting its turn
        Reading     - being processed (step n of 4, with a timer). First time only.
        Ready       - available for viewing. Open it in CS2 and press the hotkey.
        Error       - something went wrong; the reason is shown
  * "CS2 connected" lights up when CS2 is sending data (the demo is open in the game).
  * F8 in CS2 shows / hides the overlay and finds which demo you are watching among the
    demos in the list. Shift+F8 looks again. F9 moves / locks the overlay. Or double-click a
    Ready demo to use it directly. All three keys can be changed in Settings.

Demo folder: the app watches a folder and adds the demos in it to the list by itself.
By default that is your CS2 replays folder, found through Steam. Change it on the Settings
page of the sidebar; the choice is remembered. The newest few new demos are read
automatically; older ones show as "Found" and are read when you double-click them.

Processed demos are cached (the data folder, see paths.py), so a demo is only read once.

Weapon data (stats/gundata.py, stats/speeddata.py) has no page of its own any more: the built-in
data ships with the app and the speed limits are updated in the background as demos are read.

Each demo is shown as a card with the map, WIN / LOSS / TIE and the final score, and your
K / D / A, ADR, headshot %, hit rate and shots while moving. "You" are the account you signed in with
("Sign in through Steam" in the sidebar or Settings; see steamlogin.py), plus the Steam accounts that
have signed in on this PC (and CS2's connection data once a demo is open in CS2). Own map
pictures can go in the "map_images" folder in the data folder (see matchcards.py).

The rest of the app is in the folders next to this file (see the README for the layout):
ui/ (widgets, match cards), pages/ (match page, player stats), stats/, parsing/, overlay/ (overlay
window, CS2 connection, hotkeys, sync_test.py) and steam/. The windows are drawn with Qt
(PySide6) through ui/qtk.py, which speaks the same language as tkinter. One-time install:
    py -3.12 -m pip install PySide6

Usage (from the project's top folder):
  py -3.12 app.py      (or: py -3.12 -m cs2overlay)
Options:  --hotkey F8  --redetect-key Shift+F8  --demos FOLDER (an extra folder to watch)
          --auto-read N (how many new demos to read by themselves, default 5)
          --cache FOLDER  --bottom --x --y --alpha --width --window --smooth --tick-offset
"""

import argparse
import json
import os
import queue
import re
import sys
import threading
import time
import traceback
from http.server import HTTPServer

from cs2overlay.stats import badmoments
from cs2overlay.parsing import demolinks
from cs2overlay.stats import gundata
from cs2overlay.ui import matchcards
from cs2overlay.pages import matchpage
from cs2overlay.parsing import matchinfo
from cs2overlay.stats import matchstats
from cs2overlay.pages import playerstats
from cs2overlay.stats import speeddata
from cs2overlay.steam import steamlogin
from cs2overlay.steam import matchhistory
from cs2overlay.steam import profiles
from cs2overlay import paths
from cs2overlay.ui import widgets as ui
from cs2overlay.overlay import launcher as L
from cs2overlay.overlay import overlay
CS2_MAGIC = b"PBDEMS2"
OLD_MAGIC = b"HL2DEMO"


# ------------------------------------------------------------ demo manager
def missing_extras(out_dir):
    """Files added to the demo reader later (damage taken, held keys) that this demo lacks."""
    from cs2overlay.parsing import parse_demo
    return [(name, fn) for name, fn in parse_demo.EXTRA_FILES
            if not os.path.exists(os.path.join(out_dir, name))
            or (name == matchstats.STATS_FILE and stats_outdated(out_dir))]


def stats_outdated(out_dir):
    """True when stats.json is from an older version (it is then made again, which adds the
    newer numbers such as utility and opening duels)."""
    return matchstats.read(out_dir) is None and not matchstats.failed(out_dir)


def add_extra(demo, out_dir, extra, label):
    """Makes one missing extra file (a quick pass over the demo). On failure an empty file is
    written, so it is not tried again and again."""
    from cs2overlay.parsing import parse_demo
    name, fn = extra
    try:
        getattr(parse_demo, fn)(demo, out_dir)
    except Exception as exc:
        print(f"could not add {name} to {label}: {exc}")
        try:
            with open(os.path.join(out_dir, name), "w") as f:
                f.write("{}" if name in (parse_demo.KEYS_FILE, "stats.json") else "[]")
        except OSError:
            pass


class DemoManager:
    """Keeps the list of demos and processes them one at a time. No GUI code in here."""

    def __init__(self, library, cache_root, parse_fn=None, summary_fn=None):
        self.library = library
        self.cache_root = cache_root
        self.parse_fn = parse_fn or L.parse_demo_to_cache
        self.summary_fn = summary_fn or matchinfo.summarize_file
        self.entries = {}
        self.ignored = set()  # demos the user removed from a watched folder
        self.after_ready = None  # called (in the worker thread) when a demo finishes
        self.lock = threading.RLock()
        self.work = queue.Queue()
        self.list_path = os.path.join(cache_root, "app_library.json")
        threading.Thread(target=self._worker, daemon=True).start()
        threading.Thread(target=self._summary_worker, daemon=True).start()

    # ---- checking a file
    @staticmethod
    def check_file(path):
        """(ok, reason). Looks at the first bytes of the file, so it is instant."""
        if not os.path.isfile(path):
            return False, "file not found"
        if not path.lower().endswith(".dem"):
            return False, "not a .dem file"
        try:
            with open(path, "rb") as f:
                head = f.read(8)
        except OSError as exc:
            return False, f"cannot read the file ({exc.strerror})"
        if head.startswith(CS2_MAGIC):
            return True, ""
        if head.startswith(OLD_MAGIC):
            return False, "old CS:GO demo (only CS2 demos work)"
        return False, "not a CS2 demo file"

    # ---- adding / removing
    def add_many(self, paths):
        """Adds files; folders are searched for .dem files. Returns how many were new."""
        files = []
        for p in paths:
            p = os.path.abspath(p)
            if os.path.isdir(p):
                files += sorted(os.path.join(p, n) for n in os.listdir(p)
                                if n.lower().endswith(".dem"))
            else:
                files.append(p)
        return sum(1 for f in files if self.add(f))

    def add(self, path, persist=True, source="manual", auto=True):
        """source: 'manual' (dropped / browsed) or 'folder' (found in a watched folder).
        auto=False lists the demo as 'available' without reading it."""
        path = os.path.abspath(path)
        with self.lock:
            if source == "manual":
                self.ignored.discard(path)  # added again on purpose
            old = self.entries.get(path)
            if old and old["state"] == "available" and source == "manual":
                return self.queue_read(path)
            if old and old["state"] not in ("error", "invalid", "missing"):
                return False  # already in the list
            entry = {"path": path, "name": os.path.basename(path), "map": "", "size": 0,
                     "state": "checking", "error": "", "step": 0, "step_text": "",
                     "started": None, "finished": None, "source": source,
                     "mtime": 0.0, "summary": None, "summary_failed": ""}
            self.entries[path] = entry
        ok, reason = self.check_file(path)
        if not ok:
            with self.lock:
                entry.update(state="missing" if reason == "file not found" else "invalid",
                             error=reason)
            return True
        entry["size"] = os.path.getsize(path)
        try:
            entry["mtime"] = os.path.getmtime(path)
        except OSError:
            pass
        try:  # cards sort and show their date by when the match was played, when that's known
            entry["mtime"] = matchhistory.played_time(path, self.cache_root) or entry["mtime"]
        except Exception:
            traceback.print_exc()
        if not auto:
            entry["state"] = "available"
            return True
        if source == "manual":
            self.library.add_file(path)
            if persist:
                self._persist()
        threading.Thread(target=self._recognize, args=(path,), daemon=True).start()
        self.work.put(path)
        return True

    def queue_read(self, path):
        """Starts reading a demo that is only listed as 'available'."""
        path = os.path.abspath(path)
        with self.lock:
            e = self.entries.get(path)
            if not e or e["state"] != "available":
                return False
            e["state"] = "checking"
        threading.Thread(target=self._recognize, args=(path,), daemon=True).start()
        self.work.put(path)
        return True

    def remove(self, path):
        with self.lock:
            e = self.entries.pop(path, None)
            if e and e.get("source") == "folder":
                self.ignored.add(path)  # do not bring it back at the next scan
        self.library.remove_file(path)
        self._persist()

    def scan_folders(self, folders, auto_limit=5):
        """Adds the demos found in the watched folders. The newest `auto_limit` that are not
        read yet start reading right away; the rest are listed as 'available'.
        Demos from a folder that no longer exist (or are no longer watched) leave the list.
        Returns how many demos were new."""
        found = []
        for folder in folders:
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            found += [os.path.abspath(os.path.join(folder, n)) for n in names
                      if n.lower().endswith(".dem")]

        def mtime(p):
            try:
                return os.path.getmtime(p)
            except OSError:
                return 0.0
        found = sorted(set(found), key=mtime, reverse=True)  # newest first
        present = set(found)
        with self.lock:
            for p in [p for p, e in self.entries.items()
                      if e.get("source") == "folder" and p not in present]:
                del self.entries[p]
        auto_used = new = 0
        for p in found:
            with self.lock:
                if p in self.entries or p in self.ignored:
                    continue
            try:
                cached = L.is_cached(L.cache_dir_for(self.cache_root, p), p)
            except OSError:
                continue
            usable = self.check_file(p)[0]
            auto = cached or auto_used < auto_limit
            if auto and not cached and usable:
                auto_used += 1  # unusable files never use up one of the automatic reads
            self.add(p, persist=False, source="folder", auto=auto)
            new += 1
        return new

    # ---- saved list
    def _persist(self):
        with self.lock:
            files = [p for p, e in self.entries.items()
                     if e.get("source") == "manual" and e["state"] not in ("invalid", "missing")]
            ignored = sorted(self.ignored)
        try:
            os.makedirs(self.cache_root, exist_ok=True)
            with open(self.list_path, "w") as f:
                json.dump({"files": files, "ignored": ignored}, f)
        except OSError:
            pass

    def load_saved(self):
        try:
            with open(self.list_path) as f:
                data = json.load(f)
        except Exception:
            return
        if isinstance(data, list):  # the first version of this file was a plain list
            data = {"files": data, "ignored": []}
        self.ignored = set(data.get("ignored", []))
        for p in data.get("files", []):
            self.add(p, persist=False)

    # ---- background work
    def _recognize(self, path):
        """Reads the map name from the demo header, so the row shows the demo is recognized."""
        try:
            map_name = self.library.map_of(path)
        except Exception:
            map_name = ""
        with self.lock:
            e = self.entries.get(path)
            if e is None:
                return
            e["map"] = map_name or ""
            if e["state"] == "checking":
                e["state"] = "queued"

    def _worker(self):
        while True:
            path = self.work.get()
            with self.lock:
                e = self.entries.get(path)
            if e is None or e["state"] in ("invalid", "missing"):
                continue  # removed or unusable while it was waiting
            try:
                self._process(e)
            except Exception as exc:  # never let the worker thread die
                traceback.print_exc()
                with self.lock:
                    e.update(state="error", error=str(exc), finished=time.time())
            if e.get("state") == "ready" and self.after_ready:
                try:
                    self.after_ready()
                except Exception:
                    traceback.print_exc()

    def _process(self, e):
        path = e["path"]
        out_dir = L.cache_dir_for(self.cache_root, path)
        if L.is_cached(out_dir, path):
            with self.lock:
                e.update(state="ready", finished=time.time())
            return
        with self.lock:
            e.update(state="reading", step=1, step_text="Starting", started=time.time(),
                     error="")
        try:
            def on_step(n, text):
                with self.lock:
                    e["step"], e["step_text"] = n, text
            self.parse_fn(path, out_dir, on_step=on_step)
        except Exception as exc:
            with self.lock:
                e.update(state="error", error=str(exc), finished=time.time())
            return
        with self.lock:
            e.update(state="ready", step=L.TOTAL_STEPS, finished=time.time())

    # ---- match results (map, score, K / D / A) for the cards
    def _summary_worker(self):
        while True:
            try:
                did = self.summary_step()
            except Exception:
                traceback.print_exc()
                did = False
            time.sleep(0.2 if did else 1.5)

    def summary_step(self):
        """Gives one demo its match result: from match.json if it was saved, otherwise by
        reading the demo (a few seconds). Demos that are read or waiting to be read go first,
        newest first. Demos that will not be read by themselves wait while another demo is
        being read in full. Returns True when it did
        something."""
        with self.lock:
            busy = any(e["state"] == "reading" for e in self.entries.values())
            todo = sorted((e for e in self.entries.values()
                           if (e.get("summary") is None and not e.get("summary_failed")
                               and e["state"] in ("ready", "queued", "available"))
                           or (e["state"] == "ready" and not e.get("hurts_checked"))),
                          key=lambda e: (e["state"] == "available", -e.get("mtime", 0.0)))
        for e in todo:
            path = e["path"]
            try:
                out_dir = L.cache_dir_for(self.cache_root, path)
            except OSError as exc:
                with self.lock:
                    e["summary_failed"] = exc.strerror or str(exc)
                return True
            if e["state"] == "ready":
                missing = missing_extras(out_dir)
                if missing and not busy:
                    add_extra(path, out_dir, missing[0], e["name"])  # one at a time
                    return True
                if not missing:
                    with self.lock:
                        e["hurts_checked"] = True
                elif e.get("summary") is not None:
                    continue  # add them once the demo being read is done
            if e.get("summary") is not None:
                return True
            info = matchinfo.read(out_dir)
            if info is None:
                if busy and e["state"] == "available":
                    continue  # reading a whole demo already keeps the PC busy
                try:
                    info = self.summary_fn(path)
                    matchinfo.write(out_dir, info)
                except Exception as exc:
                    with self.lock:
                        e["summary_failed"] = str(exc) or type(exc).__name__
                    return True
            elif matchinfo.needs_ranks(info):  # saved before ranks were read (a quick look)
                try:
                    matchinfo.add_ranks_file(path, info)
                except Exception as exc:
                    print(f"could not read the ranks: {exc}")
                    info["ranks_read"] = True
                try:
                    matchinfo.write(out_dir, info)
                except OSError:
                    pass
            with self.lock:
                e["summary"] = info
            return True
        return False

    def snapshot(self):
        with self.lock:
            return [dict(e) for e in self.entries.values()]

    def ready_dirs(self):
        """Cache folders of the demos in the list that are Ready."""
        with self.lock:
            paths = [p for p, e in self.entries.items() if e["state"] == "ready"]
        dirs = []
        for p in paths:
            try:
                dirs.append(L.cache_dir_for(self.cache_root, p))
            except OSError:
                pass
        return dirs

    def wait_if_busy(self, path, poll=0.3):
        """If the list is still working on this demo, wait for it instead of reading it twice.
        Returns True when it waited (the demo is then ready, or an error is raised)."""
        path = os.path.abspath(path)
        waited = False
        while True:
            with self.lock:
                e = self.entries.get(path)
                state = e["state"] if e else None
                error = e["error"] if e else ""
            if state in ("checking", "queued", "reading"):
                waited = True
                time.sleep(poll)
                continue
            if waited and state == "error":
                raise RuntimeError(error)
            return waited


# --------------------------------------------------------------- the window
THEMES = {
    "dark": dict(BG="#0b0d12", PANEL="#151922", FG="#f1f3f8", DIM="#8a91a3", GREEN="#2fd18a",
                 AMBER="#ffb547", RED="#ff5c6c", BLUE="#4da3ff", BTN="#1e2330",
                 BTN_ACTIVE="#2a3041", BORDER="#252b39", SELECT="#26224d", SIDEBAR="#0f1218",
                 ON_ACCENT="#ffffff", ACCENT="#6c5cff", ACCENT_HOVER="#8173ff",
                 ACCENT_TEXT="#9a8fff"),
    "light": dict(BG="#f3f4f8", PANEL="#ffffff", FG="#141824", DIM="#6a7285", GREEN="#11a066",
                  AMBER="#c47a00", RED="#e3384a", BLUE="#2270df", BTN="#eceef4",
                  BTN_ACTIVE="#dfe2ec", BORDER="#dfe3ec", SELECT="#ebe8ff", SIDEBAR="#ffffff",
                  ON_ACCENT="#ffffff", ACCENT="#5a4bef", ACCENT_HOVER="#4a3be0",
                  ACCENT_TEXT="#5a4bef"),
}
THEME = "dark"


PAD = 26                      # side margin of every page
TITLE = ("Segoe UI Semibold", 22)
SUB = ("Segoe UI", 10)
HEAD = ("Segoe UI Semibold", 10)
BODY = ("Segoe UI", 10)
SMALL = ("Segoe UI", 9)


def apply_theme(name):
    """Switches the colours used by every window the next time they are built."""
    global THEME
    if name not in THEMES:
        name = "dark"
    THEME = name
    globals().update(THEMES[name])
    ui.set_colors(THEMES[name])


apply_theme("dark")


class Settings:
    """settings.json: theme and hotkeys (the demo folder and overlay position live there too)."""

    def __init__(self, path):
        self.path = path

    def read(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def update(self, **changes):
        update_settings(self.path, **changes)

    def theme(self):
        value = self.read().get("theme")
        return value if value in THEMES else "dark"

    def hotkeys(self):
        """Saved hotkeys that are still valid: {action: text}."""
        saved = self.read().get("hotkeys")
        out = {}
        if isinstance(saved, dict):
            for action in L.HOTKEY_ACTIONS:
                text = saved.get(action)
                if isinstance(text, str):
                    try:
                        L.parse_hotkey(text)
                        out[action] = text
                    except ValueError:
                        pass
        return out


MODIFIER_KEYSYMS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Meta_L",
                    "Meta_R", "Super_L", "Super_R", "Win_L", "Win_R", "Caps_Lock", "Num_Lock",
                    "ISO_Level3_Shift", "Mode_switch"}
NAMED_KEYS = {"Insert": "Insert", "Delete": "Delete", "Home": "Home", "End": "End",
              "Prior": "PageUp", "Next": "PageDown", "Pause": "Pause",
              "Scroll_Lock": "ScrollLock", "space": "Space", "Tab": "Tab",
              "BackSpace": "Backspace"}


def hotkey_from_event(keysym, state):
    """A key press -> (hotkey text, error). (None, None) while only a modifier is held.
    state is the event's modifier bits (Windows: Shift 0x1, Ctrl 0x4, Alt 0x20000)."""
    if keysym in MODIFIER_KEYSYMS:
        return None, None
    ctrl, alt, shift = bool(state & 0x4), bool(state & 0x20000), bool(state & 0x1)
    plain = False  # an ordinary typing key: not usable on its own
    if re.fullmatch(r"F([1-9]|1[0-9]|2[0-4])", keysym):
        key = keysym
    elif len(keysym) == 1 and keysym.isalnum() and keysym.isascii():
        key, plain = keysym.upper(), True
    elif re.fullmatch(r"KP_[0-9]", keysym):
        key = "Numpad" + keysym[-1]
    elif keysym in NAMED_KEYS:
        key = NAMED_KEYS[keysym]
        plain = keysym in ("space", "Tab", "BackSpace")
    else:
        return None, "That key can't be used as a hotkey"
    if plain and not (ctrl or alt):
        return None, "Letters, numbers and Space need Ctrl or Alt held too"
    parts = (["Ctrl"] if ctrl else []) + (["Alt"] if alt else []) + (["Shift"] if shift else [])
    return "+".join(parts + [key]), None


def fmt_size(n):
    return f"{n / 1_048_576:.0f} MB" if n >= 1_048_576 else f"{n / 1024:.0f} KB"


def feedback_url():
    """paths.FEEDBACK_URL with the app version (and Windows version) filled in, or ""."""
    url = (paths.FEEDBACK_URL or "").strip()
    if not url:
        return ""
    import platform
    from urllib.parse import quote
    win = f"{platform.system()} {platform.release()} ({platform.version()})"
    return (url.replace("APPVERSION", quote(paths.APP_VERSION))
            .replace("WINVERSION", quote(win)))


def fmt_time(seconds):
    seconds = int(max(0, seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def status_of(entry, active_path, only_player=None):
    """(text, color tag) for one row. only_player: (steamid, name) when the demo only holds
    one player's data."""
    st = entry["state"]
    if st == "checking":
        return "● Checking ...", "dim"
    if st == "available":
        return "● Found - not read yet (double-click to read)", "dim"
    if st == "queued":
        return "● Recognized - waiting", "blue"
    if st == "reading":
        t = fmt_time(time.time() - (entry["started"] or time.time()))
        return f"● Reading  step {entry['step']}/{L.TOTAL_STEPS}  {t}", "amber"
    if st == "ready":
        note = f" - one player only: {only_player[1]}" if only_player else ""
        tag = "amber" if only_player else "green"
        if active_path and os.path.abspath(active_path) == entry["path"]:
            return f"● Ready - overlay active{note}", tag
        return f"● Ready{note}", tag
    if st == "error":
        return f"● Error: {entry['error']}"[:90], "red"
    return f"● {entry['error'] or entry['state']}"[:90], "red"


QUALITY_TEXT = {"good": ("● Good", "green"), "some": ("● Some data", "amber"),
                "few": ("● Few shots", "red"), "none": ("● No data yet", "dim")}


class Page:
    """A page of the window: a frame plus two hooks."""

    def __init__(self, win):
        self.win, self.alive = win, True

    def on_show(self):
        pass

    def close(self):
        self.alive = False


PAGE_ICONS = {"demos": "demos", "players": "player", "settings": "settings"}
# The Gun data and Movement speeds pages were taken out for the launch. Their data still works
# behind the scenes: the built-in weapon data ships with the app and weapon_speeds.json is
# rewritten after every demo is read (refresh_speeds in main()).
PAGES = (("demos", "Demos"), ("players", "Player stats"), ("settings", "Settings"))
ACTION_LABELS = {"toggle": "Show / hide the overlay", "redetect": "Find the demo again",
                 "edit": "Move / lock the overlay"}


class SettingsPage:
    """Look, demo folder and hotkeys."""

    def __init__(self, parent, app):
        tk = app.tk
        self.app, self.tk = app, tk
        self.alive = True
        self.capturing = None
        self.key_buttons, self.key_status = {}, {}
        self.win = ui.ScrollFrame(parent, bg=BG)  # scrolls when the window is too short
        win = self.page = self.win.body

        page_header(tk, win, "Settings", "Steam account, match import, look, demo folder, "
                                         "CS2 connection and hotkeys")

        # ---- Steam account (filled in by refresh_account)
        self.account_body = self._section("Steam account")

        # ---- matchmaking games straight from Steam (steam/matchhistory.py)
        self._build_import(self._section("Import matchmaking games"))

        # ---- appearance
        box = self._section("Appearance")
        self.theme_choice = ui.Segmented(box, (("dark", "Dark"), ("light", "Light")), THEME,
                                         self.on_theme, surface=PANEL)
        self.theme_choice.pack(side="left", padx=(0, 16))
        tk.Label(box, text="The overlay on top of the game always stays dark.", bg=PANEL,
                 fg=DIM, font=SMALL).pack(side="left")

        # ---- demo folder
        box = self._section("Demo folder")
        self.folder_label = tk.Label(box, text="", bg=PANEL, fg=FG, anchor="w", justify="left",
                                     wraplength=520, font=("Segoe UI", 10))
        self.folder_label.pack(fill="x")
        row = tk.Frame(box, bg=PANEL)
        row.pack(fill="x", pady=(8, 0))
        self._button(row, "Change folder ...", self.change_folder).pack(side="left", padx=(0, 8))
        self._button(row, "Use the CS2 replays folder", self.use_default_folder).pack(side="left")
        self.folder_note = tk.Label(box, text="", bg=PANEL, fg=DIM, anchor="w", justify="left",
                                    wraplength=520, font=("Segoe UI", 9))
        self.folder_note.pack(fill="x", pady=(6, 0))

        # ---- CS2 connection
        box = self._section("CS2 connection")
        self.gsi_label = tk.Label(box, text="", bg=PANEL, fg=FG, anchor="w", justify="left",
                                  wraplength=520, font=BODY)
        self.gsi_label.pack(fill="x")
        row = tk.Frame(box, bg=PANEL)
        row.pack(fill="x", pady=(8, 0))
        ui.Button(row, "Set up CS2 connection", self.setup_gsi, kind="accent",
                  surface=PANEL).pack(side="left", padx=(0, 8))
        self._button(row, "Choose CS2 folder ...", self.choose_cs2).pack(side="left")
        self._button(row, "Show setup again", app.show_setup).pack(side="left", padx=(8, 0))
        self.gsi_note = tk.Label(
            box, bg=PANEL, fg=DIM, anchor="w", justify="left", wraplength=520, font=SMALL,
            text="CS2 reads this file when it starts, so restart CS2 after setting it up. For "
                 "the overlay to show over the game, set CS2 to Fullscreen Windowed "
                 "(Settings > Video > Display Mode).")
        self.gsi_note.pack(fill="x", pady=(8, 0))

        # ---- hotkeys
        box = self._section("Hotkeys")
        tk.Label(box, text="Click a key box, then press the new keys. Esc cancels. Function keys "
                           "work alone; letters and numbers need Ctrl or Alt as well.",
                 bg=PANEL, fg=DIM, anchor="w", justify="left", wraplength=520,
                 font=("Segoe UI", 9)).pack(fill="x", pady=(0, 6))
        for action in L.HOTKEY_ACTIONS:
            row = tk.Frame(box, bg=PANEL)
            row.pack(fill="x", pady=3)
            tk.Label(row, text=ACTION_LABELS[action], bg=PANEL, fg=FG, width=24, anchor="w",
                     font=("Segoe UI", 10)).pack(side="left")
            btn = self._button(row, "", lambda a=action: self.start_capture(a), width=22)
            btn.pack(side="left", padx=(0, 8))
            btn.configure(takefocus=1)
            btn.bind("<KeyPress>", lambda e, a=action: self.on_key(e, a))
            btn.bind("<FocusOut>", lambda e, a=action: self.cancel_capture(a))
            self.key_buttons[action] = btn
            self._button(row, "Default", lambda a=action: self.reset_key(a)).pack(side="left")
            note = tk.Label(row, text="", bg=PANEL, fg=DIM, anchor="w", font=("Segoe UI", 9))
            note.pack(side="left", padx=10)
            self.key_status[action] = note

        # ---- the two overlay windows: switch each on or off, and put it back in place
        box = self._section("Overlays")
        row = tk.Frame(box, bg=PANEL)
        row.pack(fill="x", pady=(0, 6))
        self.move_btn = ui.Button(row, "Move overlay", app.toggle_move, kind="accent",
                                  surface=PANEL, min_width=170)
        self.move_btn.pack(side="left")
        self.move_note = tk.Label(
            row, bg=PANEL, fg=DIM, anchor="w", justify="left", wraplength=420, font=SMALL,
            text=f"Unlocks both overlays so you can drag each one where you want it, then press "
                 f"again to lock them. In CS2, {app.current_hotkeys().get('edit', 'F9')} does "
                 f"the same.")
        self.move_note.pack(side="left", padx=(12, 0))
        tk.Label(box, text="Choose which windows show up when you press the hotkey.",
                 bg=PANEL, fg=DIM, anchor="w", justify="left", wraplength=640,
                 font=("Segoe UI", 9)).pack(fill="x", pady=(6, 8))
        read = app.settings.read()
        self.main_on = tk.BooleanVar(value=read.get("main_overlay", True) is not False)
        self.keys_on = tk.BooleanVar(value=read.get("keys_overlay", True) is not False)
        for var, label, command, reset in (
                (self.main_on, "Main overlay (speed graph and stats)", self.on_main_toggle,
                 app.reset_position),
                (self.keys_on, "Key overlay (W A S D, Shift, Ctrl, Space)",
                 self.on_keys_toggle, app.reset_keys_position)):
            row = tk.Frame(box, bg=PANEL)
            row.pack(fill="x", pady=3)
            ui.Toggle(row, var, command=command, surface=PANEL).pack(side="left")
            tk.Label(row, text=label, bg=PANEL, fg=FG, font=("Segoe UI", 10)).pack(
                side="left", padx=(10, 0))
            ui.Button(row, "Reset position", reset, surface=PANEL, font=SMALL,
                      pady=4).pack(side="right")
        # the red flash around the main overlay when the player shoots while moving
        self.flash_on = tk.BooleanVar(value=read.get("moving_flash", True) is not False)
        row = tk.Frame(box, bg=PANEL)
        row.pack(fill="x", pady=(10, 3))
        ui.Toggle(row, self.flash_on, command=self.on_flash_toggle, surface=PANEL).pack(
            side="left")
        tk.Label(row, text="Red flash when a shot is fired while moving", bg=PANEL, fg=FG,
                 font=("Segoe UI", 10)).pack(side="left", padx=(10, 0))
        tk.Label(box, text="Flashes the edge of the main overlay for a moment. Turn it off if "
                           "you find it distracting.", bg=PANEL, fg=DIM, anchor="w",
                 justify="left", wraplength=640, font=SMALL).pack(fill="x", padx=(52, 0))
        tk.Frame(win, bg=BG, height=20).pack(fill="x")  # room below the last section
        self.refresh_labels()

    def refresh_account(self):
        """Signed in: avatar, name, SteamID and Sign out. Signed out: the sign-in button."""
        tk, app, box = self.tk, self.app, self.account_body
        if not self.alive or not box.winfo_exists():
            return
        for w in box.winfo_children():
            w.destroy()
        acc = app.account()
        waiting = app.steam_login is not None and not app.steam_login.finished
        row = tk.Frame(box, bg=PANEL)
        row.pack(fill="x")
        if acc and not waiting:
            app.draw_avatar(row, acc, 48, PANEL).pack(side="left")
            text = tk.Frame(row, bg=PANEL)
            text.pack(side="left", padx=(14, 0))
            tk.Label(text, text=acc.get("name") or "Steam account", bg=PANEL, fg=FG,
                     anchor="w", font=("Segoe UI Semibold", 12)).pack(fill="x")
            tk.Label(text, text=f"SteamID {acc['steamid']}", bg=PANEL, fg=DIM, anchor="w",
                     font=SMALL).pack(fill="x")
            self._button(row, "Sign out", app.steam_sign_out).pack(side="right")
            info = ("Your matches and the Player stats page use this account as 'you'. Signing "
                    "in only tells the app your SteamID; it never sees your password.")
        else:
            ui.Button(row, "Cancel sign-in" if waiting else "Sign in through Steam",
                      app.steam_sign_in, kind="default" if waiting else "accent",
                      surface=PANEL).pack(side="left", padx=(0, 8))
            if waiting:
                self._button(row, "Copy sign-in link", app.copy_sign_in_link).pack(side="left")
            info = ("Opens Steam's own sign-in page in your browser. The app only learns your "
                    "SteamID (and your public name and avatar), never your password. Then your "
                    "matches always know which player is you.")
        tk.Label(box, text=info, bg=PANEL, fg=DIM, anchor="w", justify="left", wraplength=640,
                 font=SMALL).pack(fill="x", pady=(10, 0))
        note, color = app.account_note
        if note:
            tk.Label(box, text=note, bg=PANEL, fg=color or DIM, anchor="w", justify="left",
                     wraplength=640, font=SMALL).pack(fill="x", pady=(6, 0))

    def _build_import(self, box):
        tk, app = self.tk, self.app
        cfg = matchhistory.import_settings(app.settings.read())
        tk.Label(box, text="Downloads the demos of your recent Valve matchmaking games (Premier, "
                           "Competitive, Wingman) by itself, so you don't have to. It asks the "
                           "Steam app on this PC, so Steam must be running and signed in to the "
                           "account you play on, and CS2 must be closed. While it asks (a few "
                           "seconds) Steam shows you as playing CS2. Valve deletes match demos "
                           "after about a month.",
                 bg=PANEL, fg=DIM, anchor="w", justify="left", wraplength=640,
                 font=SMALL).pack(fill="x", pady=(0, 10))
        self.import_auto = tk.BooleanVar(value=cfg["auto"])
        row = tk.Frame(box, bg=PANEL)
        row.pack(fill="x", pady=3)
        ui.Toggle(row, self.import_auto, command=self.on_import_toggle, surface=PANEL).pack(
            side="left")
        tk.Label(row, text="Check for new matches when the app starts and every hour",
                 bg=PANEL, fg=FG, font=("Segoe UI", 10)).pack(side="left", padx=(10, 0))
        row = tk.Frame(box, bg=PANEL)
        row.pack(fill="x", pady=(10, 0))
        self.import_btn = ui.Button(row, "Check now", app.import_matches, kind="accent",
                                    surface=PANEL)
        self.import_btn.pack(side="left", padx=(0, 10))
        self.import_status = tk.Label(row, text="", bg=PANEL, fg=DIM, anchor="w",
                                      justify="left", wraplength=500, font=SMALL)
        self.import_status.pack(side="left", fill="x", expand=True)
        self.helper_label = tk.Label(box, text="", bg=PANEL, fg=DIM, anchor="w",
                                     justify="left", wraplength=640, font=SMALL)
        self.helper_label.pack(fill="x", pady=(8, 0))

        # optional: older matches through Steam's match history API
        tk.Label(box, text="Older matches (optional)", bg=PANEL, fg=FG, anchor="w",
                 font=("Segoe UI Semibold", 10)).pack(fill="x", pady=(16, 2))
        tk.Label(box, text="Without these the app gets about your last 8 matches each time. "
                           "With them it also finds every match since the share code you "
                           "paste, through Steam's official match history. Get the "
                           "authentication code and a share code from Steam's CS2 help page, "
                           "and a Web API key from Steam (any domain name works, for example "
                           "localhost). They stay in this PC's settings file. The Web API "
                           "key alone also lets the match page's Unusual stats view show "
                           "each player's account age, Steam level, CS2 hours and bans.",
                 bg=PANEL, fg=DIM, anchor="w", justify="left", wraplength=640,
                 font=SMALL).pack(fill="x", pady=(0, 6))
        self.import_vars = {}
        for key, label, link, secret in (
                ("auth_code", "Game authentication code", matchhistory.AUTH_CODE_PAGE, True),
                ("known_code", "A recent match share code", matchhistory.AUTH_CODE_PAGE, False),
                ("api_key", "Steam Web API key", matchhistory.API_KEY_PAGE, True)):
            row = tk.Frame(box, bg=PANEL)
            row.pack(fill="x", pady=3)
            tk.Label(row, text=label, bg=PANEL, fg=FG, width=24, anchor="w",
                     font=("Segoe UI", 10)).pack(side="left")
            var = tk.StringVar(value=cfg[key])
            tk.Entry(row, textvariable=var, bg=BG, fg=FG, insertbackground=FG, relief="flat",
                     bd=6, highlightthickness=1, highlightbackground=BORDER,
                     highlightcolor=ACCENT, font=BODY, show="*" if secret else "").pack(
                side="left", fill="x", expand=True, padx=(0, 8))
            self._button(row, "Get it", lambda u=link: self.open_link(u)).pack(side="left")
            self.import_vars[key] = var
        row = tk.Frame(box, bg=PANEL)
        row.pack(fill="x", pady=(8, 0))
        self._button(row, "Save", self.save_import).pack(side="left", padx=(0, 10))
        self.import_save_note = tk.Label(row, text="", bg=PANEL, fg=DIM, anchor="w",
                                         font=SMALL)
        self.import_save_note.pack(side="left")
        self.refresh_import()

    @staticmethod
    def open_link(url):
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass

    def on_import_toggle(self):
        self._save_import_part(auto=bool(self.import_auto.get()))

    def _save_import_part(self, **changes):
        saved = self.app.settings.read().get("match_import")
        saved = dict(saved) if isinstance(saved, dict) else {}
        saved.update(changes)
        self.app.settings.update(match_import=saved)

    def save_import(self):
        values = {k: v.get().strip() for k, v in self.import_vars.items()}
        code = values["known_code"]
        if code:
            found = matchhistory.clean_share_code(code)
            if not found:
                self.import_save_note.config(text="The share code should look like CSGO-xxxxx-"
                                                  "xxxxx-xxxxx-xxxxx-xxxxx", fg=AMBER)
                return
            values["known_code"] = found
            self.import_vars["known_code"].set(found)
        self._save_import_part(**values)
        filled = sum(1 for v in values.values() if v)
        if filled == 3:
            note, color = "Saved. Press 'Check now' to look for older matches.", GREEN
        elif filled:
            note, color = "Saved. Older matches need all three filled in.", AMBER
        else:
            note, color = "Saved. Only your recent matches will be imported.", DIM
        self.import_save_note.config(text=note, fg=color)

    def refresh_import(self, quiet=False):
        """The status line of the match import (and its button)."""
        if not self.alive or not self.import_status.winfo_exists():
            return
        imp = self.app.importer
        job = imp.job
        if imp.busy():
            done, total = job["done"], job["total"]
            extra = (f"  ·  {done / 1e6:.0f} MB" + (f" of {total / 1e6:.0f} MB" if total else "")
                     if job["phase"] in ("download", "unpack", "helper") else "")
            text, color = job["text"] + extra, FG
            self.import_btn.config(text="Stop", kind="default")
        else:
            self.import_btn.config(text="Check now", kind="accent")
            message, tone = imp.last_result
            if message:
                mins = int((time.time() - imp.last_check) // 60)
                ago = ("just now" if mins < 1 else f"{mins} min ago" if mins < 60 else
                       f"{mins // 60} h ago")
                text = f"{message}  ({ago})"
                color = {"ok": GREEN, "warn": AMBER, "error": RED}.get(tone, DIM)
            else:
                text, color = "Not checked yet.", DIM
        if self.import_status.cget("text") != text:
            self.import_status.config(text=text, fg=color)
        if not quiet:
            helper = ("Steam helper: installed." if imp.helper.installed() else
                      "Steam helper: not downloaded yet. The first check downloads it (about "
                      "2 MB, the free boiler-writter helper from GitHub, also used by CS Demo "
                      "Manager).")
            self.helper_label.config(text=helper)

    def on_main_toggle(self):
        on = bool(self.main_on.get())
        self.app.settings.update(main_overlay=on)
        self.app.set_main_enabled(on)

    def on_flash_toggle(self):
        on = bool(self.flash_on.get())
        self.app.settings.update(moving_flash=on)
        self.app.set_flash_enabled(on)

    def on_keys_toggle(self):
        on = bool(self.keys_on.get())
        self.app.settings.update(keys_overlay=on)
        self.app.set_keys_enabled(on)

    # ---- building blocks
    def _section(self, title):
        tk = self.tk
        tk.Label(self.page, text=title.upper(), bg=BG, fg=DIM, anchor="w",
                 font=("Segoe UI Semibold", 8)).pack(fill="x", padx=PAD + 4, pady=(14, 6))
        card = ui.Card(self.page, surface=BG)
        card.pack(fill="x", padx=PAD)
        return card.body

    def _button(self, parent, text, command, width=None):
        return ui.Button(parent, text, command, min_width=(width or 0) * 7, surface=PANEL)

    # ---- page hooks
    def on_show(self):
        self.refresh_labels()

    def close(self):
        self.alive = False

    def refresh_labels(self):
        app = self.app
        current = app.current_hotkeys()
        for action, btn in self.key_buttons.items():
            if self.capturing != action:
                btn.config(text=current.get(action, "-"))
        state, folder = app.gsi_info()
        text, color = {
            "installed": (f"Set up. The connection file is in {folder}", GREEN),
            "outdated": (f"A different connection file is in {folder}. Press 'Set up CS2 "
                         f"connection' to replace it.", AMBER),
            "missing": (f"Not set up yet. It will be added to {folder}", AMBER),
            "nofolder": ("The CS2 folder was not found. Use 'Choose CS2 folder' and pick your "
                         "Counter-Strike Global Offensive folder.", RED),
        }[state]
        self.gsi_label.config(text=text, fg=color)
        cfg = app.folder_cfg
        folders = list(cfg.folders) if cfg else []
        if folders:
            ok = os.path.isdir(folders[0])
            self.folder_label.config(text=folders[0] + ("" if ok else "   (folder not found)"),
                                     fg=FG if ok else RED)
            extra = len(folders) - 1
            self.folder_note.config(
                text=f"Also watching {extra} extra folder(s) given when the app was started."
                if extra else "")
        else:
            self.folder_label.config(text="No folder set.", fg=AMBER)

    # ---- appearance
    def on_theme(self, value):
        self.app.set_theme(value)

    # ---- folder
    def change_folder(self):
        cfg = self.app.folder_cfg
        if not cfg:
            return
        start = cfg.folders[0] if cfg.folders else None
        path = self.app.filedialog.askdirectory(
            title="Choose the folder that holds your demos",
            initialdir=start if start and os.path.isdir(start) else None, mustexist=True)
        if path:
            cfg.set(path)
            self.folder_note.config(fg=GREEN, text="Saved. New demos in that folder are picked up "
                                                   "automatically.")
            self.refresh_labels()

    def use_default_folder(self):
        cfg = self.app.folder_cfg
        found = L.find_cs2_replays_folders()
        if not cfg:
            return
        if not found:
            self.folder_note.config(fg=AMBER, text="The CS2 replays folder was not found. Use "
                                                   "'Change folder' to pick it yourself.")
            return
        cfg.set(found[0])
        self.folder_note.config(fg=GREEN, text="Using the CS2 replays folder.")
        self.refresh_labels()

    # ---- CS2 connection
    def setup_gsi(self):
        ok, message = self.app.install_gsi()
        self.gsi_note.config(fg=GREEN if ok else RED, text=message)
        self.refresh_labels()

    def choose_cs2(self):
        ok, message = self.app.choose_cs2_folder()
        self.gsi_note.config(fg=GREEN if ok else RED, text=message)
        self.refresh_labels()

    # ---- hotkeys
    def start_capture(self, action):
        self.capturing = action
        btn = self.key_buttons[action]
        btn.config(text="Press the new keys ...")
        btn.focus_set()
        self.key_status[action].config(fg=DIM, text="")

    def cancel_capture(self, action):
        if self.capturing == action:
            self.capturing = None
            self.refresh_labels()

    def on_key(self, event, action):
        if self.capturing != action:
            return None
        if event.keysym == "Escape":
            self.cancel_capture(action)
            return "break"
        text, error = hotkey_from_event(event.keysym, event.state)
        if error:
            self.key_status[action].config(fg=RED, text=error)
        elif text:
            self.capturing = None
            self.set_hotkey(action, text)
        return "break"

    def reset_key(self, action):
        self.set_hotkey(action, self.app.hotkey_defaults[action])

    def set_hotkey(self, action, text):
        status = self.app.change_hotkey(action, text)
        ok, message = status
        self.key_status[action].config(fg=GREEN if ok else RED, text=message)
        self.refresh_labels()


def page_header(tk, parent, title, subtitle=""):
    """The big title of a page with a grey line under it. Returns the frame on the right of the
    title, for the page's buttons."""
    row = tk.Frame(parent, bg=BG)
    row.pack(fill="x", padx=PAD, pady=(20, 14))
    right = tk.Frame(row, bg=BG)  # packed first, so the buttons keep their room
    right.pack(side="right", anchor="s")
    text = tk.Frame(row, bg=BG)
    text.pack(side="left", fill="x", expand=True)
    tk.Label(text, text=title, bg=BG, fg=FG, font=TITLE, anchor="w").pack(fill="x")
    right.subtitle = tk.Label(text, text=subtitle, bg=BG, fg=DIM, font=SUB, anchor="w",
                              justify="left")
    def rewrap(e):
        # Only while the page is on screen: on a hidden page the width comes from the text
        # itself, so a new wrap width changed the width again and the two kept bouncing
        # (hundreds of times a second, which made the whole window lag).
        want = max(200, e.width)
        if right.subtitle.winfo_viewable() and int(right.subtitle.cget("wraplength")) != want:
            right.subtitle.config(wraplength=want)
    text.bind("<Configure>", rewrap)
    if subtitle:
        right.subtitle.pack(fill="x")
    return right


def table_card(tk, parent):
    """A rounded card that fills the rest of the page, for a table. Returns its body frame."""
    card = ui.Card(parent, pad=10, fill=True, surface=BG)
    card.pack(fill="both", expand=True, padx=PAD)
    return card.body


AUTO_IMPORT_EVERY = 3600  # seconds between automatic match imports


def cs2_install_dirs():
    """CS2's install folders (the cfg folder is <CS2>/game/csgo/cfg)."""
    try:
        return [os.path.dirname(os.path.dirname(os.path.dirname(c)))
                for c in L.find_cs2_cfg_folders()]
    except Exception:
        return []


def steam_account(settings):
    """The account you signed in with ("Sign in through Steam"): {'steamid', 'name',
    'avatar_file'}, or None."""
    acc = settings.read().get("steam_account")
    if isinstance(acc, dict) and isinstance(acc.get("steamid"), str) and acc["steamid"].isdigit():
        return acc
    return None


def my_steam_ids(settings):
    """Your SteamIDs: the account you signed in with first, then the ones CS2 reported before
    (saved in settings), then the accounts that have signed in to Steam on this PC."""
    acc = steam_account(settings)
    signed = [acc["steamid"]] if acc else []
    saved = [i for i in settings.read().get("my_steamids") or [] if isinstance(i, str)]
    try:
        found = matchinfo.local_steam_ids(L.steam_roots())
    except Exception:
        found = []
    return list(dict.fromkeys(signed + saved + found))


def fmt_date(ts):
    if not ts:
        return ""
    t = time.localtime(ts)
    return f"{time.strftime('%b', t)} {t.tm_mday}, {time.strftime('%H:%M', t)}"


def card_status(e, active, only):
    st = e["state"]
    if st == "checking":
        return "Checking", "DIM"
    if st == "available":
        return "Not read yet", "DIM"
    if st == "queued":
        return "Waiting to read", "BLUE"
    if st == "reading":
        t = fmt_time(time.time() - (e["started"] or time.time()))
        return f"Reading {e['step']}/{L.TOTAL_STEPS}  {t}", "AMBER"
    if st == "ready":
        if active and os.path.abspath(active) == e["path"]:
            return "Overlay active", "ACCENT"
        if only:
            name = only[1] if len(only[1]) <= 14 else only[1][:13] + "..."
            return f"One player: {name}", "AMBER"
        return "Ready", "GREEN"
    if st == "error":
        return "Error", "RED"
    return "Can't use", "RED"


def card_view(e, active, cache_root, my_ids):
    """Everything one match card shows, as a plain dict (the card redraws when it changes)."""
    only = None
    out_dir = None
    try:
        out_dir = L.cache_dir_for(cache_root, e["path"])
    except OSError:
        pass
    if e["state"] == "ready" and out_dir:
        only = gundata.demo_single_player(out_dir)
    info = e.get("summary")
    map_name = (info or {}).get("map") or e.get("map") or ""
    view = {"path": e["path"], "name": e["name"], "map": map_name,
            "map_label": matchinfo.map_label(map_name),
            "status": card_status(e, active, only),
            "side": fmt_size(e["size"]) if e.get("size") else ""}
    when = fmt_date(e.get("mtime"))

    if e["state"] in ("error", "invalid", "missing"):
        view.update(headline="Couldn't use this demo", headline_tone="RED",
                    line2=(e.get("error") or e["state"])[:70], line2_tone="RED")
        return view
    if not info:
        failed = e.get("summary_failed")
        view.update(headline="No match result" if failed else "Loading match result ...",
                    headline_tone="DIM",
                    line2=f"{when}  ·  {failed[:50]}" if failed else when)
        return view

    sid = matchinfo.pick_player(info, my_ids, only[0] if only else None)
    r = matchinfo.result_for(info, sid)
    bits = [when]
    minutes = round((info.get("duration") or 0) / 60)
    if minutes:
        bits.append(f"{minutes} min")
    p = r["player"]
    if p and sid not in my_ids:
        bits.append(f"as {p['name']}")
    elif not p and my_ids:
        bits.append("you're not in this match")
    view["line2"] = "  ·  ".join(b for b in bits if b)
    if r["rounds"]:
        view["score"] = (r["mine"], r["theirs"])
        view["result"] = r["result"]
    else:
        view.update(headline="No rounds played", headline_tone="DIM")
    if p:
        k, d, a = p["k"], p["d"], p["a"]
        tone = "GREEN" if k > d else "RED" if k < d else None
        stats = [("K / D / A", f"{k} / {d} / {a}", tone)]
        if r["rounds"]:
            stats.append(("ADR", str(round(p["dmg"] / r["rounds"])), None))
        stats.append(("HS %", f"{round(100 * p['hs'] / k)}%" if k else "-", None))
        hits = matchinfo.hit_rate(out_dir, sid) if (out_dir and e["state"] == "ready") else None
        stats.append(("Hit rate", f"{round(100 * hits[0] / hits[1])}%" if hits else "-", None))
        moving = None
        if out_dir and e["state"] == "ready":
            try:  # bad moments: bursts with a bullet fired while moving (badmoments.py)
                bad = badmoments.read(out_dir, os.path.join(cache_root, "weapon_speeds.json"))
                if bad is not None:
                    moving = badmoments.counts(bad).get(sid, {}).get("moving", 0)
            except Exception as exc:
                print(f"could not count the bad moments: {exc}")
        view["moving"] = moving
        kind = p.get("rank_kind") or info.get("ranked")
        if kind and (p.get("rank") or p.get("rank_after")):
            view["rank"] = (kind, p.get("rank") or 0, p.get("rank_after") or 0,
                            p.get("rank_change") or 0)
        view["stats"] = stats
        view["raw"] = {"k": k, "d": d, "dmg": p["dmg"], "rounds": r["rounds"],
                       "hits": hits[0] if hits else 0, "shots": hits[1] if hits else 0}
    return view


def tile_values(views):
    """The numbers of the summary tiles, over the demos that have a result for you."""
    played = [v for v in views if v.get("result")]
    raw = [v["raw"] for v in views if v.get("raw")]
    w, l, t = (sum(1 for v in played if v["result"] == x) for x in ("win", "loss", "tie"))
    out = {"matches": str(len(views)), "record": f"{w}W  {l}L" + (f"  {t}T" if t else "")
           if played else "no results yet"}
    if played:
        rate = 100 * w / len(played)
        out.update(winrate=f"{rate:.0f}%", winrate_note=f"over {len(played)} matches",
                   winrate_tone="GREEN" if rate > 50 else "RED" if rate < 50 else None)
    else:
        out.update(winrate="-", winrate_note="", winrate_tone=None)
    k, d = sum(r["k"] for r in raw), sum(r["d"] for r in raw)
    if raw:
        kd = k / d if d else float(k)
        out.update(kd=f"{kd:.2f}", kd_note=f"{k} K  {d} D",
                   kd_tone="GREEN" if kd > 1 else "RED" if kd < 1 else None)
    else:
        out.update(kd="-", kd_note="", kd_tone=None)
    rounds = sum(r["rounds"] for r in raw)
    out["adr"] = f"{sum(r['dmg'] for r in raw) / rounds:.0f}" if rounds else "-"
    shots = sum(r["shots"] for r in raw)
    hits = sum(r["hits"] for r in raw)
    out["hit"] = f"{100 * hits / shots:.0f}%" if shots else "-"
    out["hit_note"] = f"{hits} / {shots} shots" if shots else "from read demos"
    return out


def record_text(views):
    """'12 wins  ·  7 losses  ·  1 tie' over the demos in the list that have a result."""
    results = [v.get("result") for v in views if v.get("result")]
    if not results:
        return "Match history"
    w, l, t = (results.count(x) for x in ("win", "loss", "tie"))
    parts = [f"{w} win{'s' if w != 1 else ''}", f"{l} loss{'es' if l != 1 else ''}"]
    if t:
        parts.append(f"{t} tie{'s' if t != 1 else ''}")
    return "Match history   " + "  ·  ".join(parts)


class AppWindow:
    """The main window: a sidebar on the left and one page at a time on the right."""

    def __init__(self, root, manager, hub, launcher, settings, hotkeys, dnd_files=None,
                 folder_cfg=None, hotkey_defaults=None):
        from cs2overlay.ui import qtk as tk
        from cs2overlay.ui.qtk import ttk, filedialog
        self.tk, self.ttk, self.filedialog = tk, ttk, filedialog
        self.root, self.manager, self.hub, self.launcher = root, manager, hub, launcher
        self.settings, self.hotkeys, self.dnd_files = settings, hotkeys, dnd_files
        self.folder_cfg = folder_cfg
        self.hotkey_defaults = dict(hotkey_defaults or L.HOTKEY_DEFAULTS)
        self.shell, self.pages, self.nav = None, {}, {}
        self.page_name = "demos"
        self.setup_done = bool(self.settings.read().get("setup_done"))
        self.setup_later = False  # "Later" pressed in the setup popup (until the next start)
        self.setup_popup = None
        self.my_ids = my_steam_ids(settings)
        self.steam_login = None      # a sign-in that is waiting for the browser
        self.profile_job = None      # fetching the name and avatar in the background
        self.account_note = ("", None)
        # matchmaking games from Steam (see steam/matchhistory.py)
        self.importer = matchhistory.Importer(
            manager.cache_root, self._download_for_import,
            lambda: (self.account() or {}).get("steamid"), cs2_dirs_fn=cs2_install_dirs,
            log=L.log)
        self.import_reported = True
        self.next_auto_import = time.time() + 20  # the first automatic check, after start-up

        root.title("Postround")  # shown on the taskbar; hidden in the title bar (hide_caption)
        root.geometry("1120x700")
        root.minsize(1000, 600)
        root.report_callback_exception = lambda *a: traceback.print_exception(*a)
        try:
            self.build()
        except Exception:
            traceback.print_exc()
            raise
        self.refresh()

    # ---- look
    def _apply_style(self):
        ttk, tk = self.ttk, self.tk
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])  # no border
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG,
                        rowheight=34, borderwidth=0, relief="flat", font=BODY)
        style.configure("Treeview.Heading", background=PANEL, foreground=DIM,
                        font=("Segoe UI Semibold", 8), borderwidth=0, relief="flat",
                        padding=(8, 8))
        style.map("Treeview", background=[("selected", SELECT)], foreground=[("selected", FG)])
        style.map("Treeview.Heading", background=[("active", PANEL)])
        style.configure("Horizontal.TProgressbar", troughcolor=BTN, background=ACCENT,
                        borderwidth=0, thickness=6, lightcolor=ACCENT, darkcolor=ACCENT,
                        bordercolor=BTN)
        style.layout("Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {
            "sticky": "ns", "children": [("Vertical.Scrollbar.thumb",
                                          {"expand": "1", "sticky": "nswe"})]})])
        thumb = ui.mix(PANEL, DIM, 0.4)
        style.configure("Vertical.TScrollbar", background=thumb, troughcolor=PANEL,
                        borderwidth=0, width=8, relief="flat", bordercolor=PANEL,
                        lightcolor=thumb, darkcolor=thumb, arrowsize=8, gripcount=0)
        style.map("Vertical.TScrollbar", background=[("active", DIM)])

    def build(self, page=None):
        """(Re)creates everything inside the window. The overlay is a separate window and is
        not touched."""
        tk = self.tk
        for p in self.pages.values():
            p.close()
        self.match_page = None  # destroyed with the shell
        if self.shell is not None:
            self.shell.destroy()
        self.pages, self.nav = {}, {}
        self.root.configure(bg=BG)
        ui.style_titlebar(self.root, THEME == "dark", caption=SIDEBAR, text=DIM, border=BORDER)
        self._apply_style()

        shell = self.shell = tk.Frame(self.root, bg=BG)
        shell.pack(fill="both", expand=True)

        side = tk.Frame(shell, bg=SIDEBAR, width=220)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        tk.Frame(shell, bg=BORDER, width=1).pack(side="left", fill="y")  # thin divider
        # Postround wordmark across the top of the sidebar (one picture per theme, drawn on
        # the sidebar colour), version under it. If it is missing: small icon + the name.
        self._header_img = load_picture(f"app_header_{THEME}.png")
        if self._header_img is not None:
            hh = self._header_img.height()
            brand = tk.Canvas(side, height=hh + 40, bg=SIDEBAR, bd=0, highlightthickness=0)
            brand.pack(fill="x")
            brand.create_image(0, 14, image=self._header_img, anchor="nw")
            brand.create_text(16, hh + 26, text=f"Demo review  \u00b7  v{paths.APP_VERSION}",
                              anchor="w", fill=DIM, font=SMALL)
        else:
            brand = tk.Canvas(side, height=72, bg=SIDEBAR, bd=0, highlightthickness=0)
            brand.pack(fill="x")
            self._logo_img = load_picture("app_logo.png")
            if self._logo_img is not None:
                brand.create_image(38, 38, image=self._logo_img)
            else:
                ui.draw_icon(brand, "logo", 38, 38, ACCENT, size=34)
            brand.create_text(64, 30, text="Postround", anchor="w", fill=FG,
                              font=("Segoe UI Semibold", 11))
            brand.create_text(64, 48, text=f"v{paths.APP_VERSION}", anchor="w", fill=DIM,
                              font=SMALL)
        tk.Label(side, text="MENU", bg=SIDEBAR, fg=DIM, anchor="w",
                 font=("Segoe UI Semibold", 8)).pack(fill="x", padx=22, pady=(10, 6))
        for key, label in PAGES:
            item = ui.NavItem(side, label, lambda k=key: self.show(k), icon=PAGE_ICONS[key])
            item.pack(fill="x", pady=1)
            self.nav[key] = item

        bottom = tk.Frame(side, bg=SIDEBAR)
        bottom.pack(side="bottom", fill="x", padx=16, pady=18)
        self.conn = tk.Label(bottom, text="", bg=SIDEBAR, anchor="w",
                             font=("Segoe UI Semibold", 9))
        self.conn.pack(side="bottom", fill="x", pady=(12, 0))
        # Move overlay lives in Settings (and on its hotkey); the sidebar asks for feedback
        ui.Button(bottom, "Send feedback", self.send_feedback, surface=SIDEBAR,
                  min_width=170).pack(side="bottom", fill="x")
        self.account_box = tk.Frame(bottom, bg=SIDEBAR)  # Steam sign-in / your name
        self.account_box.pack(side="bottom", fill="x", pady=(0, 14))

        content = self.content = tk.Frame(shell, bg=BG)
        content.pack(side="left", fill="both", expand=True)

        self.pages = {
            "demos": self._build_demos(content),
            "players": playerstats.PlayerStatsPage(
                content, self.player_demos, lambda: self.my_ids,
                os.path.join(self.manager.cache_root, "weapon_speeds.json"),
                on_open=self.open_from_stats, date_fn=fmt_date),
            "settings": SettingsPage(content, self),
        }
        self.current_page = None
        self.show(page or self.page_name)
        self.update_account()
        self.setup_popup = None
        if not self.setup_done and not self.setup_later:
            self.root.after(400, self.show_setup)
        # build the Player stats page once in a quiet moment, so the first visit is instant
        self.root.after(2500, self._prepare_players)

    def _prepare_players(self):
        page = self.pages.get("players")
        if page is None or self.page_name == "players" or not page.alive:
            return
        try:
            page.refresh()
        except Exception:
            traceback.print_exc()

    # ---- Steam account ("Sign in through Steam", see steamlogin.py)
    def account(self):
        return steam_account(self.settings)

    def steam_sign_in(self):
        """Opens Steam's sign-in page in the browser. Pressing again while waiting cancels."""
        if self.steam_login and not self.steam_login.finished:
            self.steam_login.cancel()
            return
        try:
            self.steam_login = steamlogin.SteamLogin()
            self.steam_login.start()
        except OSError as exc:
            self.steam_login = None
            self.set_account_note(f"Could not start the sign-in ({exc})", RED)
            return
        self.set_account_note("Steam's sign-in page is open in your browser. Sign in there, "
                              "then come back here. (No browser? Press 'Copy sign-in link' "
                              "and paste it into one.)", DIM)
        self.update_account()

    def copy_sign_in_link(self):
        login = self.steam_login
        if login and not login.finished and login.url:
            self.root.clipboard_clear()
            self.root.clipboard_append(login.url)
            self.set_account_note("Link copied. Paste it into your browser's address bar.",
                                  GREEN)

    def steam_sign_out(self):
        acc = self.account()
        self.settings.update(steam_account=None)
        if acc and acc.get("avatar_file"):
            try:
                os.remove(acc["avatar_file"])
            except OSError:
                pass
        self.my_ids[:] = my_steam_ids(self.settings)  # an account found on this PC stays "you"
        self.set_account_note("Signed out.", DIM)
        self.update_account()

    def check_steam_login(self):
        """Called by refresh(): saves the account once the browser sign-in is done, then
        fetches the name and avatar in the background."""
        login = self.steam_login
        if login and login.finished:
            self.steam_login = None
            if login.steamid:
                old = self.account() or {}
                keep = old if old.get("steamid") == login.steamid else {}
                acc = {"steamid": login.steamid, "name": keep.get("name", ""),
                       "avatar_file": keep.get("avatar_file")}
                self.settings.update(steam_account=acc)
                self.my_ids[:] = my_steam_ids(self.settings)
                self.set_account_note("Signed in. Your matches now use this account as 'you'.",
                                      GREEN)
                self.start_profile_fetch(login.steamid)
                try:
                    self.root.deiconify()
                    self.root.lift()
                except Exception:
                    pass
            elif login.error and login.error != "Cancelled":
                self.set_account_note(login.error, RED if "failed" in login.error else AMBER)
            else:
                self.set_account_note("", DIM)
            self.update_account()
        job = self.profile_job
        if job and job["finished"]:
            self.profile_job = None
            acc = self.account()
            info = job["result"] or {}
            if acc and acc["steamid"] == job["steamid"]:
                if info.get("name"):
                    acc["name"] = info["name"]
                if info.get("avatar_file"):
                    acc["avatar_file"] = info["avatar_file"]
                self.settings.update(steam_account=acc)
                self.update_account()

    def start_profile_fetch(self, steamid):
        job = self.profile_job = {"steamid": steamid, "finished": False, "result": None}

        def work():
            try:
                job["result"] = steamlogin.fetch_profile(steamid, self.manager.cache_root)
            except Exception:
                traceback.print_exc()
            job["finished"] = True
        threading.Thread(target=work, daemon=True).start()

    def set_account_note(self, text, color):
        self.account_note = (text, color)
        page = self.pages.get("settings")
        if page is not None and hasattr(page, "refresh_account"):
            page.refresh_account()

    def draw_avatar(self, parent, acc, size, surface):
        """A round avatar (with Pillow) or a circle with the first letter of the name."""
        tk = self.tk
        cv = tk.Canvas(parent, width=size, height=size, bg=surface, bd=0, highlightthickness=0)
        img = steamlogin.avatar_image(acc.get("avatar_file"), size)
        if img is not None:
            cv.create_image(size // 2, size // 2, image=img)
            cv.image = img  # keep it alive
        else:
            cv.create_oval(1, 1, size - 1, size - 1, fill=ACCENT, outline="")
            letter = (acc.get("name") or "?").strip()[:1].upper() or "?"
            cv.create_text(size // 2, size // 2, text=letter, fill=ON_ACCENT,
                           font=("Segoe UI Semibold", max(9, size // 3)))
        return cv

    def update_account(self):
        """Redraws the account part of the sidebar (and the Settings section)."""
        tk = self.tk
        box = getattr(self, "account_box", None)
        if box is None or not box.winfo_exists():
            return
        for w in box.winfo_children():
            w.destroy()
        acc = self.account()
        waiting = self.steam_login is not None and not self.steam_login.finished
        if acc and not waiting:
            row = tk.Frame(box, bg=SIDEBAR, cursor="hand2")
            row.pack(fill="x")
            av = self.draw_avatar(row, acc, 34, SIDEBAR)
            av.pack(side="left")
            text = tk.Frame(row, bg=SIDEBAR)
            text.pack(side="left", fill="x", expand=True, padx=(10, 0))
            name = acc.get("name") or "Steam account"
            tk.Label(text, text=name, bg=SIDEBAR, fg=FG, anchor="w",
                     font=("Segoe UI Semibold", 10)).pack(fill="x")
            tk.Label(text, text="Signed in with Steam", bg=SIDEBAR, fg=DIM, anchor="w",
                     font=SMALL).pack(fill="x")
            for w in (row, av, text, *text.winfo_children()):
                w.bind("<Button-1>", lambda e: self.show("settings"))
        else:
            ui.Button(box, "Cancel sign-in" if waiting else "Sign in through Steam",
                      self.steam_sign_in, kind="default" if waiting else "accent",
                      surface=SIDEBAR, min_width=170).pack(fill="x")
        page = self.pages.get("settings")
        if page is not None and hasattr(page, "refresh_account"):
            page.refresh_account()

    # ---- the Player stats page
    def player_demos(self):
        """[(entry, cache folder)] of the demos that are read (for the Player stats page)."""
        out = []
        for e in self.manager.snapshot():
            if e["state"] != "ready":
                continue
            try:
                out.append((e, L.cache_dir_for(self.manager.cache_root, e["path"])))
            except OSError:
                pass
        return out

    def open_from_stats(self, path):
        self.show("demos")
        self.root.after(30, lambda: self.open_match(path))

    # ---- the match page (covers the Demos page when a card is clicked)

    SLIDE_MS = 260  # the match page sliding in and out
    FADE_MS = 160   # switching pages in the sidebar

    def open_match(self, path):
        if getattr(self, "match_page", None) is not None:
            return  # one is open or still sliding in
        entry = next((e for e in self.manager.snapshot() if e["path"] == path), None)
        if entry is None:
            return
        try:
            out_dir = L.cache_dir_for(self.manager.cache_root, path)
        except OSError:
            out_dir = None
        page = matchpage.MatchPage(
            self.content, entry, out_dir, self.my_ids,
            os.path.join(self.manager.cache_root, "map_images"), on_back=self.close_match,
            on_use=self.use_selected, date_text=fmt_date(entry.get("mtime")))
        self.match_page = page

        def put_in_place():
            page.place(relx=0, rely=0, relwidth=1, relheight=1)
            page.lift()
        # Slides in from the right. Qt animates two still pictures of the pages (see
        # qtk.transition), so the real widgets never move and nothing tears.
        def draw_banner_now():  # so the slide shows the map picture from the first frame
            if getattr(page, "_banner_after", None) is not None:
                page.after_cancel(page._banner_after)
                page._banner_now()
        self.tk.transition(self.content, put_in_place, "push", self.SLIDE_MS,
                           prepare=draw_banner_now)
        self.cards.pause(True)  # the cards under the match page stop redrawing

    def close_match(self, animate=True):
        page = getattr(self, "match_page", None)
        if page is None:
            return
        self.match_page = None
        self.cards.pause(False)
        if animate:
            self.tk.transition(self.content, page.destroy, "pop", self.SLIDE_MS)
        else:
            page.destroy()
        self.root.after_idle(self._refresh_quietly)

    def show(self, name):
        if name not in self.pages:
            name = "demos"
        if self.current_page is None or not self.root.winfo_viewable():
            self._show_now(name)
        elif self.current_page is not self.pages[name] or self.match_page is not None:
            self.tk.transition(self.content, lambda: self._show_now(name), "fade", self.FADE_MS)
        else:
            self._show_now(name)
        if name == "demos":  # its cards were not kept up to date while it was hidden
            self.root.after_idle(self._refresh_quietly)

    def _show_now(self, name):
        self.close_match(animate=False)
        if self.current_page is not None:
            self.current_page.win.pack_forget()
        self.page_name = name
        page = self.current_page = self.pages[name]
        page.win.pack(fill="both", expand=True)
        for key, item in self.nav.items():
            item.set_active(key == name)
        page.on_show()

    def _refresh_quietly(self):
        try:
            self._refresh()
        except Exception:
            traceback.print_exc()

    def set_theme(self, name):
        if name == THEME or name not in THEMES:
            return
        apply_theme(name)
        self.settings.update(theme=name)
        self.root.after(20, lambda: self.build("settings"))

    # ---- the Demos page
    def _build_demos(self, parent):
        tk = self.tk
        f = tk.Frame(parent, bg=BG)
        actions = page_header(tk, f, "Demos", "Your matches, newest first")
        self.subtitle = actions.subtitle
        for text, cmd, kind in (("Use in overlay", self.use_selected, "accent"),
                                ("Remove", self.remove_selected, "default"),
                                ("Browse ...", self.browse, "default"),
                                ("Import matches", self.import_matches, "default"),
                                ("Scan for demos", self.scan_now, "default")):
            ui.Button(actions, text, cmd, kind=kind, surface=BG).pack(side="right", padx=(8, 0))

        # summary tiles over the demos that have a result
        tiles = tk.Frame(f, bg=BG)
        tiles.pack(fill="x", padx=PAD, pady=(0, 12))
        self.tiles = {}
        for i, (key, label) in enumerate((("matches", "Matches"), ("winrate", "Win rate"),
                                          ("kd", "K/D"), ("adr", "ADR"), ("hit", "Hit rate"))):
            tile = ui.StatTile(tiles, label, surface=BG)
            tile.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 6, 0))
            tiles.grid_columnconfigure(i, weight=1, uniform="tiles")
            self.tiles[key] = tile

        # drop zone, at the bottom of the page (packed further down); it also shows reading progress
        self.bottom = tk.Frame(f, bg=BG)
        self.drop = ui.DropZone(self.bottom, command=self.browse, surface=BG)
        self.flash_msg = None  # (text, colour, until): a short message shown in the drop zone
        self.drag_over = False
        self.link_job = None  # the demo link being downloaded (see start_link)
        dnd = self.dnd_files
        self.idle_text = ("Drop a CS2 demo (.dem) or a demo link here, or click to choose a file"
                          if dnd else
                          "Click here to choose a CS2 demo (.dem)    (for drag and drop, "
                          "run once:  py -3.12 -m pip install PySide6)")
        self.drop.config(text=self.idle_text)
        self.drop.pack(fill="x")

        # paste a demo download link (Valve replay .dem.bz2, FACEIT, ...) instead of a file
        lrow = tk.Frame(self.bottom, bg=BG)
        lrow.pack(fill="x", pady=(8, 0))
        tk.Label(lrow, text="Or paste a demo link:", bg=BG, fg=DIM, font=SMALL).pack(side="left")
        self.link_var = tk.StringVar()
        self.link_entry = tk.Entry(lrow, textvariable=self.link_var, bg=PANEL, fg=FG,
                                   insertbackground=FG, relief="flat", bd=6,
                                   highlightthickness=1, highlightbackground=BORDER,
                                   highlightcolor=ACCENT, font=BODY)
        self.link_entry.pack(side="left", fill="x", expand=True, padx=8)
        self.link_entry.bind("<Return>", lambda e: self.link_button_pressed())
        self.link_btn = ui.Button(lrow, "Download", self.link_button_pressed, kind="accent",
                                  surface=BG, font=SMALL, pady=5, min_width=96)
        self.link_btn.pack(side="right")
        # Ctrl+V anywhere on the Demos page (outside a text box) takes a link from the clipboard
        self.root.bind_all("<Control-v>", self.paste_link, add="+")
        self.root.bind_all("<Control-V>", self.paste_link, add="+")
        if dnd:
            types = [dnd, "DND_Text"]  # files, or a link dragged from the browser
            self.drop.drop_target_register(*types)
            self.drop.dnd_bind("<<Drop>>", self.on_drop)
            self.drop.dnd_bind("<<DropEnter>>", lambda e: self._drag(True))
            self.drop.dnd_bind("<<DropLeave>>", lambda e: self._drag(False))

        # watched folder (changed in Settings)
        frow = self.folder_row = tk.Frame(f, bg=BG)
        frow.pack(fill="x", padx=PAD, pady=(0, 4))
        self.folder_label = tk.Label(frow, text="", bg=BG, fg=DIM, anchor="w",
                                     font=("Segoe UI", 9))
        self.folder_label.pack(side="left", fill="x", expand=True)
        ui.Button(frow, "Change in Settings", lambda: self.show("settings"), kind="ghost",
                  surface=BG, font=SMALL, pady=4).pack(side="right")

        # match history: one card per demo, newest first
        self.record = tk.Label(f, text="", bg=BG, fg=DIM, anchor="w",
                               font=("Segoe UI Semibold", 8))
        self.record.pack(fill="x", padx=PAD + 4, pady=(4, 6))
        images = os.path.join(self.manager.cache_root, "map_images")
        try:
            os.makedirs(images, exist_ok=True)  # own map pictures go here (see matchcards.py)
        except OSError:
            pass
        self.cards = matchcards.CardList(f, on_open=self.open_match,
                                         on_delete=self.remove_path,
                                         images_dir=images, on_menu=self.card_menu)

        # the drop zone stays at the bottom; the list gets the room that is left
        self.bottom.pack(side="bottom", fill="x", padx=PAD, pady=(10, 18))
        self.cards.pack(fill="both", expand=True, padx=PAD)
        return Page(f)

    # ---- CS2 connection file
    def gsi_target(self):
        """The CS2 cfg folder to use: the one the user picked, else the one found through Steam."""
        saved = self.settings.read().get("cs2_cfg_dir")
        if isinstance(saved, str) and os.path.isdir(saved):
            return saved
        found = L.find_cs2_cfg_folders()
        return found[0] if found else None

    def gsi_info(self):
        """(state, folder): installed / outdated / missing / nofolder. Checked every few seconds."""
        now = time.time()
        cached = getattr(self, "_gsi_cache", None)
        if cached and now - cached[0] < 3:
            return cached[1]
        folder = self.gsi_target()
        info = ("nofolder", None) if not folder else (L.gsi_status(folder), folder)
        self._gsi_cache = (now, info)
        return info

    def install_gsi(self):
        """Writes the connection file. Returns (ok, message)."""
        folder = self.gsi_target()
        self._gsi_cache = None
        if not folder:
            return False, "The CS2 folder was not found. Use 'Choose CS2 folder' first."
        try:
            L.install_gsi_config(folder)
        except OSError as exc:
            return False, f"Could not write the file ({exc.strerror}). Try 'Choose CS2 folder'."
        return True, "Done. Restart CS2 so it picks up the new file."

    def choose_cs2_folder(self):
        path = self.filedialog.askdirectory(
            title="Choose your Counter-Strike Global Offensive folder (or its csgo\\cfg folder)",
            mustexist=True)
        if not path:
            return False, "Nothing chosen."
        cfg = L.normalize_cfg_choice(path)
        if not cfg:
            return False, ("That folder has no game\\csgo\\cfg inside it. Pick the "
                           "'Counter-Strike Global Offensive' folder in Steam's steamapps\\common.")
        self.settings.update(cs2_cfg_dir=cfg)
        return self.install_gsi()

    # ---- hotkeys
    def current_hotkeys(self):
        cur = dict(self.hotkeys.current)
        return {a: cur.get(a) or self.hotkey_defaults.get(a, "-") for a in L.HOTKEY_ACTIONS}

    def change_hotkey(self, action, text):
        """Tries a new key for one action. Returns (ok, message for the settings page)."""
        wanted = self.current_hotkeys()
        wanted[action] = text
        try:
            key = L.parse_hotkey(text)
        except ValueError as exc:
            return False, f"Can't use {text}: {exc}"
        for other, other_text in wanted.items():
            if other != action and L.parse_hotkey(other_text) == key:
                return False, (f"{text} is already used for "
                               f"'{ACTION_LABELS[other]}' - pick another key")
        if L.HotkeyManager.validate(wanted):
            return False, "Can't use that key"
        result = self.hotkeys.apply(wanted)
        ok, message = result.get(action, (False, "not changed"))
        # remember what is really active now
        active = self.current_hotkeys()
        self.settings.update(hotkeys=active)
        if ok:
            return True, f"Saved: {active[action]}"
        return False, message or "Could not change this key"

    # ---- actions
    # ---- first-run setup popup (shown over the window until the three steps have worked)
    SETUP_STEPS = (
        ("gsi", "Connect CS2",
         "Adds one small file to CS2's cfg folder so CS2 can tell the app what you watch."),
        ("folder", "Choose your demo folder",
         "Where CS2 saves your match demos. The app reads new ones by itself."),
        ("conn", "Open a demo in CS2",
         "Restart CS2 (it reads the new file when it starts), then open any demo "
         "(Watch > Your Matches). This step turns green when CS2 talks to the app."),
    )

    def setup_states(self):
        gsi_state = self.gsi_info()[0]
        folders_now = list(self.folder_cfg.folders) if self.folder_cfg else []
        return {
            "gsi": gsi_state == "installed",
            "folder": bool(folders_now) and os.path.isdir(folders_now[0]),
            "conn": time.time() - self.hub.last_update < 12,
        }

    def show_setup(self):
        """Opens the setup popup (also from Settings > Show setup again)."""
        tk = self.tk
        if self.shell is None or (self.setup_popup is not None
                                  and self.setup_popup.winfo_exists()):
            return
        self.setup_later = False
        if self.setup_done:  # opened again from Settings: start the checks over
            self.setup_seen = set()
        self.setup_finishing = False
        # a dark see-through layer over the whole window, with the setup card in the middle
        scrim = self.setup_popup = tk.Frame(self.shell, bg="#A0000000")
        scrim._CACHE_PAINT = False  # draw see-through over the page instead of replacing it
        scrim.place(relx=0, rely=0, relwidth=1, relheight=1)
        scrim.lift()
        box = ui.Card(scrim, surface="#00000000")
        box._CACHE_PAINT = False
        box.place(relx=0.5, rely=0.5, anchor="center", width=620)
        body = box.body
        tk.Label(body, text="Set up Postround", bg=PANEL, fg=FG, anchor="w",
                 font=("Segoe UI Semibold", 16)).pack(fill="x")
        tk.Label(body, text="Three quick steps, then this goes away by itself.", bg=PANEL,
                 fg=DIM, anchor="w", font=BODY).pack(fill="x", pady=(2, 12))
        self.setup_rows = {}
        actions = {
            "gsi": [("Set up", self.setup_connect, "accent")],
            "folder": [("Use CS2 replays", self.setup_default_folder, "accent"),
                       ("Choose ...", self.setup_choose_folder, "default")],
            "conn": [],
        }
        for i, (key, title, text) in enumerate(self.SETUP_STEPS):
            row = tk.Frame(body, bg=PANEL)
            row.pack(fill="x", pady=(0 if i == 0 else 12, 0))
            dot = tk.Label(row, text=str(i + 1), bg=PANEL, fg=DIM, width=3,
                           font=("Segoe UI Semibold", 12))
            dot.pack(side="left", anchor="n")
            btns = tk.Frame(row, bg=PANEL)
            btns.pack(side="right", anchor="n", padx=(12, 0))
            for label, cmd, kind in actions[key]:
                ui.Button(btns, label, cmd, kind=kind, surface=PANEL, font=SMALL,
                          pady=5).pack(side="left", padx=(6, 0))
            col = tk.Frame(row, bg=PANEL)
            col.pack(side="left", fill="x", expand=True, padx=(8, 0))
            head = tk.Label(col, text=title, bg=PANEL, fg=FG, anchor="w", font=HEAD)
            head.pack(fill="x")
            tk.Label(col, text=text, bg=PANEL, fg=DIM, anchor="w", justify="left",
                     wraplength=330, font=SMALL).pack(fill="x")
            note = tk.Label(col, text="", bg=PANEL, fg=DIM, anchor="w", justify="left",
                            wraplength=330, font=SMALL)
            note.pack(fill="x")
            self.setup_rows[key] = (dot, head, note, title)
        foot = tk.Frame(body, bg=PANEL)
        foot.pack(fill="x", pady=(18, 0))
        self.setup_status = tk.Label(foot, text="", bg=PANEL, fg=DIM, anchor="w", font=SMALL)
        self.setup_status.pack(side="left")
        ui.Button(foot, "Later", self.setup_close_later, kind="ghost", surface=PANEL,
                  font=SMALL, pady=5).pack(side="right")
        self.update_setup()

    def update_setup(self):
        popup = getattr(self, "setup_popup", None)
        if popup is None or not popup.winfo_exists() or self.setup_finishing:
            return
        states = self.setup_states()
        self.setup_seen = getattr(self, "setup_seen", set()) | {k for k, v in states.items() if v}
        for key, (dot, head, note, title) in self.setup_rows.items():
            ok = key in self.setup_seen
            dot.config(text="\u2713" if ok else str(list(self.setup_rows).index(key) + 1),
                       fg=GREEN if ok else DIM)
            head.config(fg=GREEN if ok else FG)
            if key == "folder" and states["folder"]:
                note.config(text=f"Watching {self.folder_cfg.folders[0]}", fg=DIM)
        if self.setup_seen >= {"gsi", "folder", "conn"}:  # all three worked at some point
            self.setup_done = True
            self.settings.update(setup_done=True)
            self.setup_finishing = True
            self.setup_status.config(text="All set. Enjoy!", fg=GREEN)
            self.root.after(1500, self.close_setup)

    def close_setup(self):
        popup, self.setup_popup = getattr(self, "setup_popup", None), None
        if popup is not None and popup.winfo_exists():
            popup.destroy()

    def setup_close_later(self):
        """Hides the popup until the app is started again (or Settings > Show setup again)."""
        self.setup_later = True
        self.close_setup()

    def _setup_note(self, key, ok, message):
        rows = getattr(self, "setup_rows", {})
        if key in rows:
            rows[key][2].config(text=message, fg=GREEN if ok else RED)
        self.update_setup()

    def setup_connect(self):
        ok, message = self.install_gsi()
        if not ok and "not found" in message:
            ok, message = self.choose_cs2_folder()
        self._setup_note("gsi", ok, message)

    def setup_default_folder(self):
        found = L.find_cs2_replays_folders()
        if not self.folder_cfg:
            return
        if not found:
            self._setup_note("folder", False, "The CS2 replays folder was not found. Use "
                                              "'Choose ...' to pick it yourself.")
            return
        self.folder_cfg.set(found[0])
        self._setup_note("folder", True, f"Watching {found[0]}")

    def setup_choose_folder(self):
        cfg = self.folder_cfg
        if not cfg:
            return
        path = self.filedialog.askdirectory(title="Choose the folder that holds your demos",
                                            mustexist=True)
        if path:
            cfg.set(path)
            self._setup_note("folder", True, f"Watching {path}")

    # ---- feedback (a private form; see paths.FEEDBACK_URL)
    def send_feedback(self):
        url = feedback_url()
        if not url:
            from cs2overlay.ui.qtk import messagebox
            messagebox.showinfo("Postround", "The feedback form isn't set up in this build yet.",
                                parent=self.root)
            return
        import webbrowser
        webbrowser.open(url)

    def on_drop(self, event):
        self.drag_over = False
        data = event.data or ""
        kind, _ = demolinks.classify(data)
        if kind and not os.path.exists(data.strip().strip("{}")):
            self.start_link(data)  # a link dragged in from the browser
            self.update_drop()
            return
        paths = self.root.tk.splitlist(data)
        added = self.manager.add_many(paths)
        self.flash(f"Added {added} demo(s)" if added else "Already in the list (or not a demo)",
                   GREEN if added else AMBER)

    # ---- matchmaking games from Steam (steam/matchhistory.py)
    @staticmethod
    def _download_for_import(url, folder, progress, cancel):
        return demolinks.download(url, folder, progress=progress, cancel=cancel)

    def import_matches(self):
        """The 'Import matches' button (and 'Check now' in Settings). Pressing it while a
        check runs stops it."""
        if self.importer.busy():
            self.importer.cancel()
            self.flash("Stopping the match import...", AMBER)
            return
        self.importer.start(self.settings.read(), manual=True)
        self.import_reported = False
        self.flash("Asking Steam for your recent matches...", ACCENT_TEXT, seconds=4)
        self.refresh_import_status()

    def check_import(self):
        """Called by refresh(): adds downloaded demos, reports the result, and starts the
        automatic check when it is due (at start-up, then every hour)."""
        for path in self.importer.take_ready():
            self.manager.add(path)
        job = self.importer.job
        if job and job["finished"] and not self.import_reported:
            self.import_reported = True
            tone = job.get("tone")
            if job.get("manual") or tone == "ok" and "Imported" in job["text"]:
                color = {"ok": GREEN, "warn": AMBER, "error": RED}.get(tone, FG)
                self.flash(job["text"], color, seconds=10)
            self.refresh_import_status()
        now = time.time()
        if now >= self.next_auto_import:
            self.next_auto_import = now + AUTO_IMPORT_EVERY
            cfg = matchhistory.import_settings(self.settings.read())
            if cfg["auto"] and not self.importer.busy():
                self.importer.start(self.settings.read(), manual=False)
                self.import_reported = False
        if self.importer.busy():
            self.refresh_import_status(quiet=True)

    def refresh_import_status(self, quiet=False):
        page = self.pages.get("settings")
        if page is not None and hasattr(page, "refresh_import"):
            page.refresh_import(quiet)

    # ---- demo links
    def link_button_pressed(self):
        if self.link_job and not self.link_job["finished"]:
            self.link_job["cancel"] = True  # the button reads "Cancel" while downloading
            return
        self.start_link(self.link_var.get())

    def paste_link(self, event):
        """Ctrl+V on the Demos page: use a link from the clipboard."""
        tk = self.tk
        if self.page_name != "demos" or isinstance(event.widget, (tk.Entry, tk.Text)):
            return None
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            return None
        if demolinks.classify(text)[0]:
            self.link_var.set(text.strip())
            self.start_link(text)
        return None

    def start_link(self, text):
        """Downloads a pasted / dropped demo link in the background; refresh() adds the demo
        when it is ready. A share code is first turned into a link by asking Steam."""
        if self.link_job and not self.link_job["finished"]:
            self.flash("Still downloading the last link", AMBER)
            return
        kind, value = demolinks.classify(text)
        if kind is None:
            self.flash("That doesn't look like a demo link", AMBER, seconds=5)
            return
        job = self.link_job = {"url": value,
                               "phase": "lookup" if kind == "sharecode" else "connect", "done": 0, "total": None,
                               "started": time.time(), "cancel": False, "finished": False,
                               "path": None, "error": None, "reported": False}
        folder = os.path.join(self.manager.cache_root, "downloaded demos")

        def progress(phase, done, total):
            job.update(phase=phase, done=done, total=total)

        def work():
            try:
                job["path"] = demolinks.download(value, folder, progress=progress,
                                                 cancel=lambda: job["cancel"])
            except demolinks.LinkError as exc:
                job["error"] = str(exc)
            except Exception as exc:  # never let a bad link take the app down
                traceback.print_exc()
                job["error"] = f"Download failed ({exc})"
            job["finished"] = True

        threading.Thread(target=work, daemon=True).start()
        self.link_btn.config(text="Cancel", kind="default")
        self.update_drop()

    def check_link_job(self):
        """Called by refresh(): adds the downloaded demo, or shows why it failed."""
        job = self.link_job
        if not job or not job["finished"] or job["reported"]:
            return
        job["reported"] = True
        self.link_btn.config(text="Download", kind="accent")
        if job["path"]:
            self.link_var.set("")
            self.manager.add(job["path"])
            self.flash(f"Downloaded {os.path.basename(job['path'])}, reading it now", GREEN,
                       seconds=6)
        else:
            self.flash(job["error"] or "Download failed", AMBER if job["cancel"] else RED,
                       seconds=10)

    def _drag(self, over):
        self.drag_over = over
        self.update_drop()

    def flash(self, text, color=None, seconds=3.0):
        """A short message in the drop zone (it goes back to normal by itself)."""
        self.flash_msg = (text, color or FG, time.time() + seconds)
        self.update_drop()

    def update_drop(self, entries=None):
        """What the drop zone shows: a short message, 'release to add', reading progress, or
        the normal 'drop a demo here' text."""
        entries = self.manager.snapshot() if entries is None else entries
        reading = next((e for e in entries if e["state"] == "reading"), None)
        progress, edge = None, BORDER
        job = self.link_job
        imp = self.importer.job
        if self.flash_msg and time.time() < self.flash_msg[2]:
            text, color = self.flash_msg[:2]
        elif self.drag_over:
            text, color, edge = "Release to add", GREEN, GREEN
        elif job and not job["finished"]:
            done, total = job["done"], job["total"]
            mb = f"{done / 1e6:.0f} MB" + (f" of {total / 1e6:.0f} MB" if total else "")
            if job["phase"] == "lookup":
                text, progress = "Asking Steam for the match's demo link...", 0.0
            elif job["phase"] == "connect":
                text, progress = "Connecting to the demo link...", 0.0
            elif job["phase"] == "download":
                text = f"Downloading demo  ·  {mb}"
                progress = done / total if total else 0.0
            else:
                text = "Unpacking demo..."
                progress = done / total if total else 0.0
            text += f"  ·  {fmt_time(time.time() - job['started'])}"
            color = FG
        elif imp and not imp["finished"] and imp["phase"] in ("download", "unpack", "helper"):
            done, total = imp["done"], imp["total"]
            mb = f"{done / 1e6:.0f} MB" + (f" of {total / 1e6:.0f} MB" if total else "")
            text = f"Match import  ·  {imp['text']}  ·  {mb}"
            progress = done / total if total else 0.0
            color = FG
        elif imp and not imp["finished"]:
            text, progress, color = f"Match import  ·  {imp['text']}", 0.0, FG
        elif reading:
            n = reading["step"]
            progress = (n - 0.5) / L.TOTAL_STEPS
            waiting = sum(1 for e in entries if e["state"] == "queued")
            text = (f"Reading {reading['name']}  ·  step {n}/{L.TOTAL_STEPS}: "
                    f"{reading['step_text']}  ·  "
                    f"{fmt_time(time.time() - (reading['started'] or time.time()))}"
                    + (f"  ·  {waiting} more waiting" if waiting else ""))
            color = FG
        else:
            text, color = self.idle_text, None
        self.drop.config(text=text, color=color, progress=progress,
                         highlightbackground=edge if not self.drop.hovering else ACCENT)

    def browse(self):
        paths = self.filedialog.askopenfilenames(
            title="Choose CS2 demo files",
            filetypes=[("CS2 demos", "*.dem"), ("All files", "*.*")])
        if paths:
            self.manager.add_many(paths)

    def toggle_move(self):
        ui = getattr(self.launcher, "ui", None)
        if ui is not None:
            ui.toggle_edit()

    def reset_position(self):
        ui = getattr(self.launcher, "ui", None)
        if ui is not None:
            ui.reset_position()

    def reset_keys_position(self):
        ui = getattr(self.launcher, "ui", None)
        if ui is not None and getattr(ui, "keys", None) is not None:
            ui.keys.reset_position()

    def set_main_enabled(self, on):
        ui = getattr(self.launcher, "ui", None)
        if ui is not None:
            ui.main_enabled = on
            ui.set_visible(ui.visible)

    def set_flash_enabled(self, on):
        ui = getattr(self.launcher, "ui", None)
        if ui is not None:
            ui.flash_enabled = bool(on)

    def set_keys_enabled(self, on):
        ui = getattr(self.launcher, "ui", None)
        if ui is not None and getattr(ui, "keys", None) is not None:
            ui.keys_enabled = on
            ui.keys.set_visible(ui.visible and (on or ui.editing))

    def selected_path(self):
        return self.cards.selected

    # ---- right-click menu on a card
    def card_menu(self, path, event):
        tk = self.tk
        entry = next((e for e in self.manager.snapshot() if e["path"] == path), None)
        if entry is None:
            return
        map_name = ((entry.get("summary") or {}).get("map") or entry.get("map") or "").lower()
        label = matchinfo.map_label(map_name)
        menu = tk.Menu(self.root, tearoff=0, bg=PANEL, fg=FG, activebackground=SELECT,
                       activeforeground=FG, bd=0, font=BODY)
        menu.add_command(label="Use in overlay", command=lambda: self.use_selected(path))
        menu.add_separator()
        state = "normal" if map_name else "disabled"
        menu.add_command(label=f"Choose picture for {label} ...", state=state,
                         command=lambda: self.choose_map_picture(map_name))
        if matchcards.has_map_picture(self.cards.images_dir, map_name):
            menu.add_command(label=f"Use the drawn banner for {label}",
                             command=lambda: self.clear_map_picture(map_name))
        menu.add_separator()
        menu.add_command(label="Remove from list", command=self.remove_selected)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def choose_map_picture(self, map_name):
        src = self.filedialog.askopenfilename(
            title=f"Choose a picture for {matchinfo.map_label(map_name)}",
            filetypes=matchcards.PICTURE_TYPES)
        if not src:
            return
        try:
            matchcards.save_map_picture(src, self.cards.images_dir, map_name)
        except (ValueError, OSError) as exc:
            from cs2overlay.ui.qtk import messagebox
            messagebox.showerror("Postround", f"Could not use that picture: {exc}",
                                 parent=self.root)
            return
        self.cards.redraw_all()

    def clear_map_picture(self, map_name):
        try:
            matchcards.remove_map_picture(self.cards.images_dir, map_name)
        except OSError as exc:
            from cs2overlay.ui.qtk import messagebox
            messagebox.showerror("Postround",
                                 f"Could not remove the picture ({exc.strerror})", parent=self.root)
        self.cards.redraw_all()

    def use_selected(self, path=None):
        path = path or self.selected_path()
        if not path:
            self.flash("Select a demo in the list first.", AMBER)
            return
        entry = next((e for e in self.manager.snapshot() if e["path"] == path), None)
        if entry and entry["state"] == "available":
            self.manager.queue_read(path)
            self.flash("Reading that demo now. Press Use in overlay again when it is Ready.")
            return
        if not entry or entry["state"] != "ready":
            self.flash("That demo is not ready yet.", AMBER)
            return
        if not self.launcher.activate(path):
            self.flash("The overlay is busy loading, try again in a moment.", AMBER)

    def scan_now(self):
        """The 'Scan for demos' button: looks in the watched folder right away (and checks that
        it is still where CS2 saves demos), then reads every demo that isn't read yet."""
        if getattr(self, "_scanning", False):
            return
        self._scanning = True
        self.flash("Looking for demos ...", ACCENT_TEXT, seconds=30)

        def dem_count(folder):
            try:
                return sum(1 for n in os.listdir(folder) if n.lower().endswith(".dem"))
            except OSError:
                return None

        def work():
            note = ""
            try:
                cfg = self.folder_cfg
                folders = list(cfg.folders) if cfg else list(self.manager.library.folders)
                try:
                    detected = L.find_cs2_replays_folders()
                except Exception:
                    detected = []
                main = folders[0] if folders else None
                main_count = dem_count(main) if main else None
                # the watched folder is missing or empty, but CS2's own replays folder has demos
                for d in detected:
                    if cfg and os.path.normcase(os.path.abspath(d)) != \
                            os.path.normcase(os.path.abspath(main or "")) and \
                            not main_count and dem_count(d):
                        cfg.set(d)
                        folders = list(cfg.folders)
                        note = f"Switched to the CS2 replays folder ({d}). "
                        break
                new = self.manager.scan_folders(folders, auto_limit=1000)
                queued = 0
                for e in self.manager.snapshot():
                    if e["state"] == "available" and e.get("source") == "folder":
                        queued += 1 if self.manager.queue_read(e["path"]) else 0
                total = sum(dem_count(f) or 0 for f in folders)
                if not folders:
                    msg, tone = ("No demo folder is set. Pick one in Settings > Demo folder.",
                                 AMBER)
                elif new or queued:
                    msg = f"{note}Found {new} new demo(s)."
                    if queued:
                        msg += f" Reading {queued} that weren't read yet."
                    tone = GREEN
                else:
                    where = folders[0]
                    msg = (f"{note}No new demos. {total} demo file(s) in {where}."
                           if dem_count(where) is not None else
                           f"Can't open the demo folder {where}. Pick it again in Settings.")
                    tone = FG if dem_count(where) is not None else AMBER
            except Exception as exc:
                traceback.print_exc()
                msg, tone = f"Scanning failed: {exc}", RED
            L.log("scan: " + msg)

            self._scan_result = (msg, tone)  # shown by refresh() on the window's thread

        threading.Thread(target=work, daemon=True).start()

    def remove_selected(self):
        path = self.selected_path()
        if path:
            self.remove_path(path)

    def remove_path(self, path):
        """Takes a demo off the list (the .dem file itself is not deleted)."""
        self.manager.remove(path)
        self.cards.remove(path)

    # ---- periodic refresh
    def refresh(self):
        result = getattr(self, "_scan_result", None)
        if result is not None:
            self._scan_result, self._scanning = None, False
            self.flash(result[0], result[1], seconds=8)
        try:
            self.check_link_job()
        except Exception:
            traceback.print_exc()
        try:
            self.check_steam_login()
        except Exception:
            traceback.print_exc()
        try:
            self.check_import()
        except Exception:
            traceback.print_exc()
        try:
            self._refresh()
        except Exception:
            traceback.print_exc()
        self.root.after(400, self.refresh)

    def _refresh(self):
        entries = self.manager.snapshot()
        active = self.hub.demo_path if self.hub.engine is not None else None

        # "you": learn the Steam account CS2 reports, so a new account is found too
        provider = ((self.hub.latest or {}).get("provider") or {}).get("steamid")
        if provider and str(provider) not in self.my_ids:
            self.my_ids.insert(0, str(provider))
            saved = [i for i in self.settings.read().get("my_steamids") or [] if isinstance(i, str)]
            self.settings.update(my_steamids=[str(provider)] + saved)

        # the cards and tiles: only while the Demos page can be seen (show() catches up)
        if self.page_name == "demos" and getattr(self, "match_page", None) is None:
            views = [self.card_view_cached(e, active)
                     for e in sorted(entries, key=lambda e: -e.get("mtime", 0.0))]
            self.cards.set_items(views, "No demos yet. Drop one below, or set your demo "
                                        "folder in Settings.")
            record = record_text(views).upper()
            if self.record.cget("text") != record:
                self.record.config(text=record)
            self.update_tiles(views)

        # first-run setup popup
        self.update_setup()

        # watched folder line
        if self.folder_cfg is not None:
            folders = list(self.folder_cfg.folders)
            if not folders:
                self.folder_label.config(
                    fg=AMBER, text="No demo folder set. Choose your CS2 replays folder in "
                                   "Settings.")
            else:
                ok = os.path.isdir(folders[0])
                extra = f"  (+{len(folders) - 1} more)" if len(folders) > 1 else ""
                self.folder_label.config(
                    fg=DIM if ok else RED,
                    text=f"Watching: {folders[0]}{extra}" if ok
                    else f"Folder not found: {folders[0]}")

        keys = self.current_hotkeys()
        self.subtitle.config(
            text=f"Newest first   ·   In CS2:  {keys['toggle']} overlay   ·   "
                 f"{keys['redetect']} find demo   ·   {keys['edit']} move overlay")

        # move-mode button follows the real state (the hotkey can change it too)
        ui = getattr(self.launcher, "ui", None)
        editing = bool(ui is not None and getattr(ui, "editing", False))
        page = self.pages.get("settings")
        btn = getattr(page, "move_btn", None)
        if btn is not None and page.alive:
            btn.config(text="Lock overlay position" if editing else "Move overlay",
                       kind="warn" if editing else "accent")
        if ui is not None:
            ui.edit_hint = f"MOVE MODE - drag me, then press {keys['edit']} or click Lock"

        # CS2 connection light
        connected = time.time() - self.hub.last_update < 12
        self.conn.config(text="● CS2 connected" if connected else "● CS2 not connected",
                         fg=GREEN if connected else DIM)

        self.update_drop(entries)

    VIEW_TTL = 3.0  # seconds a card's numbers are reused before its files are looked at again

    def card_view_cached(self, e, active):
        """card_view(), but a demo whose state did not change is only looked at again every
        few seconds (it reads several files, and this runs 2-3 times a second)."""
        cache = self.__dict__.setdefault("_views", {})
        is_active = bool(active) and e["state"] == "ready" and os.path.abspath(active) == e["path"]
        key = (e["state"], e.get("step"), e.get("summary") is not None, e.get("summary_failed"),
               e.get("error"), e.get("size"), e.get("mtime"), e.get("map"), is_active,
               tuple(self.my_ids))
        now = time.time()
        hit = cache.get(e["path"])
        if hit and hit[0] == key and now - hit[1] < self.VIEW_TTL and e["state"] != "reading":
            return hit[2]
        view = card_view(e, active, self.manager.cache_root, self.my_ids)
        cache[e["path"]] = (key, now, view)
        return view

    def update_tiles(self, views):
        t = tile_values(views)
        self.tiles["matches"].set(t["matches"], t["record"])
        self.tiles["winrate"].set(t["winrate"], t["winrate_note"], t["winrate_tone"])
        self.tiles["kd"].set(t["kd"], t["kd_note"], t["kd_tone"])
        self.tiles["adr"].set(t["adr"], "damage per round")
        self.tiles["hit"].set(t["hit"], t["hit_note"])

    def on_close(self):
        L.stop_active_parse()
        self.root.destroy()
        if L.parse_running():  # a demo is being read inside the app: do not wait for it
            os._exit(0)


# ----------------------------------------------------- folder setting + watcher
class FolderConfig:
    """The watched folder(s). `folders` is the same list object the library uses, so changing it
    here changes where the hotkey looks too. The main folder is remembered between runs."""

    def __init__(self, folders, settings_path, extra=()):
        self.folders = folders
        self.settings_path = settings_path
        self.extra = list(extra)
        self.rescan = threading.Event()

    def set(self, path):
        self.folders[:] = [os.path.abspath(path)] + [f for f in self.extra]
        self.save()
        self.rescan.set()

    def save(self):
        main = self.folders[:1]
        try:
            os.makedirs(os.path.dirname(self.settings_path), exist_ok=True)
            try:
                with open(self.settings_path) as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    data = {}
            except (OSError, ValueError):
                data = {}
            data["folders"] = main  # other settings (accurate speed %) stay as they are
            with open(self.settings_path, "w") as f:
                json.dump(data, f)
        except OSError:
            pass


def load_folder_setting(settings_path, detect=L.find_cs2_replays_folders):
    """The remembered folder, or (first run) the CS2 replays folder found through Steam."""
    try:
        with open(settings_path) as f:
            saved = json.load(f).get("folders")
        if isinstance(saved, list):
            return [str(x) for x in saved], False
    except Exception:
        pass
    return detect()[:1], True


def watch_folders(manager, folders, rescan, stop, auto_limit, interval=6.0):
    """Looks for new demos in the watched folders now and then."""
    while not stop.is_set():
        try:
            new = manager.scan_folders(list(folders), auto_limit)
            if new:
                L.log(f"found {new} new demo(s) in the watched folder")
        except Exception:
            traceback.print_exc()
        rescan.wait(interval)
        rescan.clear()


# --------------------------------------------------------------------- main
ICON_PATH = paths.resource("overlay_icon.ico")


def update_settings(path, **changes):
    """Changes some keys of settings.json and keeps the rest. A value of None removes the key."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    for key, value in changes.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except OSError:
        pass


def load_overlay_position(path, key="overlay_pos"):
    """A saved overlay position (overlay_pos, or keys_pos for the key overlay) as (x, y), or
    None."""
    try:
        with open(path, encoding="utf-8") as f:
            pos = json.load(f).get(key)
        if isinstance(pos, list) and len(pos) == 2:
            return int(pos[0]), int(pos[1])
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def load_picture(name):
    """A PNG from assets as a tk.PhotoImage, or None if it is missing.

    tk.PhotoImage reads PNG by itself, so this works without Pillow. Keep the returned
    image in a variable that lives as long as the window, or tkinter forgets it.
    """
    from cs2overlay.ui import qtk as tk
    path = paths.resource(name)
    if not os.path.exists(path):
        return None
    try:
        return tk.PhotoImage(file=path)
    except Exception:
        return None


def set_app_icon(root):
    """Window and taskbar icon. Quietly does nothing if the .ico is missing."""
    if not (L.IS_WINDOWS and os.path.exists(ICON_PATH)):
        return
    try:  # own taskbar identity, so Windows does not group the app under Python's icon
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Postround.App")
    except Exception:
        pass
    try:
        root.iconbitmap(ICON_PATH)
    except Exception:
        pass


def make_root():
    """The main window. Qt handles file drops by itself (no tkinterdnd2 needed)."""
    from cs2overlay.ui import qtk as tk
    root = tk.Tk()
    set_app_icon(root)
    return root, "DND_Files"


# Every module of the app. Add new ones here AND to hiddenimports in packaging/cs2overlay.spec.
APP_MODULES = (
    "cs2overlay.paths", "cs2overlay.app",
    "cs2overlay.ui.qtk", "cs2overlay.ui.widgets", "cs2overlay.ui.matchcards",
    "cs2overlay.ui.ratingview", "cs2overlay.ui.rankbadge",
    "cs2overlay.pages.matchpage", "cs2overlay.pages.playerstats",
    "cs2overlay.stats.matchstats", "cs2overlay.stats.badmoments", "cs2overlay.stats.ratings",
    "cs2overlay.stats.gundata", "cs2overlay.stats.speeddata",
    "cs2overlay.parsing.parse_demo", "cs2overlay.parsing.build_thresholds",
    "cs2overlay.parsing.matchinfo", "cs2overlay.parsing.demolinks",
    "cs2overlay.overlay.overlay", "cs2overlay.overlay.launcher", "cs2overlay.overlay.sync_test",
    "cs2overlay.steam.steamlogin", "cs2overlay.steam.matchhistory",
    "cs2overlay.steam.profiles", "cs2overlay.stats.suspicion",
)


def run_selftest(args):
    """--selftest [demo.dem]: checks that every library and file the app needs is present, and
    reads a demo if one is given. The result is shown in a message box and saved to
    selftest.txt in the data folder. Returns 0 when everything works. Meant for the built .exe."""
    import importlib
    import tempfile
    lines, ok = [], True
    lines.append(f"Postround {paths.APP_VERSION} self-test "
                 f"({'installed app' if paths.is_frozen() else 'from the scripts'})")
    for name, needed in (("PySide6", True), ("numpy", True), ("pandas", True),
                         ("demoparser2", True), ("polars", True), ("pyarrow", True),
                         ("PIL", False), ("zstandard", False),
                         # standard library, used by demo links and Steam sign-in
                         ("bz2", True), ("gzip", True), ("zipfile", True), ("ssl", True),
                         ("http.server", True), ("urllib.request", True),
                         ("xml.etree.ElementTree", True), ("webbrowser", True)):
        try:
            mod = importlib.import_module(name)
            lines.append(f"  OK       {name} {getattr(mod, '__version__', '')}".rstrip())
        except Exception as exc:
            lines.append(f"  {'MISSING' if needed else 'optional'}  {name}: {exc}")
            ok = ok and not needed
    for name in APP_MODULES:
        try:
            importlib.import_module(name)
            lines.append(f"  OK       {name}")
        except Exception as exc:
            lines.append(f"  MISSING  {name}: {exc}")
            ok = False
    for label, path in (("icon", paths.resource("overlay_icon.ico")),
                        ("connection file", paths.resource(L.GSI_CFG_NAME))):
        found = os.path.exists(path)
        lines.append(f"  {'OK      ' if found else 'MISSING '} {label}")
        ok = ok and found
    try:  # Steam sign-in waits for the browser on a local port; make sure one can be opened
        from http.server import HTTPServer, BaseHTTPRequestHandler
        srv = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        srv.server_close()
        lines.append("  OK       local sign-in port")
    except Exception as exc:
        lines.append(f"  FAILED   local sign-in port: {exc}")
        ok = False
    try:  # demo links and the Steam profile need https
        import ssl
        ssl.create_default_context()
        lines.append("  OK       https")
    except Exception as exc:
        lines.append(f"  FAILED   https: {exc}")
        ok = False
    shipped = paths.shipped_dir()
    lines.append(f"  info     built-in data: {'yes' if shipped else 'none'}")
    demo = args.selftest
    if demo:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out = os.path.join(tmp, "demo")
                L.INPROCESS = True
                L.parse_demo_to_cache(demo, out)
                good = L.is_cached(out, demo)
            lines.append(f"  {'OK      ' if good else 'FAILED  '} read the demo {os.path.basename(demo)}")
            ok = ok and good
        except Exception as exc:
            lines.append(f"  FAILED   read the demo: {exc}")
            ok = False
    lines.append("RESULT: " + ("everything needed is there" if ok else "PROBLEMS FOUND"))
    report = "\n".join(lines)
    try:
        os.makedirs(args.cache, exist_ok=True)
        with open(os.path.join(args.cache, "selftest.txt"), "w", encoding="utf-8") as f:
            f.write(report + "\n")
    except OSError:
        pass
    print(report)
    try:
        from cs2overlay.ui import qtk as tk
        from cs2overlay.ui.qtk import messagebox
        r = tk.Tk()
        r.withdraw()
        (messagebox.showinfo if ok else messagebox.showerror)("Postround self-test",
                                                              report, parent=r)
        r.destroy()
    except Exception:
        pass
    return 0 if ok else 1


def show_error(title, text):
    """A message box that works before the main window exists (and falls back to the log)."""
    print(f"{title}: {text}", file=sys.stderr)
    try:
        from cs2overlay.ui import qtk as tk
        from cs2overlay.ui.qtk import messagebox
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(title, text, parent=r)
        r.destroy()
    except Exception:
        pass


def ensure_log_streams(cache_dir):
    """Without a console (pythonw) there is no stdout/stderr. Send them to cache/app.log so
    errors can still be found. Returns the log path, or None when a console exists."""
    if sys.stdout is not None and sys.stderr is not None:
        return None
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, "app.log")
    handle = open(path, "a", buffering=1, encoding="utf-8")
    handle.write(f"\n--- started {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
    if sys.stdout is None:
        sys.stdout = handle
    if sys.stderr is None:
        sys.stderr = handle
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--demos", action="append", help="an extra folder to watch for demos")
    ap.add_argument("--auto-read", type=int, default=5,
                    help="how many new demos in a watched folder are read automatically")
    ap.add_argument("--hotkey", default="F8")
    ap.add_argument("--redetect-key", default="Shift+F8")
    ap.add_argument("--edit-key", default="F9", help="hotkey that unlocks / locks moving the overlay")
    ap.add_argument("--selftest", nargs="?", const="", default=None, metavar="DEMO",
                    help="check that the app has everything it needs (optionally read a demo)")
    ap.add_argument("--cache", default=paths.cache_dir())
    ap.add_argument("--x", type=int, default=None)
    ap.add_argument("--y", type=int, default=None)
    ap.add_argument("--bottom", type=int, default=130)
    ap.add_argument("--alpha", type=float, default=0.9)
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--window", type=float, default=5.0)
    ap.add_argument("--smooth", type=float, default=0.2)
    ap.add_argument("--tick-offset", type=int, default=4)
    args = ap.parse_args()
    if args.selftest is not None:
        sys.exit(run_selftest(args))
    ensure_log_streams(args.cache)

    defaults = {"toggle": args.hotkey, "redetect": args.redetect_key, "edit": args.edit_key}
    problems = L.HotkeyManager.validate(defaults)
    if problems:
        sys.exit("Bad hotkey: " + "; ".join(f"{a}: {m}" for a, m in problems.items()))

    overlay.set_width(max(300, args.width))
    settings_path = os.path.join(args.cache, "settings.json")
    settings = Settings(settings_path)
    matchhistory.DATA_DIR = args.cache  # pasted share codes are looked up with the Steam helper
    # the match page's Unusual stats view reads public Steam profiles with the same API key
    profiles.configure(args.cache, lambda: matchhistory.import_settings(settings.read())["api_key"])
    apply_theme(settings.theme())
    wanted_keys = {**defaults, **settings.hotkeys()}  # keys chosen in Settings win
    if L.HotkeyManager.validate(wanted_keys):
        wanted_keys = dict(defaults)
    main_folders, first_run = load_folder_setting(settings_path)
    extra = [os.path.abspath(d) for d in (args.demos or [])]
    library = L.DemoLibrary(main_folders + extra, args.cache)
    folder_cfg = FolderConfig(library.folders, settings_path, extra)
    if first_run and main_folders:
        folder_cfg.save()  # remember the detected CS2 replays folder
    hub = L.Hub(args.window)
    q = queue.Queue()
    manager = DemoManager(library, args.cache)

    def refresh_speeds():
        speeddata.write_speeds(args.cache, speeddata.read_fraction(args.cache))
    manager.after_ready = refresh_speeds
    try:
        refresh_speeds()  # so the overlay has a speeds file from the start
    except Exception:
        traceback.print_exc()

    def parse_for_hotkey(demo, out_dir):
        # the hotkey path shares the list's work: no demo is ever read twice at once
        if not manager.wait_if_busy(demo):
            L.parse_demo_to_cache(demo, out_dir)

    launcher = L.Launcher(args, hub, library, q, parse_fn=parse_for_hotkey)

    L.Handler.hub = hub
    try:
        server = HTTPServer((L.HOST, L.PORT), L.Handler)
    except OSError:
        show_error("Postround",
                   f"Port {L.PORT} is already in use. Postround is probably already "
                   f"running (check the taskbar and the system tray), or another program is "
                   f"using that port.")
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()
    hotkeys = L.HotkeyManager(q)
    if L.IS_WINDOWS:
        for action, (ok, message) in hotkeys.apply(wanted_keys).items():
            if not ok:
                L.log(f"Hotkey '{action}': {message}")
    else:
        hotkeys.current = dict(wanted_keys)
        L.log("Hotkeys only work on Windows; this system is not Windows.")

    root, dnd_files = make_root()
    x0, y0 = args.x, args.y
    if x0 is None and y0 is None:
        saved = load_overlay_position(settings_path)  # where the user last put it
        if saved:
            x0, y0 = saved
    ui = L.make_ui_class()(hub, launcher, q, x0, y0, args.bottom, args.alpha, parent=root)
    ui.edit_hint = f"MOVE MODE - drag me, then press {wanted_keys['edit']} or click Lock"
    ui.on_moved = lambda x, y: update_settings(
        settings_path, overlay_pos=None if x is None else [int(x), int(y)])
    launcher.ui = ui
    ui.main_enabled = settings.read().get("main_overlay", True) is not False
    ui.flash_enabled = settings.read().get("moving_flash", True) is not False
    try:  # the key overlay: its own little window, with its own saved position
        kpos = load_overlay_position(settings_path, "keys_pos") or (None, None)
        ui.keys = overlay.KeysUI(root, kpos[0], kpos[1], args.alpha)
        ui.keys.on_moved = lambda x, y: update_settings(
            settings_path, keys_pos=None if x is None else [int(x), int(y)])
        ui.keys_enabled = settings.read().get("keys_overlay", True) is not False
    except Exception:
        traceback.print_exc()
        ui.keys = None
    window = AppWindow(root, manager, hub, launcher, settings, hotkeys, dnd_files, folder_cfg,
                       hotkey_defaults=defaults)
    stop = threading.Event()
    threading.Thread(target=watch_folders, daemon=True,
                     args=(manager, library.folders, folder_cfg.rescan, stop,
                           max(0, args.auto_read))).start()
    def on_close():
        stop.set()
        window.on_close()
    root.protocol("WM_DELETE_WINDOW", on_close)
    root.after(33, ui._loop)  # the overlay's own update loop
    manager.load_saved()
    L.log(f"App started. CS2 data on http://{L.HOST}:{L.PORT}. Hotkey {wanted_keys['toggle']}.")
    L.log("Watching: " + (", ".join(library.folders) if library.folders else "(no demo folder set)"))
    if not dnd_files:
        L.log("Drag and drop is off; use the Browse button.")
    try:
        root.mainloop()
    except KeyboardInterrupt:
        L.stop_active_parse()


if __name__ == "__main__":
    main()
