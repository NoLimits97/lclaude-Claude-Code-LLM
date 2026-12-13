@echo off
chcp 65001 >nul
echo Removing lclaude files (your original ~/.claude/settings.json will NOT be touched)...
del /q "%USERPROFILE%\.local\bin\lclaude.cmd" 2>nul
del /q "%USERPROFILE%\.local\bin\lclaude.ps1" 2>nul
del /q "%USERPROFILE%\.local\bin\lclaude_cycle.ps1" 2>nul
del /q "%USERPROFILE%\.claude\lclaude.json" 2>nul
del /q "%USERPROFILE%\.claude\lclaude-local.settings.json" 2>nul
del /q "%USERPROFILE%\.claude\lclaude-local-mcp.settings.json" 2>nul
del /q "%USERPROFILE%\.claude\cycle_hook.py" 2>nul
del /q "%USERPROFILE%\.claude\cycle_system_prompt.md" 2>nul
if exist "%USERPROFILE%\.claude\lclaude_repomap" rmdir /s /q "%USERPROFILE%\.claude\lclaude_repomap" 2>nul
echo Done.
pause
