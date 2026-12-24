@echo off
REM SPDX-License-Identifier: 0BSD
REM RT-950 Pro emulator: double-click, then drop a firmware file into the page that opens,
REM or drop the file onto this one.
setlocal
cd /d "%~dp0"
title RT-950 Pro emulator
set "PY=python"
if exist "python\python.exe" (
    set "PY=%~dp0python\python.exe"
    set "PYTHONHOME=%~dp0python"
    set "PYTHONPATH="
    set "PYTHONNOUSERSITE=1"
)
if not exist "tools-bin\renode_1.17.1-portable\renode.exe" (
    echo First start: getting Renode, about 100 MB...
    "%PY%" tools\setup_renode.py --install || goto :err
)
"%PY%" emu\start.py %*
if errorlevel 1 goto :err
goto :eof
:err
echo.
echo It did not start. Without the full package you need Python 3.10+ with Pillow: pip install pillow
pause
