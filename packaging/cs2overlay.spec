# -*- mode: python ; coding: utf-8 -*-
# PyInstaller recipe for Postround. Run it with packaging\build_app.bat (or, from the
# project's top folder:  py -3.12 -m PyInstaller --noconfirm --clean packaging\cs2overlay.spec )
# The result is the folder dist\Postround with Postround.exe inside.

import os
from PyInstaller.utils.hooks import collect_all

here = os.path.abspath(SPECPATH)      # the packaging folder
root = os.path.dirname(here)           # the project's top folder (app.py, cs2overlay, assets)
assets = os.path.join(root, "assets")

datas, binaries = [], []
# the demo reader is dynamic: the app starts parse_demo / build_thresholds by name.
# Every module of the app is listed (the same list as APP_MODULES in cs2overlay/app.py).
hiddenimports = ["cs2overlay", "cs2overlay.paths", "cs2overlay.app",
                 "cs2overlay.ui", "cs2overlay.ui.qtk", "cs2overlay.ui.widgets", "cs2overlay.ui.matchcards",
                 "cs2overlay.ui.ratingview", "cs2overlay.ui.rankbadge",
                 "cs2overlay.pages", "cs2overlay.pages.matchpage", "cs2overlay.pages.playerstats",
                 "cs2overlay.stats", "cs2overlay.stats.matchstats", "cs2overlay.stats.badmoments",
                 "cs2overlay.stats.ratings", "cs2overlay.stats.gundata", "cs2overlay.stats.speeddata",
                 "cs2overlay.parsing", "cs2overlay.parsing.parse_demo",
                 "cs2overlay.parsing.build_thresholds", "cs2overlay.parsing.matchinfo",
                 "cs2overlay.parsing.demolinks",
                 "cs2overlay.overlay", "cs2overlay.overlay.overlay", "cs2overlay.overlay.launcher",
                 "cs2overlay.overlay.sync_test",
                 "cs2overlay.steam", "cs2overlay.steam.steamlogin", "cs2overlay.steam.matchhistory",
                 "cs2overlay.steam.profiles", "cs2overlay.stats.suspicion",
                 # standard-library parts the newer features load: demo links (download + unpack)
                 # and Steam sign-in (local callback server, https, profile XML)
                 "bz2", "gzip", "zlib", "zipfile", "shutil", "tempfile", "ssl", "secrets",
                 "html", "webbrowser", "urllib.request", "urllib.parse", "urllib.error",
                 "http.server", "xml.etree.ElementTree", "subprocess", "json", "email.utils"]

# The demo reader needs other packages (polars, pyarrow, ...). PyInstaller cannot always see
# them, so collect everything demoparser2 declares as a requirement, plus the usual ones.
import re
from importlib.metadata import requires

needed = ["demoparser2", "pandas", "numpy", "polars", "pyarrow", "PIL",
          "zstandard"]  # zstandard: .zst demo links (optional)
try:
    for req in requires("demoparser2") or []:
        if "extra ==" in req:
            continue
        name = re.split(r"[ ;<>=!~\[(]", req, maxsplit=1)[0]
        if name and name.lower() not in [n.lower() for n in needed]:
            needed.append(name)
except Exception as exc:
    print(f"WARNING: could not read the demoparser2 requirements: {exc}")
print("Collecting packages:", ", ".join(needed))

for package in needed:  # compiled / data-carrying packages
    try:
        d, b, h = collect_all(package)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception as exc:  # zstandard is optional
        print(f"WARNING: could not collect {package}: {exc}")

# The CS2 connection file is shipped with the app. If it is not in assets, write it from
# the text in launcher.py, so the build never fails on a missing file.
gsi_cfg = os.path.join(assets, "gamestate_integration_demooverlay.cfg")
if not os.path.exists(gsi_cfg):
    import ast
    with open(os.path.join(root, "cs2overlay", "overlay", "launcher.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and getattr(node.targets[0], "id", None) == "GSI_CFG_TEXT"):
            with open(gsi_cfg, "w", encoding="utf-8", newline="\n") as f:
                f.write(node.value.value.rstrip() + "\n")
            print("Wrote", gsi_cfg)
            break

# Bundled files go to the top of the app's folder, where paths.resource() looks when installed.
datas += [
    (os.path.join(assets, "overlay_icon.ico"), "."),
    (os.path.join(assets, "app_logo.png"), "."),
    (os.path.join(assets, "app_header_dark.png"), "."),
    (os.path.join(assets, "app_header_light.png"), "."),
    (gsi_cfg, "."),
]
defaults = os.path.join(assets, "defaults")  # made by scripts\export_defaults.py
if os.path.isdir(defaults):
    datas.append((defaults, "defaults"))
else:
    print("NOTE: no defaults folder, so the app ships without built-in data.")

a = Analysis(
    [os.path.join(root, "app.py")],
    pathex=[root],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinterdnd2", "matplotlib", "scipy", "IPython", "notebook", "pytest", "sphinx"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Postround",
    console=False,  # no black window; problems are written to app.log
    icon=os.path.join(assets, "overlay_icon.ico"),
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Postround", upx=False)
