@echo off
cd /d "%~dp0"
if exist log.txt for %%F in (log.txt) do if %%~zF GTR 500000 del log.txt
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
%PY% job_report.py --scheduled >> log.txt 2>&1
