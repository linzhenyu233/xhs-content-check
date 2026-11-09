@echo off
cd /d "%~dp0"
setlocal
set "TASK=XHS_Services"

echo Registering logon autostart: %TASK%
echo Command: xhs.bat start  (downloader + file server)
echo.

schtasks /create /tn "%TASK%" /tr "\"%~dp0xhs.bat\" start" /sc onlogon /rl highest /f
if errorlevel 1 (
  echo.
  echo [FAIL] Registration failed. Run this script as administrator.
  pause
  exit /b 1
)

echo.
echo [OK] Services will start automatically when this user logs on.
echo.
echo Run now   : schtasks /run /tn "%TASK%"
echo Query     : schtasks /query /tn "%TASK%" /v /fo list
echo Delete    : schtasks /delete /tn "%TASK%" /f
echo.
echo Notes:
echo   1. This is "on logon". If the server stays logged off, services will
echo      not start. For "on boot" use: /sc onstart /ru SYSTEM
echo      (SYSTEM may not find python on PATH - verify on the server first).
echo   2. Re-run this script after moving the project, it stores absolute paths.
pause
