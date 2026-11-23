@echo off
cd /d "%~dp0"
setlocal enabledelayedexpansion
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
if not exist "logs" mkdir "logs"
set LOG=logs\daily_push.log

rem Absolute python path: this task may run as SYSTEM, which has no per-user PATH.
rem Python here is a per-user install under %LOCALAPPDATA%, invisible to SYSTEM.
set "PY=C:\Users\zssj\AppData\Local\Programs\Python\Python313\python.exe"
if not exist "%PY%" set "PY=python"

rem Usage:
rem   run_daily.bat morning  = fetch + scan + push (morning shift)
rem   run_daily.bat          = fetch + scan + push (default, evening)
rem Keep this file ASCII-only. UTF-8 Chinese in .bat breaks cmd parsing.

set MODE=%~1
if "%MODE%"=="" set MODE=evening

echo. >> "%LOG%"
echo ================================================== >> "%LOG%"
echo [!date! !time!] daily job start (mode=%MODE%) >> "%LOG%"

rem [1/3] fetch last 3 days from pgy (data has T+1~T+2 delay)
echo [!date! !time!] [1/3] fetch pgy last 3 days >> "%LOG%"
"%PY%" tools\pgy_fetch.py --days 3 >> "%LOG%" 2>&1
echo [!date! !time!] [1/3] done, exit=!ERRORLEVEL! >> "%LOG%"

rem [2/3] scan inbox (needs XHS-Downloader api on 5556)
netstat -ano | findstr /R /C:":5556 .*LISTENING" >nul
if errorlevel 1 (
  echo [!date! !time!] [warn] downloader not running, starting >> "%LOG%"
  start "" "XHS-Downloader(1)\XHS-Downloader\start_web.bat"
  ping -n 21 127.0.0.1 >nul
)

echo [!date! !time!] [2/3] scan inbox >> "%LOG%"
"%PY%" -m xhs_compliance --inbox --quiet >> "%LOG%" 2>&1
echo [!date! !time!] [2/3] done, exit=!ERRORLEVEL! >> "%LOG%"

rem [2.5] file server on 8099, used by the xlsx link in the message
netstat -ano | findstr /R /C:":8099 .*LISTENING" >nul
if errorlevel 1 (
  echo [!date! !time!] [warn] file server not running, starting >> "%LOG%"
  start "" cmd /c "start_file_server.bat"
  ping -n 8 127.0.0.1 >nul
)

rem [3/3] push daily summary (incremental: only new records since last push)
if /i "%MODE%"=="morning" (
  echo [!date! !time!] [3/3] push morning summary >> "%LOG%"
  "%PY%" -m xhs_compliance --daily-push --daily-incremental >> "%LOG%" 2>&1
  echo [!date! !time!] [3/3] done, exit=!ERRORLEVEL! >> "%LOG%"
) else (
  echo [!date! !time!] [3/3] push evening summary >> "%LOG%"
  "%PY%" -m xhs_compliance --daily-push --daily-incremental >> "%LOG%" 2>&1
  echo [!date! !time!] [3/3] done, exit=!ERRORLEVEL! >> "%LOG%"
)

echo [!date! !time!] daily job end >> "%LOG%"
