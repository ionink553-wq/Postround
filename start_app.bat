@echo off
cd /d "%~dp0"
echo Checking the window library (one-time install of PySide6, about 300 MB the first time) ...
py -3.12 -m pip install PySide6 --quiet --disable-pip-version-check
echo Starting the Postround app. Leave this window open (you can minimize it).
py -3.12 app.py
pause
