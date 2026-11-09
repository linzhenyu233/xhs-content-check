@echo off
REM Scan already-downloaded content (reads ExploreData.db, no downloader needed).
REM Usage:
REM   run_scan_local.bat                 -> scan all locally recorded notes
REM   run_scan_local.bat <author id>     -> scan one author
REM   run_scan_local.bat <note id>       -> scan one note
cd /d "%~dp0"
if "%~1"=="" (
  python -m xhs_compliance --all-local
) else (
  python -m xhs_compliance "%~1"
)
pause
