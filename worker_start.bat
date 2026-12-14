@echo off
rem Starts the AI worker (photo search and faces) in this window. The server must be running
rem (server_start.bat). The first run asks for the admin account once to register the worker.
rem Ctrl+C stops it after the current photo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\app\worker.ps1" %*
set CODE=%ERRORLEVEL%
if not "%CODE%"=="0" pause
exit /b %CODE%
