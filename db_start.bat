@echo off
rem Starts the MediaManager database and applies new database changes.
rem Extra arguments are passed on, for example: db_start.bat -NoMigrate
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\app\db_start.ps1" %*
set CODE=%ERRORLEVEL%
if not "%CODE%"=="0" pause
exit /b %CODE%
