@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0lclaude.ps1" %*
exit /b %ERRORLEVEL%
