"""
launcher.py - starts the CS2 demo overlay from a hotkey, from inside the demo.

Run this once (before or after starting CS2) and leave it running in the background.
Then, while you are watching a demo in CS2:

  F8          first press: finds which demo you are watching, reads it (only the first
              time for each demo; the result is cached) and shows the overlay.
              Later presses: hide / show the overlay.
  Shift+F8    look for the demo again (use this after you open a different demo).

How it finds the demo: CS2 tells this program the map and the players you spectate, but not
the file name. So it looks through the .dem files in your demo folder(s), keeps the ones for
the same map, and prefers the one that contains the players you have been watching. If it
cannot tell two demos apart it picks the newest one and says so on the overlay.

The hotkeys are registered with Windows itself (RegisterHotKey). Nothing touches the CS2
process, and the overlay is a separate window.

Uses overlay.py and sync_test.py (this folder) and parse_demo.py / build_thresholds.py
(cs2overlay/parsing). The app (app.py) uses this file for the same work; running it on its own
is the older, app-less way.
Stop with Ctrl+C in the console or by closing the console window.

Usage:
  py -3.12 -m cs2overlay.overlay.launcher --demos "F:\\C drive stuff\\Desktop\\Demos"
  (run it from the project's top folder, or use scripts\\start_overlay.bat)
Options:
  --demos FOLDER     folder with your .dem files (repeat the option for more folders).
                     Default: the project's top folder.
  --hotkey KEY       default F8.  Examples: F9, ctrl+alt+o, shift+insert
  --redetect-key KEY default Shift+F8
  --cache FOLDER     where the parsed demos are kept (default: the app's data folder)
  --bottom --x --y --alpha --width --window --smooth --tick-offset
                     same as overlay.py
"""

import argparse
import hashlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer

from cs2overlay.overlay import overlay
from cs2overlay import paths
HOST, PORT = "127.0.0.1", 3000
IS_WINDOWS = sys.platform.startswith("win")
TOAST_SECONDS = 7.0


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ------------------------------------------------------------------ hotkeys
MODIFIERS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
KEY_NAMES = {
    "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21,
    "pagedown": 0x22, "pause": 0x13, "scrolllock": 0x91, "space": 0x20,
    "tab": 0x09, "backspace": 0x08,
}


def parse_hotkey(text):
    """'ctrl+alt+o' -> (modifier flags, virtual-key code)."""
    parts = [p for p in re.split(r"[+\s]+", text.strip().lower()) if p]
    if not parts:
        raise ValueError("empty hotkey")
    key, mods = parts[-1], 0
    for p in parts[:-1]:
        if p not in MODIFIERS:
            raise ValueError(f"unknown modifier '{p}' in '{text}'")
        mods |= MODIFIERS[p]
    if re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", key):
        vk = 0x70 + int(key[1:]) - 1
    elif re.fullmatch(r"numpad[0-9]", key):
        vk = 0x60 + int(key[-1])
    elif len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    elif key in KEY_NAMES:
        vk = KEY_NAMES[key]
    else:
        raise ValueError(f"unknown key '{key}' in '{text}'")
    return mods, vk


def hotkey_thread(binds, q):
    """Windows only. binds = [(id, mods, vk, label, action)]. Puts ('hotkey', action) on q."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    active = {}
    for hid, mods, vk, label, action in binds:
        if user32.RegisterHotKey(None, hid, mods | 0x4000, vk):  # 0x4000 = no auto-repeat
            active[hid] = action
        else:
            log(f"Could not register the hotkey {label}: another program already uses it. "
                f"Pick another with --hotkey.")
    if not active:
        return
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == 0x0312 and msg.wParam in active:  # WM_HOTKEY
            q.put(("hotkey", active[msg.wParam]))


HOTKEY_ACTIONS = ("toggle", "redetect", "edit")
HOTKEY_DEFAULTS = {"toggle": "F8", "redetect": "Shift+F8", "edit": "F9"}


class HotkeyManager:
    """Registers the global hotkeys with Windows and can change them while the app runs.

    All the Windows calls happen in one thread (RegisterHotKey belongs to the thread that
    registers it). apply() hands it a new set and waits for the result, which says for every
    action whether the key is active. A key another program already uses is refused by
    Windows; the previous key of that action then stays active."""

    WM_HOTKEY, WM_APP = 0x0312, 0x8000

    def __init__(self, q):
        self.q = q
        self.current = {}                  # action -> key text that is really registered
        self._requests = queue.Queue()
        self._ready = threading.Event()
        self._tid = None
        self._lock = threading.Lock()      # one change at a time
        self._started = False

    @staticmethod
    def validate(wanted):
        """{action: text} -> (problems {action: text}). Checks spelling and duplicates."""
        problems, seen = {}, {}
        for action, text in wanted.items():
            try:
                key = parse_hotkey(text)
            except ValueError as exc:
                problems[action] = str(exc)
                continue
            if key in seen:
                problems[action] = f"already used for '{seen[key]}'"
                continue
            seen[key] = action
        return problems

    def _start(self):
        if self._started or not IS_WINDOWS:
            return
        self._started = True
        threading.Thread(target=self._run, daemon=True).start()
        self._ready.wait(3)

    def _run(self):
        import ctypes
        from ctypes import wintypes
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # creates this thread's queue
        self._tid = kernel32.GetCurrentThreadId()
        self._ready.set()
        ids = {}  # hotkey id -> action
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == self.WM_HOTKEY and msg.wParam in ids:
                self.q.put(("hotkey", ids[msg.wParam]))
            elif msg.message == self.WM_APP:
                while True:
                    try:
                        wanted, box, done = self._requests.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        box.update(self._register(user32, wanted, ids))
                    except Exception as exc:  # never kill the hotkey thread
                        box["error"] = str(exc)
                    done.set()

    def _register(self, user32, wanted, ids):
        """Runs in the hotkey thread. Returns {action: (ok, text)}."""
        old = dict(self.current)
        for hid in list(ids):
            user32.UnregisterHotKey(None, hid)
        ids.clear()
        result, current = {}, {}
        for n, action in enumerate(HOTKEY_ACTIONS, start=1):
            for text, is_new in ((wanted.get(action), True), (old.get(action), False)):
                if not text:
                    continue
                mods, vk = parse_hotkey(text)
                if user32.RegisterHotKey(None, n, mods | 0x4000, vk):  # 0x4000 = no auto-repeat
                    ids[n] = action
                    current[action] = text
                    result[action] = (True, "") if is_new else (
                        False, f"{wanted.get(action)} is used by another program; "
                               f"still using {text}")
                    break
                if is_new:
                    log(f"Could not register the hotkey {text}: another program uses it.")
            else:
                result[action] = (False, "no key is active")
        self.current = current
        return result

    def apply(self, wanted):
        """Makes `wanted` ({action: text}) the active hotkeys. Returns {action: (ok, message)}."""
        problems = self.validate(wanted)
        if problems:
            return {a: (False, problems.get(a, "not changed")) for a in wanted}
        if not IS_WINDOWS:
            self.current = dict(wanted)
            return {a: (False, "hotkeys only work on Windows") for a in wanted}
        with self._lock:
            self._start()
            if not self._tid:
                return {a: (False, "the hotkey thread did not start") for a in wanted}
            import ctypes
            box, done = {}, threading.Event()
            self._requests.put((dict(wanted), box, done))
            ctypes.windll.user32.PostThreadMessageW(self._tid, self.WM_APP, 0, 0)
            if not done.wait(3):
                return {a: (False, "Windows did not answer") for a in wanted}
            if "error" in box:
                return {a: (False, box["error"]) for a in wanted}
            return box


# --------------------------------------------------------- demo identification
def read_header_map(path):
    from demoparser2 import DemoParser
    header = DemoParser(path).parse_header()
    return str(header.get("map_name", "")).strip().lower()


def read_player_ids(path):
    """SteamIDs of the players in a demo. Empty set if they cannot be read."""
    from demoparser2 import DemoParser
    p = DemoParser(path)
    try:
        df = p.parse_player_info()
        col = next(c for c in ("steamid", "user_steamid") if c in df.columns)
        ids = {str(x) for x in df[col].tolist()}
    except Exception:
        ids = set()
    if not ids:
        try:
            ticks = int(p.parse_header().get("playback_ticks") or 0)
            df = p.parse_ticks(["name"], ticks=[max(1, ticks // 2)])
            ids = {str(x) for x in df["steamid"].tolist()}
        except Exception:
            ids = set()
    return {i for i in ids if i not in ("", "0", "nan", "None")}


def norm_map(name):
    if not name:
        return ""
    return str(name).replace("\\", "/").split("/")[-1].lower().replace(".vpk", "")


class DemoLibrary:
    def __init__(self, folders, cache_dir, header_reader=read_header_map,
                 player_reader=read_player_ids):
        self.folders = folders
        self.files = []  # demos added one by one (the app's drag and drop)
        self.lock = threading.RLock()
        self.cache_dir = cache_dir
        self.header_reader = header_reader
        self.player_reader = player_reader
        os.makedirs(cache_dir, exist_ok=True)
        self.index_path = os.path.join(cache_dir, "index.json")
        try:
            with open(self.index_path) as f:
                self.index = json.load(f)
        except Exception:
            self.index = {}

    def scan(self):
        found = []
        for folder in self.folders:
            try:
                for name in os.listdir(folder):
                    if name.lower().endswith(".dem"):
                        found.append(os.path.abspath(os.path.join(folder, name)))
            except OSError:
                continue
        found += [os.path.abspath(f) for f in list(self.files) if os.path.exists(f)]
        found = sorted(set(found), key=os.path.getmtime, reverse=True)  # newest first
        return found

    def add_file(self, path):
        path = os.path.abspath(path)
        if path not in self.files:
            self.files.append(path)

    def remove_file(self, path):
        path = os.path.abspath(path)
        if path in self.files:
            self.files.remove(path)

    def _entry(self, path):
        st = os.stat(path)
        with self.lock:
            e = self.index.get(path)
            if not e or e.get("size") != st.st_size or e.get("mtime") != st.st_mtime:
                e = {"size": st.st_size, "mtime": st.st_mtime, "map": None, "players": None}
                self.index[path] = e
            return e

    def _save(self):
        with self.lock:
            try:
                with open(self.index_path, "w") as f:
                    json.dump(self.index, f)
            except OSError:
                pass

    def map_of(self, path):
        e = self._entry(path)
        if e["map"] is None:
            try:
                e["map"] = self.header_reader(path)
            except Exception as exc:
                log(f"could not read the header of {os.path.basename(path)}: {exc}")
                e["map"] = ""
            self._save()
        return e["map"]

    def players_of(self, path):
        e = self._entry(path)
        if e["players"] is None:
            try:
                e["players"] = sorted(self.player_reader(path))
            except Exception as exc:
                log(f"could not read the players of {os.path.basename(path)}: {exc}")
                e["players"] = []
            self._save()
        return set(e["players"])

    def identify(self, map_name, seen_ids):
        """Returns (path or None, note). note is '' when the match is solid."""
        demos = self.scan()
        if not demos:
            return None, "no .dem files found"
        note = ""
        want = norm_map(map_name)
        cands = [p for p in demos if want and norm_map(self.map_of(p)) == want]
        if not cands:
            cands = list(demos)
            note = "map name did not match" if want else "map name unknown"
        if len(cands) > 1 and seen_ids:
            scores = {p: len(set(seen_ids) & self.players_of(p)) for p in cands}
            best = max(scores.values())
            if best > 0:
                cands = [p for p in cands if scores[p] == best]
        if len(cands) > 1:
            note = (note + "; " if note else "") + f"guessed newest of {len(cands)}"
        elif note:
            note = note
        return cands[0], note


# ------------------------------------------------------------ parse + cache
def safe_name(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text)[:60] or "demo"


def cache_dir_for(cache_root, demo):
    st = os.stat(demo)
    stem = safe_name(os.path.splitext(os.path.basename(demo))[0])
    tag = hashlib.sha1(os.path.abspath(demo).encode("utf-8")).hexdigest()[:6]
    return os.path.join(cache_root, f"{stem}_{st.st_size}_{tag}")


REQUIRED = ("ticks.csv", "shots.json", "rounds.json", "weapon_thresholds.json",
            "speed_hist.json")


def is_cached(out_dir, demo):
    try:
        with open(os.path.join(out_dir, "done.json")) as f:
            done = json.load(f)
        st = os.stat(demo)
        return (done.get("size") == st.st_size and done.get("mtime") == st.st_mtime
                and all(os.path.exists(os.path.join(out_dir, n)) for n in REQUIRED))
    except Exception:
        return False


PARSE_LOCK = threading.Lock()  # demos are read one at a time, by the list or by the hotkey
ACTIVE = {"proc": None, "inprocess": False}  # the parse running now, so it can be stopped on exit

# The installed .exe has no Python to start helper scripts with, so there the demo is read
# inside the app itself. From source the helper scripts are still run as separate programs
# (set CS2OVERLAY_INPROCESS=1 to try the in-app way from source).
INPROCESS = paths.is_frozen() or os.environ.get("CS2OVERLAY_INPROCESS") == "1"

STEP_MARKERS = (
    ("Parsing per-tick player data", 1, "Reading player data (the slow part)"),
    ("Parsing rounds", 2, "Reading rounds"),
    ("Matching shots", 3, "Matching shots to hits"),
)
TOTAL_STEPS = 4


def python_for_scripts():
    """The Python used to run the helper scripts. When this program runs without a console
    (pythonw.exe), the helpers still get the normal python.exe so their output can be read."""
    exe = sys.executable
    if IS_WINDOWS and os.path.basename(exe).lower() == "pythonw.exe":
        candidate = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.exists(candidate):
            return candidate
    return exe


# The helper scripts by their old file names, and the module each one is now.
TOOL_MODULES = {
    "parse_demo.py": "cs2overlay.parsing.parse_demo",
    "build_thresholds.py": "cs2overlay.parsing.build_thresholds",
}


def tool_module(script):
    return TOOL_MODULES[script]


def run_tool_stream(script, args, on_line=None):
    """Runs one of the helper scripts and reports each line it prints as it prints it."""
    flags = 0x08000000 if IS_WINDOWS else 0  # no black console window
    proc = subprocess.Popen([python_for_scripts(), "-u", "-m", tool_module(script)] + args,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            creationflags=flags, cwd=paths.PROJECT_DIR)
    ACTIVE["proc"] = proc
    lines = []
    try:
        for line in proc.stdout:
            lines.append(line)
            if on_line:
                on_line(line.rstrip())
        proc.wait()
    finally:
        ACTIVE["proc"] = None
    return subprocess.CompletedProcess(proc.args, proc.returncode, "".join(lines), "")


class _ThreadRouter:
    """Stands in for sys.stdout / sys.stderr. Text written by a thread that is capturing goes to
    that capture; everything else goes to the real stream as before."""

    def __init__(self, real):
        self.real = real
        self.local = threading.local()

    def capture(self, handler):
        self.local.handler = handler

    def release(self):
        self.local.handler = None

    def write(self, text):
        handler = getattr(self.local, "handler", None)
        if handler is not None:
            return handler.write(text)
        if self.real is not None:
            return self.real.write(text)
        return len(text)

    def flush(self):
        if self.real is not None and getattr(self.local, "handler", None) is None:
            self.real.flush()

    def __getattr__(self, name):
        if self.real is None:
            raise AttributeError(name)
        return getattr(self.real, name)


class _LineCapture:
    """Collects text and reports each finished line."""

    def __init__(self, on_line=None):
        self.on_line, self.parts, self.partial = on_line, [], ""

    def write(self, text):
        self.parts.append(text)
        self.partial += text
        while "\n" in self.partial:
            line, self.partial = self.partial.split("\n", 1)
            if self.on_line:
                self.on_line(line.rstrip("\r"))
        return len(text)

    def close(self):
        if self.partial and self.on_line:
            self.on_line(self.partial)
        self.partial = ""

    def text(self):
        return "".join(self.parts)


def run_tool_inprocess(script, args, on_line=None):
    """Runs one helper script's main() inside this program and reports each line it prints.
    Same result shape as run_tool_stream."""
    import importlib
    module = importlib.import_module(tool_module(script))
    routers = []
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if not isinstance(stream, _ThreadRouter):
            stream = _ThreadRouter(stream)
            setattr(sys, name, stream)
        routers.append(stream)
    capture = _LineCapture(on_line)
    for r in routers:
        r.capture(capture)
    ACTIVE["inprocess"] = True
    code = 0
    try:
        module.main(list(args))
    except SystemExit as exc:
        if isinstance(exc.code, int):
            code = exc.code
        elif exc.code is not None:
            capture.write(f"{exc.code}\n")
            code = 1
    except BaseException:  # includes the parser's own "panic" errors
        capture.write(traceback.format_exc())
        code = 1
    finally:
        ACTIVE["inprocess"] = False
        for r in routers:
            r.release()
        capture.close()
    return subprocess.CompletedProcess([script] + list(args), code, capture.text(), "")


def parse_running():
    """True while a demo is being read (the app then quits without waiting for it)."""
    proc = ACTIVE.get("proc")
    return bool(ACTIVE.get("inprocess") or (proc is not None and proc.poll() is None))


def stop_active_parse():
    proc = ACTIVE.get("proc")
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


def parse_demo_to_cache(demo, out_dir, runner=None, on_step=None):
    """Runs parse_demo.py and build_thresholds.py for one demo. Raises RuntimeError on failure.
    on_step(n, text) is called as each of the TOTAL_STEPS steps starts."""
    runner = runner or (run_tool_inprocess if INPROCESS else run_tool_stream)
    with PARSE_LOCK:
        if is_cached(out_dir, demo):  # someone else finished it while we were waiting
            return
        _parse_locked(demo, out_dir, runner, on_step)


def _parse_locked(demo, out_dir, runner, on_step):
    os.makedirs(out_dir, exist_ok=True)

    def line_handler(script):
        def on_line(line):
            if on_step and script == "parse_demo.py":
                for marker, n, label in STEP_MARKERS:
                    if marker in line:
                        on_step(n, label)
        return on_line

    for script, args in (("parse_demo.py", [demo, "--out", out_dir]),
                         ("build_thresholds.py", ["--out", out_dir])):
        if on_step and script == "build_thresholds.py":
            on_step(4, "Finishing up")
        res = runner(script, args, line_handler(script))
        with open(os.path.join(out_dir, f"{script}.log"), "w", encoding="utf-8") as f:
            f.write((res.stdout or "") + "\n" + (res.stderr or ""))
        if res.returncode != 0:
            tail = (res.stderr or res.stdout or "").strip().splitlines()[-1:] or ["unknown error"]
            raise RuntimeError(f"{script} failed: {tail[0]}")
    st = os.stat(demo)
    with open(os.path.join(out_dir, "done.json"), "w") as f:
        json.dump({"size": st.st_size, "mtime": st.st_mtime}, f)


# ---------------------------------------------------------------------- hub
class Hub:
    """Receives every CS2 update, remembers what it needs to find the demo, and passes the
    updates on to the engine once a demo is loaded. The overlay window asks it what to show."""

    def __init__(self, window_seconds):
        self.window_seconds = window_seconds  # the overlay reads this for its axis label
        self.engine = None
        self.message = "Press the hotkey to start"
        self.latest = None
        self.seen_ids = []
        self.toast = None
        self.toast_until = 0.0
        self.demo_path = None
        self.last_update = 0.0  # when CS2 last sent data
        self.lock = threading.Lock()

    def update_from_gsi(self, data):
        player = data.get("player") or {}
        sid = str(player.get("steamid", ""))
        with self.lock:
            self.latest = data
            self.last_update = time.time()
            if sid and sid not in self.seen_ids:
                self.seen_ids.append(sid)
                del self.seen_ids[:-60]
            engine = self.engine
        if engine is not None:
            engine.update_from_gsi(data)

    def map_name(self):
        data = self.latest
        return ((data or {}).get("map") or {}).get("name")

    def set_engine(self, engine, toast, demo_path=None):
        with self.lock:
            self.engine = engine
            self.demo_path = demo_path
            self.toast = toast
            self.toast_until = time.time() + TOAST_SECONDS

    def snapshot(self, now=None):
        eng = self.engine
        if eng is None:
            return {"status": self.message}
        snap = eng.snapshot(now)
        if "status" not in snap and self.toast and time.time() < self.toast_until:
            snap["toast"] = self.toast
        return snap


class Handler(BaseHTTPRequestHandler):
    hub = None

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        self.send_response(200)
        self.end_headers()
        try:
            Handler.hub.update_from_gsi(json.loads(body))
        except Exception:
            traceback.print_exc()

    def log_message(self, *args):
        pass


# ----------------------------------------------------------------- launcher
class Launcher:
    def __init__(self, args, hub, library, q, engine_factory=None, parse_fn=None):
        self.args = args
        self.hub = hub
        self.library = library
        self.q = q
        self.ui = None
        self.busy = False
        self.engine_factory = engine_factory or self._make_engine
        self.parse_fn = parse_fn or parse_demo_to_cache

    def _make_engine(self, out_dir):
        a = self.args
        speeds = os.path.join(self.library.cache_dir, "weapon_speeds.json")
        return overlay.Engine(out_dir, a.tick_offset, 0, 115.0, 40.0, a.window, a.smooth,
                              thresholds_file=speeds)

    def _ui(self, cmd):
        self.q.put(("ui", cmd))

    # ---- runs on the window's thread
    def on_hotkey(self, action):
        log(f"hotkey: {action}")
        visible = bool(self.ui and self.ui.visible)
        if action == "redetect":
            if self.busy:
                return
            self.hub.engine = None
            self.hub.demo_path = None
            self._start_load()
        elif action == "edit":
            if self.ui:
                self.ui.toggle_edit()
        elif action == "toggle":
            if self.hub.engine is None and not self.busy:
                self._start_load()
            elif visible:
                self._ui("hide")
            else:
                self._ui("show")

    def activate(self, path):
        """Show the overlay for one specific demo (used by the app). Returns False if busy."""
        if self.busy:
            return False
        self.hub.engine = None
        self.hub.demo_path = None
        self._start_load(forced=path)
        return True

    def _start_load(self, forced=None):
        self.busy = True
        self._ui("show")
        threading.Thread(target=self._load, args=(forced,), daemon=True).start()

    # ---- runs on a worker thread
    def _fail(self, text):
        log(text)
        self.hub.message = text
        time.sleep(6)
        if self.hub.engine is None:
            self._ui("hide")

    def _load(self, forced=None):
        hub = self.hub
        try:
            if forced:
                demo, note, map_name = forced, "", None
            else:
                hub.message = "Looking for the demo ..."
                deadline = time.time() + 6
                while hub.latest is None and time.time() < deadline:
                    time.sleep(0.2)
                if hub.latest is None:
                    return self._fail("No data from CS2 yet. Is a demo open, and is the "
                                      "gamestate_integration file in the cfg folder?")
                map_name = hub.map_name()
                demo, note = self.library.identify(map_name, list(hub.seen_ids))
                if demo is None:
                    where = (", ".join(self.library.folders) if self.library.folders
                             else "the app")
                    return self._fail(f"No demos available. Add a .dem file in {where}.")
            name = os.path.basename(demo)
            log(f"{'selected' if forced else 'matched'} {name}"
                f"{f' (map {map_name})' if map_name else ''}{' - ' + note if note else ''}")

            out_dir = cache_dir_for(self.library.cache_dir, demo)
            if not is_cached(out_dir, demo):
                hub.message = f"Reading {name} (first time only, about a minute) ..."
                log(hub.message)
                self.parse_fn(demo, out_dir)
            hub.message = f"Loading {name} ..."
            engine = self.engine_factory(out_dir)
            if hub.latest is not None:
                engine.update_from_gsi(hub.latest)
            label = name + (f"  ({note})" if note else "")
            hub.set_engine(engine, f"demo: {label}", demo)
            log("overlay ready")
        except Exception as exc:
            traceback.print_exc()
            self._fail(f"Could not load the demo: {exc}")
        finally:
            self.busy = False


def make_ui_class():  # the app passes parent=its main window
    """Builds the window class lazily so this file can be imported without a screen."""
    import PySide6  # noqa: F401  (fails early with a clear message if Qt is missing)

    class LauncherUI(overlay.OverlayUI):
        def __init__(self, hub, launcher, q, x, y, bottom, alpha, parent=None):
            super().__init__(hub, x, y, bottom, alpha, parent=parent)
            self.launcher = launcher
            self.q = q
            self.visible = False
            self._shown_for_edit = False
            self.keys = None          # the key overlay (overlay.KeysUI), set by the app
            self.keys_enabled = True
            self.main_enabled = True
            self.root.withdraw()

        def set_edit(self, on):
            on = bool(on)
            if on == self.editing:
                return
            if on and not self.visible:
                self._shown_for_edit = True  # show it for moving, hide it again when locked
                self.set_visible(True)
            super().set_edit(on)
            self.set_visible(self.visible)  # shows / hides a panel with every part off
            if self.keys is not None:  # moved together with F9, but each one on its own
                if on:
                    self.keys.set_visible(True)
                self.keys.set_edit(on)
                if not on:
                    self.keys.set_visible(self.visible and self.keys_enabled
                                          and not self._shown_for_edit)
            if not on and self._shown_for_edit:
                self._shown_for_edit = False
                self.set_visible(False)

        def set_visible(self, show):
            # the main overlay can be switched off in Settings (move mode still shows it)
            self.visible = show
            try:  # the key overlay first, so a problem with the main one can't block it
                if self.keys is not None:
                    self.keys.set_visible(show and (self.keys_enabled or self.editing))
            except Exception:
                traceback.print_exc()
            has_parts = getattr(self, "has_parts", None)  # missing in an older overlay.py
            main = show and ((self.main_enabled and (has_parts is None or has_parts()))
                             or self.editing)
            shown = getattr(self, "_main_shown", False)
            if main and not shown:
                self.root.deiconify()
                overlay.make_click_through(self.root, click_through=not self.editing)
                self.root.attributes("-topmost", True)
            elif not main and shown:
                self.root.withdraw()
            self._main_shown = main

        def _drain(self):
            while True:
                try:
                    kind, value = self.q.get_nowait()
                except queue.Empty:
                    return
                if kind == "hotkey":
                    self.launcher.on_hotkey(value)
                elif value == "show":
                    self.set_visible(True)
                elif value == "hide":
                    self.set_visible(False)

        def _loop(self):
            try:
                self._drain()
                if self.visible:
                    snap = self.engine.snapshot()
                    self.render(snap)
                    if self.keys is not None and self.keys.visible:
                        self.keys.render(snap.get("keys"))
            except Exception:
                traceback.print_exc()
            self.frame += 1
            if self.visible and self.frame % 60 == 0:
                self.root.attributes("-topmost", True)
                self.root.lift()
                if self.keys is not None:
                    self.keys.keep_on_top()
            self.root.after(33 if self.visible else 80, self._loop)

    return LauncherUI


def _csgo_subfolders(steam_roots, sub):
    """<library>\\steamapps\\common\\Counter-Strike Global Offensive\\game\\csgo\\<sub> for every
    Steam library that has it."""
    libraries = []
    for root in steam_roots:
        root = os.path.normpath(root)
        libraries.append(root)
        try:
            with open(os.path.join(root, "steamapps", "libraryfolders.vdf"),
                      encoding="utf-8", errors="ignore") as f:
                text = f.read()
        except OSError:
            continue
        for m in re.finditer(r'"path"\s+"([^"]+)"', text):
            libraries.append(os.path.normpath(m.group(1).replace("\\\\", "\\")))
    found = []
    for lib in dict.fromkeys(libraries):
        d = os.path.join(lib, "steamapps", "common", "Counter-Strike Global Offensive",
                         "game", "csgo", sub)
        if os.path.isdir(d) and d not in found:
            found.append(d)
    return found


def replays_folders_from(steam_roots):
    """CS2 replays folders inside the given Steam folders (and the extra libraries they list)."""
    return _csgo_subfolders(steam_roots, "replays")


def cfg_folders_from(steam_roots):
    """CS2 cfg folders (where the game reads the connection file) in the given Steam folders."""
    return _csgo_subfolders(steam_roots, "cfg")


def steam_roots():
    roots = []
    if IS_WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                roots.append(winreg.QueryValueEx(key, "SteamPath")[0])
        except OSError:
            pass
    for env in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env)
        if base:
            roots.append(os.path.join(base, "Steam"))
    return roots


def find_cs2_replays_folders():
    """Looks for the CS2 replays folder: Steam's install path from the Windows registry, the
    usual Program Files location, and any extra Steam library folders."""
    return replays_folders_from(steam_roots())


def find_cs2_cfg_folders():
    return cfg_folders_from(steam_roots())


# ------------------------------------------- the CS2 connection file (Game State Integration)
GSI_CFG_NAME = "gamestate_integration_demooverlay.cfg"
GSI_CFG_TEXT = """"CS2 Demo Overlay"
{
    "uri"        "http://127.0.0.1:3000"
    "timeout"    "5.0"
    "buffer"     "0.1"
    "throttle"   "0.25"
    "heartbeat"  "5.0"
    "data"
    {
        "provider"           "1"
        "map"                "1"
        "round"              "1"
        "player_id"          "1"
        "player_state"       "1"
        "player_weapons"     "1"
        "player_match_stats" "1"
        "phase_countdowns"   "1"
    }
}
"""


def gsi_status(cfg_dir):
    """'installed', 'outdated' (the file is there but different) or 'missing'."""
    try:
        with open(os.path.join(cfg_dir, GSI_CFG_NAME), encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except OSError:
        return "missing"
    same = text.replace("\r\n", "\n").strip() == GSI_CFG_TEXT.replace("\r\n", "\n").strip()
    return "installed" if same else "outdated"


def install_gsi_config(cfg_dir):
    """Writes the connection file into CS2's cfg folder. Returns its path (raises OSError)."""
    path = os.path.join(cfg_dir, GSI_CFG_NAME)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(GSI_CFG_TEXT.rstrip() + "\n")
    return path


def normalize_cfg_choice(path):
    """The user may pick the cfg folder, the csgo folder, the game folder or the whole
    'Counter-Strike Global Offensive' folder. Returns the cfg folder, or None."""
    if not path:
        return None
    path = os.path.normpath(path)
    candidates = [path] + [os.path.join(path, *tail, "cfg") for tail in (
        (), ("csgo",), ("game", "csgo"), ("Counter-Strike Global Offensive", "game", "csgo"),
        ("common", "Counter-Strike Global Offensive", "game", "csgo"))]
    for candidate in candidates:
        if (os.path.basename(candidate).lower() == "cfg" and os.path.isdir(candidate)
                and os.path.basename(os.path.dirname(candidate)).lower() == "csgo"):
            return candidate
    return None


def default_demo_folders(user_folders):
    folders = list(user_folders) if user_folders else [paths.app_dir()]
    for d in find_cs2_replays_folders():
        if d not in folders:
            folders.append(d)
    return folders


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--demos", action="append")
    ap.add_argument("--hotkey", default="F8")
    ap.add_argument("--redetect-key", default="Shift+F8")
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

    overlay.set_width(max(300, args.width))
    folders = default_demo_folders(args.demos)
    library = DemoLibrary(folders, args.cache)
    hub = Hub(args.window)
    q = queue.Queue()
    launcher = Launcher(args, hub, library, q)

    Handler.hub = hub
    server = HTTPServer((HOST, PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    try:
        binds = []
        for hid, (key, action) in enumerate(((args.hotkey, "toggle"),
                                             (args.redetect_key, "redetect")), start=1):
            mods, vk = parse_hotkey(key)
            binds.append((hid, mods, vk, key, action))
    except ValueError as exc:
        sys.exit(f"Bad hotkey: {exc}")

    if IS_WINDOWS:
        threading.Thread(target=hotkey_thread, args=(binds, q), daemon=True).start()
    else:
        log("Hotkeys only work on Windows; this system is not Windows.")

    log(f"Listening for CS2 on http://{HOST}:{PORT}")
    log(f"Demo folder(s): {', '.join(folders)}")
    log(f"In the demo, press {args.hotkey} to show or hide the overlay, "
        f"{args.redetect_key} to look for the demo again.")

    ui = make_ui_class()(hub, launcher, q, args.x, args.y, args.bottom, args.alpha)
    launcher.ui = ui
    try:
        ui.run()
    except KeyboardInterrupt:
        pass
    log("Stopped.")


if __name__ == "__main__":
    main()
