@echo off
cd /d "%~dp0"
setlocal enabledelayedexpansion

set "DL_BAT=XHS-Downloader(1)\XHS-Downloader\start_web.bat"
set "FS_BAT=start_file_server.bat"

if /i "%~1"=="start"   goto :start
if /i "%~1"=="stop"    goto :stop
if /i "%~1"=="restart" goto :restart
if /i "%~1"=="status"  goto :status
if /i "%~1"=="run"     goto :run
if /i "%~1"=="tasks"   goto :tasks
goto :help

:start
echo ==========================================
echo   Starting services
echo ==========================================
echo.
echo [1/2] XHS-Downloader API   port 5556
call "%~dp0%DL_BAT%"
echo [2/2] Report file server   port 8099
cd /d "%~dp0"
call "%~dp0%FS_BAT%"
echo.
call :show_status
exit /b 0

:stop
echo Stopping services...
call "%~dp0tools\stop_hidden.bat"
exit /b 0

:restart
echo Restarting services...
call "%~dp0tools\stop_hidden.bat" >nul 2>&1
ping -n 3 127.0.0.1 >nul
call "%~f0" start
exit /b 0

:status
call :show_status
echo.
echo Scheduled tasks:
schtasks /query /tn "XHS_Compliance_0930" /fo list 2>nul | findstr /C:"TaskName" /C:"Next Run Time"
schtasks /query /tn "XHS_Compliance_1800" /fo list 2>nul | findstr /C:"TaskName" /C:"Next Run Time"
exit /b 0

:run
echo Running full pipeline (fetch - scan - push)...
echo.
echo Step 1/1: see logs\daily_push.log for detail
call "%~dp0run_daily.bat" evening
echo.
echo Done. Check logs\daily_push.log
exit /b 0

:tasks
echo Registering scheduled tasks (needs admin)...
call "%~dp0install_daily_task.bat"
exit /b 0

:show_status
set "DL=DOWN"
set "FS=DOWN"
netstat -ano | findstr /R /C:":5556 .*LISTENING" >nul && set "DL=UP"
netstat -ano | findstr /R /C:":8099 .*LISTENING" >nul && set "FS=UP"
echo ==========================================
echo   Service status
echo ==========================================
echo   Downloader API   :5556  %DL%
echo   File server     :8099  %FS%
exit /b 0

:help
echo Usage: xhs.bat ^<command^>
echo.
echo   start     Start all background services
echo   stop      Stop all services
echo   restart   Restart all services
echo   status    Show service and task status
echo   run       Run full pipeline now (fetch - scan - push)
echo   tasks     Register 09:30 / 18:00 tasks (needs admin)
echo.
echo First deploy: xhs.bat tasks
exit /b 0
