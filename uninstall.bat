@echo off
chcp 65001 >nul
echo Removing lclaude files (your original ~/.claude/settings.json will NOT be touched)...
del /q "%USERPROFILE%\.local\bin\lclaude.cmd" 2>nul
del /q "%USERPROFILE%\.local\bin\lclaude.ps1" 2>nul
del /q "%USERPROFILE%\.local\bin\lclaude_cycle.ps1" 2>nul
del /q "%USERPROFILE%\.local\bin\model_presets.py" 2>nul
del /q "%USERPROFILE%\.local\bin\basalt_setup.py" 2>nul
del /q "%USERPROFILE%\.claude\lclaude.json" 2>nul
del /q "%USERPROFILE%\.claude\lclaude-local.settings.json" 2>nul
del /q "%USERPROFILE%\.claude\lclaude-local-mcp.settings.json" 2>nul
del /q "%USERPROFILE%\.claude\cycle_hook.py" 2>nul
del /q "%USERPROFILE%\.claude\cycle_system_prompt.md" 2>nul
del /q "%USERPROFILE%\.claude\model_presets.py" 2>nul
del /q "%USERPROFILE%\.claude\basalt_setup.py" 2>nul
del /q "%USERPROFILE%\.claude\start_basalt.bat" 2>nul
echo.
echo lclaude scripts removed. Downloaded models and Basalt engines are KEPT by default.
set "REMOVE_BIG="
set /p REMOVE_BIG=Also remove downloaded models and Basalt? [y/N]:
if /i not "%REMOVE_BIG%"=="y" goto :done
rd /s /q "%LOCALAPPDATA%\lclaude\basalt" 2>nul
rd /s /q "%USERPROFILE%\.claude\models" 2>nul
rd /s /q "%USERPROFILE%\.claude\basalt" 2>nul
echo Downloaded models and Basalt removed.
:done
echo Done.
pause