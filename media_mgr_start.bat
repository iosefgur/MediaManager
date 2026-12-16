@echo off
rem Starts MediaManager: checks the server and the AI worker, starts what is not running, then opens the app.
rem Extra arguments are passed on: -NoWorker (without the AI worker), -Check (report only).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\app\start_all.ps1" %*
set CODE=%ERRORLEVEL%
if not "%CODE%"=="0" pause
exit /b %CODE%
