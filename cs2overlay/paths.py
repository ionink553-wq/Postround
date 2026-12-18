"""
paths.py - where the app finds its own files and where it keeps your data.

  Running from the scripts   the "cache" folder in the project's top folder (next to app.py),
                             the same place as before the code moved into folders
  Installed app (.exe)       %LOCALAPPDATA%\\Postround  (the install folder is read-only;
                             data from before the rename, in %LOCALAPPDATA%\\CS2DemoOverlay,
                             is moved there the first time)
  Portable app               put an empty file named portable.txt next to the .exe and the
                             data is kept in a "cache" folder there instead

defaults_dir() holds the data shipped with the app (measured speeds and so on).

Bundled files (icon, CS2 connection file, defaults) live in the "assets" folder when running from
the scripts, and next to the .exe's own files when installed (the build copies assets in there).
"""

import os
import sys

APP_VERSION = "1.3.0"
APP_NAME = "Postround"
DATA_FOLDER = "Postround"
OLD_DATA_FOLDER = "CS2DemoOverlay"   # the data folder's name before the app was renamed

# The sidebar's "Send feedback" button opens this page (a Google Form whose answers go to your
# private Google Sheet). Paste the form's "pre-filled link" here. In that link, the words
# APPVERSION and WINVERSION are swapped for the app version and the Windows version, so type
# those words into the matching questions when you make the pre-filled link. Empty = the button
# says feedback isn't set up yet.
FEEDBACK_URL = ("https://docs.google.com/forms/d/e/1FAIpQLSet2HksEhob0hTSL0rfc2_P_1EqGgpAB6K89o1-52YvUuA0NQ/"
                "viewform?usp=pp_url&entry.734714841=APPVERSION&entry.1084566597=WINVERSION")


def is_frozen():
    return bool(getattr(sys, "frozen", False))


PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))   # .../cs2overlay
PROJECT_DIR = os.path.dirname(PACKAGE_DIR)                  # the top folder, with app.py


def app_dir():
    """The folder with the .exe, or the project's top folder when running from source."""
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return PROJECT_DIR


def resource_dir():
    """Where bundled files (icon, connection file, defaults) are."""
    return getattr(sys, "_MEIPASS", None) or os.path.join(PROJECT_DIR, "assets")


def resource(name):
    return os.path.join(resource_dir(), name)


def defaults_dir():
    return os.path.join(resource_dir(), "defaults")


def cache_dir():
    if not is_frozen() or os.path.exists(os.path.join(app_dir(), "portable.txt")):
        return os.path.join(app_dir(), "cache")
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local",
                                                          "share")
    new = os.path.join(base, DATA_FOLDER)
    old = os.path.join(base, OLD_DATA_FOLDER)
    if not os.path.exists(new) and os.path.isdir(old):
        try:  # the app used to be called CS2 Demo Overlay: keep its demos and settings
            os.rename(old, new)
        except OSError:
            return old
    return new


def shipped_dir():
    """The folder with the data shipped with the app, or None when it should not be used.
    It is used by the installed app. Running from the scripts ignores it, so the developer's own
    demos are not counted twice. Set CS2OVERLAY_SHIPPED=1 to test it from the scripts."""
    if not (is_frozen() or os.environ.get("CS2OVERLAY_SHIPPED") == "1"):
        return None
    d = defaults_dir()
    return d if os.path.isdir(d) else None
