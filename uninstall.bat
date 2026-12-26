@echo off
chcp 65001 >nul
if not exist "%USERPROFILE%\.claude-local\lmclaude\lmclaude.json" exit /b 1
echo Removing lmclaude files (your original ~/.claude/settings.json will NOT be touched)...
del /q "%USERPROFILE%\.local\bin\lmclaude.cmd" 2>nul
del /q "%USERPROFILE%\.local\bin\lmclaude.ps1" 2>nul
del /q "%USERPROFILE%\.local\bin\lmclaude_cycle.ps1" 2>nul
del /q "%USERPROFILE%\.claude-local\lmclaude\lmclaude.json" 2>nul
del /q "%USERPROFILE%\.claude-local\lmclaude\lmclaude-local.settings.json" 2>nul
del /q "%USERPROFILE%\.claude-local\lmclaude\lmclaude-local-mcp.settings.json" 2>nul
del /q "%USERPROFILE%\.claude-local\lmclaude\context_builder.py" 2>nul
del /q "%USERPROFILE%\.claude-local\lmclaude\session_hook.py" 2>nul
del /q "%USERPROFILE%\.claude-local\lmclaude\lmclaude_init.ps1" 2>nul
del /q "%USERPROFILE%\.claude-local\lmclaude\cycle_hook.py" 2>nul
del /q "%USERPROFILE%\.claude-local\lmclaude\cycle_system_prompt.md" 2>nul
if exist "%USERPROFILE%\.claude-local\lmclaude\lmclaude_repomap" rmdir /s /q "%USERPROFILE%\.claude-local\lmclaude\lmclaude_repomap" 2>nul
rd "%USERPROFILE%\.claude-local\lmclaude" 2>nul
echo Local Claude history and project memory were kept.
pause
