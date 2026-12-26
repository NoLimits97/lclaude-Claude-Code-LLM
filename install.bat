@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "PYEXE="
where python >nul 2>nul
if not errorlevel 1 set "PYEXE=python"

if "%PYEXE%"=="" (
    where py >nul 2>nul
    if not errorlevel 1 set "PYEXE=py -3"
)

if "%PYEXE%"=="" (
    echo [ERROR] Python 3 not found in PATH.
    echo Please install Python 3 or run: "C:\path\to\python.exe" "%~dp0install.py"
    pause
    exit /b 1
)

%PYEXE% "%~dp0install.py" %*
set "RESULT=%ERRORLEVEL%"
pause
exit /b %RESULT%
