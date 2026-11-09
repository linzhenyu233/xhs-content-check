@echo off
REM Run built-in fixtures to see what an alert looks like (PASS / WARN / ALERT).
cd /d "%~dp0"
python -m xhs_compliance --fixtures
pause
