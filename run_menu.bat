@echo off
REM Console menu - the easy way: just pick a number, no commands to remember.
REM Tip: enlarge the window (right click title bar -> Properties -> Layout) to about 110x32.
title XHS compliance console
cd /d "%~dp0"
python -m xhs_compliance.menu
echo.
pause
