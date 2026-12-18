@echo off
REM The older, app-less way: only the overlay and its hotkeys, watching one demo folder.
REM Most of the time use start_app.bat in the top folder instead.
cd /d "%~dp0.."
echo Starting the CS2 demo overlay launcher. Leave this window open (you can minimize it).
py -3.12 -m cs2overlay.overlay.launcher --demos "F:\C drive stuff\Desktop\Demos"
pause
