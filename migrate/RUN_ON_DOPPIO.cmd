@echo off
REM Read-only check. This does not install software or change NVIDIA settings.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Migrate-To-DOPPIO.ps1" %*
echo.
echo Exit code %ERRORLEVEL%. The report is last_report.txt in this folder.
pause
