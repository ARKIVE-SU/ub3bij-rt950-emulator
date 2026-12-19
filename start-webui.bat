@echo off
REM SPDX-License-Identifier: 0BSD
REM One-click launcher for the UB3BIJ RT-950 Pro Emulator Web UI on Windows.
REM Drag and drop a .btf, .ffw, or mcu.bin onto this file, or run it with no arguments.
setlocal EnableExtensions
cd /d "%~dp0"

set "INPUT=%~1"
set "MCU="

if not "%INPUT%"=="" (
    set "EXT=%~x1"
    if /I "%EXT%"==".btf" (
        echo Unpacking BTF: "%INPUT%"
        python tools\fwunpack.py "%INPUT%"
        if errorlevel 1 goto :err
        for /f "delims=" %%F in ('dir /b /o-d /s work\mcu.bin 2^>nul') do if not defined MCU set "MCU=%%F"
    ) else if /I "%EXT%"==".ffw" (
        echo Unpacking FFW: "%INPUT%"
        python tools\fwunpack.py "%INPUT%"
        if errorlevel 1 goto :err
        for /f "delims=" %%F in ('dir /b /o-d /s work\mcu.bin 2^>nul') do if not defined MCU set "MCU=%%F"
    ) else (
        set "MCU=%INPUT%"
    )
) else (
    for /f "delims=" %%F in ('dir /b /s work\mcu.bin 2^>nul') do if not defined MCU set "MCU=%%F"
)

if not defined MCU (
    echo Usage: start-webui.bat path\to\firmware.btf ^| firmware.ffw ^| mcu.bin
    echo Or drag and drop a firmware file onto start-webui.bat.
    pause
    exit /b 1
)

echo Starting RT-950 Pro Emulator Web UI with: "%MCU%"
echo Open http://127.0.0.1:8950 in your browser (Ctrl+C here to stop).
start "" /b cmd /c "timeout /t 4 >nul && start http://127.0.0.1:8950"
python emu\webui.py "%MCU%"
goto :eof

:err
echo Failed to unpack firmware.
pause
exit /b 1
