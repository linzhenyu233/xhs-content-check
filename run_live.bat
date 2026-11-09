@echo off
REM Live check: download a note via XHS-Downloader api and check it.
REM Start the downloader api first: XHS-Downloader(1)\XHS-Downloader\start_web.bat
REM Usage: run_live.bat "https://www.xiaohongshu.com/explore/xxxx?xsec_token=..."
cd /d "%~dp0"
if "%~1"=="" (
  echo Usage: run_live.bat "https://www.xiaohongshu.com/explore/<note id>?xsec_token=..."
  exit /b 2
)
python -m xhs_compliance "%~1" --expect diamond
pause
