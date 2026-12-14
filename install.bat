@echo off
rem Installs or updates MediaManager: Python packages, database and new database changes (after a backup).
rem Extra arguments are passed on, for example: install.bat -BuildApp
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\app\install.ps1" %*
set CODE=%ERRORLEVEL%
if not "%CODE%"=="0" pause
exit /b %CODE%
