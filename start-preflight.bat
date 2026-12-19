@echo off
REM SPDX-License-Identifier: 0BSD
REM One-click pre-flight firmware safety checker for Radtel RT-950 Pro (Windows).
REM Double-click to open the drag-and-drop web checker, or drop a .btf/.ffw/.bin onto this file.
setlocal EnableExtensions
cd /d "%~dp0"

if not "%~1"=="" (
    set "REP=%~dpn1.preflight.html"
    echo Checking "%~1" ...
    python tools\preflight.py "%~1" --ptt --html "%REP%"
    if exist "%REP%" start "" "%REP%"
    pause
    goto :eof
)

echo Starting RT-950 Pro Pre-Flight Checker on http://127.0.0.1:8951
start "" /b cmd /c "timeout /t 2 >nul && start http://127.0.0.1:8951"
python tools\preflight.py --serve --port 8951
