@echo off
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
%PY% --version || (echo Install Python from python.org and tick "Add python.exe to PATH". & pause & exit /b 1)
%PY% job_report.py --setup || (pause & exit /b 1)
echo.
echo Testing the company feeds and Gmail...
%PY% job_report.py --check
echo.
echo Building a preview (nothing is emailed)...
%PY% job_report.py --preview
echo.
choice /M "Turn on the daily 11:00 AM email"
if errorlevel 2 (pause & exit /b 0)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0schedule.ps1"
pause
