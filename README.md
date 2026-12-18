<p align="center"><img src="docs/images/logo.png" alt="Postround" width="420"></p>

**Postround** is a free Windows app for reviewing your CS2 demos. It reads your matches and
shows a match page with scoreboard, ratings, opening duels, utility and ranks, and while you
watch a demo in CS2 it puts a small overlay on screen: for the player you are spectating, the
weapon in hand, their running speed against the weapon's accurate-speed limit as a scrolling
graph, and every shot marked as a hit or a miss.

![The Demos page](docs/images/demos-page.png)

**It only reads demo files and data CS2 sends on purpose. It never touches the game, so it is
safe to use with VAC** (see [Safety and privacy](#safety-and-privacy)).

> Postround is an unofficial fan project. It is not affiliated with or endorsed by Valve.
> Counter-Strike, CS2 and Steam are trademarks of Valve Corporation.

## Download

Get `Postround-Setup-<version>.exe` from the [Releases](../../releases/latest) page. You don't
need Python for it.

## Install

1. Run `Postround-Setup-<version>.exe` and follow the steps.
2. Start **Postround**. A setup window walks you through three steps: connect CS2 (adds one
   small file to CS2's `cfg` folder), pick your demo folder, then restart CS2 and open any demo.
   It closes by itself once all three have worked. You can open it again from
   *Settings > CS2 connection > Show setup again*.
3. If your CS2 folder is not found, use *Settings > CS2 connection > Choose CS2 folder*.
4. In CS2, set *Settings > Video > Display Mode* to **Fullscreen Windowed**, otherwise the overlay
   cannot be drawn over the game.

Windows may show a "Windows protected your PC" notice for a new, unsigned app. Choose
*More info > Run anyway* if you trust where you got the file.

## Use

- The app watches your CS2 replays folder and reads new demos by itself (the first time takes a
  while for each demo). You can also drag a `.dem` file onto the window.
- Open a demo in CS2, then press **F8** to show or hide the overlay. It finds the demo you are
  watching. **Shift+F8** looks again, **F9** (or *Settings > Overlays > Move overlay*) unlocks the overlay so you can drag it where you want
  (press F9 again to lock it). All three keys can be changed in Settings.
- To drag the overlay, CS2 needs to let go of the mouse (press Shift+F2 or open the Esc menu), or
  move it from the desktop before you start the game.
- **Import matches** (Demos page) downloads the demos of your recent Valve matchmaking games
  for you, and the app checks again by itself when it starts and every hour (switch that off in
  *Settings > Import matchmaking games*). Steam must be running and signed in to the account you
  play on, and CS2 must be closed while it checks. The first check downloads a small free helper
  (boiler-writter, from GitHub) that asks the Steam app for your match list; while it asks, Steam
  shows you as playing CS2 for a few seconds. You get about your last 8 matches. For older ones,
  fill in *Older matches* in Settings (game authentication code, one share code and a Steam Web
  API key). Valve deletes match demos after about a month. Pasting a match share code
  (CSGO-xxxxx-...) into the link box works too.
- **Send feedback** (bottom of the sidebar) opens a short form for bugs and ideas.

## About the numbers

The app comes with weapon data from a set of demos, and adds everything you read yourself to it.
A shot counts as a **hit** when any bullet from it damaged an enemy (wallbangs included). A weapon's
top running speed is measured from demos. The "accurate speed" is a set fraction of that (34%), because the game's accuracy rule is not recorded in a
demo.

Player-view demos (recorded by one player on their own PC) only contain full data for that player.
The app shows "one player only" for them and counts only that player.

**Unusual stats** (a view on the match page scoreboard) lists numbers from one match that are far
outside the normal range: very fast reactions, head accuracy, accuracy in fights, crosshair snaps
onto enemies, the crosshair following enemies the player could not see, and kills through smoke or
walls. With a Steam Web API key saved under *Settings > Match import* it also shows each player's
account age, Steam level, CS2 hours and bans (and whether a ban came after the match). Players with
many unusual stats get an "UNUSUAL STATS" marker on every scoreboard view. This is not cheat
detection: good players trip these checks too. Use the "moments to watch" list to check in the demo.

**Ranks**: Valve matchmaking demos store every player's rank. The scoreboard shows a badge next
to each name (Premier CS Rating, or the Competitive / Wingman rank), your match card shows your
rank and what it became after the match, and the player section shows the rank before and after,
what was at stake for a win or a loss, and the win count. FACEIT and other third-party demos have
no ranks, so nothing is shown for them. Demos read before version 1.3 get their ranks the next
time the app starts (a quick look, under a second per demo).

## Safety and privacy

- The app does not touch the CS2 process: no injection and no reading of game memory. It uses Valve's
  Game State Integration feature (a config file that makes CS2 send data to `127.0.0.1`, your own
  PC) and reads `.dem` files. The overlay is a separate window.
- Match import uses the Steam app on your PC through the boiler-writter helper (the same one CS
  Demo Manager uses). It never sees your password and does not touch the CS2 process.
- Everything stays on your PC. Nothing is uploaded. (The Unusual stats view only asks Steam's
  official Web API for public profile facts, with your own key, when you have saved one.) Your data is in
  `%LOCALAPPDATA%\Postround` (settings, read demos, `app.log` if something goes wrong).
- This is an unofficial tool and is not affiliated with Valve.
- Updating from the old "CS2 Demo Overlay" keeps your data: the first start moves
  `%LOCALAPPDATA%\CS2DemoOverlay` to `%LOCALAPPDATA%\Postround`.

## Problems

- Overlay not showing: is CS2 in Fullscreen Windowed? Is the sidebar light "CS2 connected" on while a
  demo is open? If not, redo the connection setup and restart CS2.
- "Port 3000 is already in use": the app is already running, or another program uses that port.
- Anything else: open `%LOCALAPPDATA%\Postround\app.log` and attach it to a new issue on the
  [Issues](../../issues) page.

## For the developer: running from the code

Needs Python 3.12 on Windows. From this folder (the one with `app.py`):

```
py -3.12 -m pip install -r requirements.txt
py -3.12 app.py
```

The windows are drawn with Qt (the PySide6 package, about 300 MB, installed by the line above).
`cs2overlay/ui/qtk.py` lets the rest of the code use tkinter-style calls on top of Qt, so new
window code can be written the tkinter way.

Or double-click `start_app.bat` (with a console window), `start_app_hidden.vbs` (no console
window) or `make_shortcut.vbs` (puts a shortcut on your Desktop).

When running from the code, your data (read demos, settings, `app.log`) is kept in the `cache`
folder in this top folder. The installed app keeps it in `%LOCALAPPDATA%\Postround`.

## What is where

```
app.py                  start the app from here
start_app.bat           start with a console window
start_app_hidden.vbs    start with no console window
make_shortcut.vbs       Desktop shortcut
requirements.txt        Python packages the app needs
LICENSE                 MIT license
THIRD_PARTY_NOTICES.md  the other projects Postround uses, and their licenses
docs\images\            pictures for this README
cs2overlay\             the app's code
    app.py              the main window: Demos, Player stats, Settings
    paths.py            where the app's own files and your data are (APP_VERSION is here)
    ui\                 shared widgets (widgets.py), the demo cards, the rating rings
    pages\              the match page and the Player stats page
    stats\              numbers worked out from read demos: scoreboard and duels (matchstats),
                        ratings, unusual stats (suspicion), bad moments, gun data, movement speeds
    parsing\            reading .dem files (parse_demo, build_thresholds, matchinfo) and
                        downloading demos from links (demolinks)
    overlay\            the in-game overlay window, the CS2 connection, finding the demo you
                        watch, hotkeys (launcher.py), and lining up
                        CS2's live round clock with demo ticks (sync_test.py)
    steam\              Sign in through Steam, match import, public Steam profiles (profiles.py)
assets\                 icon, the CS2 connection file, map pictures, and (after
                        export_defaults) the built-in weapon data
packaging\              build_app.bat, the PyInstaller recipe and the installer script
scripts\                export_defaults.py, make_map_art.py, start_overlay.bat (overlay only)
```

Inside the code, modules import each other by their full name, for example
`from cs2overlay.stats import matchstats`. When you add a new module, add it to `APP_MODULES` in
`cs2overlay\app.py` and to `hiddenimports` in `packaging\cs2overlay.spec`.

To run a single part on its own, use `-m` from this top folder, for example
`py -3.12 -m cs2overlay.parsing.parse_demo my_match.dem --out out`.

## For the developer: making a release

1. Read plenty of demos in the app, then run `py -3.12 scripts\export_defaults.py`. It writes
   `assets\defaults` with weapon totals only (no player names, Steam IDs or demo names).
2. Double-click `packaging\build_app.bat`. It builds `dist\Postround` with PyInstaller and, if
   Inno Setup 6 is installed, `installer\Postround-Setup-<version>.exe` (both in this top
   folder).
3. Test the installer on a PC (or Windows Sandbox) that has no Python and no CS2 config.
4. Raise `APP_VERSION` in `cs2overlay\paths.py` for each release.
5. On GitHub, make a new release with the tag `v<version>` and attach the Setup `.exe`.

Portable use: put an empty file named `portable.txt` next to `Postround.exe` and the data is kept
in a `cache` folder there.

Map pictures: `py -3.12 scripts\make_map_art.py` draws them into `assets\map_images`. The app uses
the pictures in the `map_images` folder of its data folder, so copy them there (or add a picture
per map from the match page).

## Contributing

Bug reports and ideas are welcome on the [Issues](../../issues) page. Please attach `app.log`
for bugs. Pull requests are welcome too; keep new art original (no Valve or third-party
branding).

## License

[MIT](LICENSE). Third-party parts are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
