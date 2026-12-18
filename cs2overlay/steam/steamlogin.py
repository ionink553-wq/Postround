"""
steamlogin.py - "Sign in through Steam" for the app (Steam OpenID 2.0).

How it works: the app opens Steam's own sign-in page in your web browser. You sign in there
(this app never sees your password or Steam Guard code). Steam then sends the browser back to
a tiny web server this app runs on your PC for a few minutes (http://127.0.0.1:<port>), and the
app asks Steam to confirm the answer is real. All the app learns is your SteamID (64-bit), and
from your public Steam profile your name and avatar.

    login = SteamLogin()
    url = login.start()          # opens the browser too; poll login.finished / .steamid / .error
    login.cancel()

    profile = fetch_profile(steamid, folder)   # {"steamid", "name", "avatar_file" or None}

Only the standard library is used. Pillow is only needed to show the avatar picture (Steam's
avatars are JPEG, which plain Tk can't show); without it the app shows your first letter.
"""

import html
import os
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer

OPENID_URL = "https://steamcommunity.com/openid/login"
OPENID_NS = "http://specs.openid.net/auth/2.0"
IDENTIFIER_SELECT = "http://specs.openid.net/auth/2.0/identifier_select"
CLAIMED_ID = re.compile(r"^https?://steamcommunity\.com/openid/id/(7656119\d{10})/?$")
PROFILE_XML = "https://steamcommunity.com/profiles/{}/?xml=1"
CALLBACK_PATH = "/steam/callback"
TIMEOUT = 300          # seconds the sign-in stays open in the browser
USER_AGENT = "Postround"

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Postround</title>
<style>body{{font-family:Segoe UI,Arial,sans-serif;background:#12141c;color:#e8eaf2;
display:flex;align-items:center;justify-content:center;height:100vh;margin:0}}
div{{background:#1b1e29;padding:36px 44px;border-radius:14px;max-width:440px}}
h1{{font-size:20px;margin:0 0 10px;color:{color}}}p{{color:#9aa1b5;margin:0}}</style></head>
<body><div><h1>{title}</h1><p>{text}</p></div></body></html>"""


class SteamLogin:
    """One sign-in attempt. Runs its little callback server on a background thread; the app
    checks .finished from its timer, so nothing here touches the window."""

    def __init__(self, openid_url=OPENID_URL, open_browser=True, timeout=TIMEOUT):
        self.openid_url = openid_url
        self.open_browser = open_browser
        self.timeout = timeout
        self.steamid = None
        self.error = None
        self.finished = False
        self.cancelled = False
        self.url = None
        self._server = None
        self._state = secrets.token_urlsafe(16)  # ties Steam's answer to this attempt

    # ---- the address Steam sends the browser back to
    def _return_to(self):
        port = self._server.server_address[1]
        return f"http://127.0.0.1:{port}{CALLBACK_PATH}?state={self._state}"

    def _realm(self):
        return f"http://127.0.0.1:{self._server.server_address[1]}/"

    def start(self):
        """Starts the callback server and opens Steam's sign-in page. Returns its address."""
        login = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                login._handle(self)

            def log_message(self, *args):  # keep the console quiet
                pass

        self._server = HTTPServer(("127.0.0.1", 0), Handler)  # 0 = any free port
        self._server.timeout = 0.5
        params = {
            "openid.ns": OPENID_NS,
            "openid.mode": "checkid_setup",
            "openid.return_to": self._return_to(),
            "openid.realm": self._realm(),
            "openid.identity": IDENTIFIER_SELECT,
            "openid.claimed_id": IDENTIFIER_SELECT,
        }
        self.url = self.openid_url + "?" + urllib.parse.urlencode(params)
        threading.Thread(target=self._serve, daemon=True).start()
        if self.open_browser:
            try:
                webbrowser.open(self.url)
            except Exception:
                pass  # the app also shows a "copy the link" fallback
        return self.url

    def _serve(self):
        deadline = time.time() + self.timeout
        try:
            while not self.finished and not self.cancelled and time.time() < deadline:
                self._server.handle_request()
            if not self.finished:
                self._finish(error="Cancelled" if self.cancelled else
                             "The Steam sign-in timed out. Press 'Sign in through Steam' to "
                             "try again.")
        finally:
            try:
                self._server.server_close()
            except Exception:
                pass

    def cancel(self):
        self.cancelled = True

    def _finish(self, steamid=None, error=None):
        if self.finished:
            return
        self.steamid, self.error = steamid, error
        self.finished = True

    # ---- Steam's answer
    def _handle(self, req):
        parts = urllib.parse.urlsplit(req.path)
        if parts.path != CALLBACK_PATH:
            self._reply(req, 404, "Not found", "Nothing here.", "#ff5a6a")
            return
        query = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
        if query.get("state") != self._state or self.finished:
            self._reply(req, 400, "This sign-in link is old",
                        "Go back to Postround and press 'Sign in through Steam' again.",
                        "#ff5a6a")
            return
        if query.get("openid.mode") == "cancel":
            self._finish(error="Sign-in was cancelled on the Steam page.")
            self._reply(req, 200, "Sign-in cancelled", "You can close this tab.", "#f0a020")
            return
        try:
            steamid = self.verify(query)
        except Exception as exc:
            self._finish(error=f"Steam sign-in failed: {exc}")
            self._reply(req, 400, "Sign-in failed", html.escape(str(exc)), "#ff5a6a")
            return
        self._finish(steamid=steamid)
        self._reply(req, 200, "Signed in", "You're signed in to Postround. You can close "
                                           "this tab and go back to the app.", "#9a8fff")

    def verify(self, query):
        """Checks Steam's answer and asks Steam to confirm it. Returns the SteamID."""
        if query.get("openid.mode") != "id_res":
            raise ValueError("Steam did not send a sign-in answer")
        if query.get("openid.op_endpoint") != self.openid_url:
            raise ValueError("the answer did not come from Steam")
        if query.get("openid.return_to") != self._return_to():
            raise ValueError("the answer was meant for another sign-in")
        claimed = query.get("openid.claimed_id", "")
        m = CLAIMED_ID.match(claimed)
        if not m or query.get("openid.identity") != claimed:
            raise ValueError("the answer has no valid SteamID")
        # ask Steam whether it really sent this (the signature is checked on Steam's side)
        check = {k: v for k, v in query.items() if k.startswith("openid.")}
        check["openid.mode"] = "check_authentication"
        body = urllib.parse.urlencode(check).encode()
        request = urllib.request.Request(self.openid_url, data=body, headers={
            "Content-Type": "application/x-www-form-urlencoded", "User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=20) as r:
            text = r.read(4096).decode("utf-8", "replace")
        if not re.search(r"^is_valid\s*:\s*true\s*$", text, re.M):
            raise ValueError("Steam could not confirm the sign-in")
        return m.group(1)

    @staticmethod
    def _reply(req, code, title, text, color):
        data = PAGE.format(title=title, text=text, color=color).encode("utf-8")
        req.send_response(code)
        req.send_header("Content-Type", "text/html; charset=utf-8")
        req.send_header("Content-Length", str(len(data)))
        req.end_headers()
        req.wfile.write(data)


# ------------------------------------------------------------ public profile (no API key)
def parse_profile_xml(data):
    """{'name', 'avatar_url'} from steamcommunity.com/profiles/<id>?xml=1."""
    root = ET.fromstring(data)
    if root.tag != "profile":
        raise ValueError("no Steam profile in the answer")
    name = (root.findtext("steamID") or "").strip()
    avatar = ""
    for tag in ("avatarMedium", "avatarFull", "avatarIcon"):
        avatar = (root.findtext(tag) or "").strip()
        if avatar:
            break
    return {"name": name, "avatar_url": avatar}


def fetch_profile(steamid, folder, profile_url=PROFILE_XML):
    """Your Steam name and avatar from your public profile page. The avatar is saved as
    steam_avatar.jpg in folder. Any part that fails is left empty."""
    out = {"steamid": steamid, "name": "", "avatar_file": None}
    try:
        request = urllib.request.Request(profile_url.format(steamid),
                                         headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=15) as r:
            info = parse_profile_xml(r.read(512 * 1024))
    except Exception:
        return out
    out["name"] = info["name"]
    url = info["avatar_url"]
    if url.startswith("https://"):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=15) as r:
                data = r.read(2 * 1024 * 1024)
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, "steam_avatar.jpg")
            with open(path, "wb") as f:
                f.write(data)
            out["avatar_file"] = path
        except Exception:
            pass
    return out


def avatar_image(path, size):
    """A round Tk image of the avatar, or None (no file, or no Pillow)."""
    if not path or not os.path.exists(path):
        return None
    try:
        from PIL import Image, ImageDraw, ImageOps
        from cs2overlay.ui.qtk import ImageTk
        with Image.open(path) as im:
            big = ImageOps.fit(im.convert("RGBA"), (size * 4, size * 4), Image.LANCZOS)
        mask = Image.new("L", big.size, 0)
        ImageDraw.Draw(mask).ellipse((0, 0, big.size[0] - 1, big.size[1] - 1), fill=255)
        big.putalpha(mask)
        return ImageTk.PhotoImage(big.resize((size, size), Image.LANCZOS))
    except Exception:
        return None
