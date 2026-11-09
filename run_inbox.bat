@echo off
REM Daily flow: drop the Pugongying (pgy) export into inbox\ then run this.
REM It reads note links from the export and only checks NEW notes (incremental).
REM
REM   run_inbox.bat                 -> read inbox\ folder
REM   run_inbox.bat path\to\file.xlsx -> read a specific export file
REM   run_inbox.bat --list-inbox    -> only list parsed links, do not check
cd /d "%~dp0"
if "%~1"=="" (
  python -m xhs_compliance --inbox
) else (
  python -m xhs_compliance --inbox "%~1"
)
pause
