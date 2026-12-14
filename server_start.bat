@echo off
rem Starts the MediaManager database and server (new database changes are applied after a backup).
rem Then open the app with client_start.bat. Stop the server with tools\app\stop.ps1.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\app\launch.ps1" -ServerOnly %*
set CODE=%ERRORLEVEL%
if not "%CODE%"=="0" pause
exit /b %CODE%
