@echo off
cd /d "%~dp0"
setlocal
set "BAT_PATH=%~dp0run_daily.bat"

echo Registering two daily tasks:
echo   09:30  morning : fetch + scan + push
echo   18:00  evening : fetch + scan + push (incremental)
echo.

call :create "XHS_Compliance_0930" "09:30" "morning"
call :create "XHS_Compliance_1800" "18:00" "evening"

echo.
echo Current registration:
schtasks /query /tn "XHS_Compliance_0930" /fo list 2>nul | findstr /C:"TaskName" /C:"Next Run Time"
schtasks /query /tn "XHS_Compliance_1800" /fo list 2>nul | findstr /C:"TaskName" /C:"Next Run Time"
echo.
echo Run now  : schtasks /run /tn "XHS_Compliance_1800"
echo Query    : schtasks /query /tn "XHS_Compliance_1800" /v /fo list
echo Delete   : schtasks /delete /tn "XHS_Compliance_0930" /f
echo            schtasks /delete /tn "XHS_Compliance_1800" /f
echo.
echo Notes:
echo   - Both tasks fetch the last 3 days; already-scanned notes are skipped,
echo     so nothing is detected or pushed twice.
echo   - Only one summary per day is guaranteed unique: use --daily-incremental.
echo   - Tasks run "only when the user is logged on" by default. Enable
echo     "Run task as soon as possible after a scheduled start is missed" in
echo     Task Scheduler if the machine may be off.
echo   - Needs admin rights. Right-click and "Run as administrator" if denied.
pause
exit /b 0

:create
set "TNAME=%~1"
set "TTIME=%~2"
set "TMODE=%~3"
schtasks /create /tn "%TNAME%" /tr "\"%BAT_PATH%\" %TMODE%" /sc daily /st %TTIME% /f
if errorlevel 1 (
  echo [FAIL] %TNAME% (%TTIME%) - permission denied? run as administrator.
) else (
  echo [OK]   %TNAME% daily at %TTIME% (mode %TMODE%)
)
exit /b 0
