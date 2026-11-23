@echo off
cd /d "%~dp0"
if not exist "logs" mkdir "logs"

rem Absolute pythonw path: this may run as SYSTEM (no per-user PATH)
set "PYW=C:\Users\zssj\AppData\Local\Programs\Python\Python313\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw"

netstat -ano | findstr /R /C:":8099 .*LISTENING" >nul
if not errorlevel 1 (
  echo File server already running on 8099.
  exit /b 0
)

rem pythonw = no console window, keeps running in background
start "" "%PYW%" -m xhs_compliance.fileserver --port 8099 --dir reports/daily
ping -n 4 127.0.0.1 >nul
echo File server started in background.
echo URL: http://THIS_HOST_IP:8099/   Dir: reports\daily
echo Stop with: tools\stop_hidden.bat
