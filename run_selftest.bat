@echo off
REM Offline self test: rule engine + vision + end-to-end alert pipeline. No network needed.
cd /d "%~dp0"
python -m xhs_compliance --self-test
pause
