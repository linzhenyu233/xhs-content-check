@echo off
echo Stopping background services...

for /f "tokens=5" %%a in ('netstat -ano ^| findstr /R /C:":8099 .*LISTENING"') do (
  echo   killing file server PID=%%a
  taskkill /F /PID %%a >nul 2>&1
)

taskkill /F /IM main.exe >nul 2>&1
if errorlevel 1 (
  echo   downloader not running
) else (
  echo   downloader stopped
)

echo.
echo Done. Ports 8099 / 5556 released.
