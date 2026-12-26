@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0lmclaude.ps1" %*
exit /b %ERRORLEVEL%
