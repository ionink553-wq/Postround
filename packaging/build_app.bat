@echo off
REM Builds the installable app. Needs Python 3.12 (py -3.12) and an internet connection.
REM   1. (optional, once you have read plenty of demos)  py -3.12 scripts\export_defaults.py
REM   2. double-click this file (it is in the "packaging" folder)
REM The program ends up in dist\Postround in the project's top folder. If Inno Setup 6 is
REM installed, the installer (Setup .exe) is made as well, in the "installer" folder there.
setlocal
REM work from the project's top folder (one up from this file)
cd /d "%~dp0.."

echo === Installing the build tools ===
py -3.12 -m pip install --upgrade pip
py -3.12 -m pip install -r requirements.txt
if errorlevel 1 goto fail

if exist "assets\defaults\speed_hist.json" goto have_defaults
echo.
echo NOTE: no "assets\defaults" folder yet, so this build has no built-in data.
echo       Run  py -3.12 scripts\export_defaults.py  first if you want it included.
echo.
:have_defaults

echo === Building the app ===
py -3.12 -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\cs2overlay.spec
if errorlevel 1 goto fail

echo === Checking the built app has everything it needs ===
start /wait "" "dist\Postround\Postround.exe" --selftest
set SELFTEST=%errorlevel%
if exist "%LOCALAPPDATA%\Postround\selftest.txt" type "%LOCALAPPDATA%\Postround\selftest.txt"
if "%SELFTEST%"=="0" goto selftest_ok
echo.
echo THE SELF-TEST FOUND PROBLEMS (listed above). Do not hand this build to anyone yet.
echo Send me the list above and I will fix it.
goto fail
:selftest_ok

for /f %%v in ('py -3.12 -c "from cs2overlay import paths; print(paths.APP_VERSION)"') do set APPVER=%%v

set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%ISCC%" goto make_installer
echo.
echo The app is built: dist\Postround\Postround.exe
echo To also make a Setup .exe, install Inno Setup 6 (https://jrsoftware.org/isinfo.php)
echo and run this file again.
goto end

:make_installer
echo === Making the installer (version %APPVER%) ===
"%ISCC%" /DAppVersion=%APPVER% packaging\installer.iss
if errorlevel 1 goto fail
echo.
echo Done: installer\Postround-Setup-%APPVER%.exe
goto end

:fail
echo.
echo The build stopped because of an error (see above).
exit /b 1

:end
endlocal
