@echo off
rem Opens the MediaManager desktop app (the server must already run).
rem Extra arguments are passed on, for example: client_start.bat -Dev
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\app\client_start.ps1" %*
set CODE=%ERRORLEVEL%
if not "%CODE%"=="0" pause
exit /b %CODE%
