param(
    [string]$Mode = "",
    [string]$Preset = "",
    [switch]$NoCommit,
    [int]$Minutes = 0,
    [int]$WarnBefore = -1,
    [int]$CtxLeft = -1,
    [int]$IdleTimeoutMin = 10,
    [int]$MaxCycles = -1,
    [int]$PauseSeconds = 8,
    [int]$PollSeconds = 4,
    [int]$FinishGraceSeconds = 5,
    [string]$Prompt = "",
    [string]$PromptFile = ""
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding  = [System.Text.Encoding]::UTF8

$ErrorActionPreference = "Continue"

$ProjectDir = (Get-Location).Path
$ClaudeDir = Join-Path $env:USERPROFILE ".claude"
if (-not [string]::IsNullOrWhiteSpace($env:LCLAUDE_CONFIG)) {
    $ConfigPath = $env:LCLAUDE_CONFIG
} else {
    $ConfigPath = Join-Path $ClaudeDir "lclaude.json"
}
$HookScript = Join-Path $ClaudeDir "cycle_hook.py"
$CycleSysPrompt = Join-Path $ClaudeDir "cycle_system_prompt.md"
$PresetsScript = Join-Path $PSScriptRoot "model_presets.py"

# Load universal config
$BaseUrl = "http://127.0.0.1:8080"
$AuthToken = "basalt"
$ModelName = "qwen4-35b-a3b"
$PyExe = ""
$Monochrome = $true
$RawCfg = $null

if (Test-Path -LiteralPath $ConfigPath) {
    try {
        $cfg = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $RawCfg = $cfg
        if ($cfg.base_url)   { $BaseUrl = "$($cfg.base_url)".TrimEnd("/") }
        if ($cfg.auth_token) { $AuthToken = "$($cfg.auth_token)" }
        if ($cfg.model)      { $ModelName = "$($cfg.model)" }
        if ($cfg.python_exe) { $PyExe = "$($cfg.python_exe)" }
        if ($null -ne $cfg.monochrome) { $Monochrome = [bool]$cfg.monochrome }
    } catch {}
}

function Write-Info([string]$text) {
    if ($env:NO_COLOR -eq "1") { Write-Host $text } else { Write-Host $text -ForegroundColor Cyan }
}

$ClaudeCmd = Get-Command claude -ErrorAction SilentlyContinue
$ClaudeExe = if ($ClaudeCmd) { $ClaudeCmd.Source } else { Join-Path $PSScriptRoot "claude.exe" }
if (-not (Test-Path -LiteralPath $ClaudeExe)) {
    Write-Host "Ошибка: claude.exe не найден." -ForegroundColor Red
    exit 1
}
if (-not (Test-Path -LiteralPath $HookScript)) {
    Write-Host "Ошибка: хук $HookScript не найден. Запустите install.bat." -ForegroundColor Red
    exit 1
}

if ([string]::IsNullOrWhiteSpace($PyExe) -or -not (Test-Path -LiteralPath $PyExe)) {
    if (-not [string]::IsNullOrWhiteSpace($env:LCLAUDE_PYTHON) -and (Test-Path -LiteralPath $env:LCLAUDE_PYTHON)) {
        $PyExe = $env:LCLAUDE_PYTHON
    }
}
if ([string]::IsNullOrWhiteSpace($PyExe) -or -not (Test-Path -LiteralPath $PyExe)) {
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pyCmd) { $PyExe = $pyCmd.Source }
}
if ([string]::IsNullOrWhiteSpace($PyExe) -or -not (Test-Path -LiteralPath $PyExe)) {
    Write-Host "Ошибка: Python не найден (укажите python_exe в $ConfigPath или добавьте python в PATH)." -ForegroundColor Red
    exit 1
}

# Effective settings via model_presets.py (single source of truth: CLI > preset > config > defaults).
function Invoke-ResolveSettings {
    param([string]$PresetOverride = "")
    if (-not (Test-Path -LiteralPath $PresetsScript)) { return $null }
    $pyArgs = @($PresetsScript, "--resolve", "--json", "--config", $ConfigPath)
    if (-not [string]::IsNullOrWhiteSpace($PresetOverride)) { $pyArgs += @("--preset", $PresetOverride) }
    try {
        $out = & $PyExe @pyArgs 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        $json = (@($out) -join "`n").Trim()
        if (-not $json) { return $null }
        return ($json | ConvertFrom-Json)
    } catch { return $null }
}
$EffSettings = Invoke-ResolveSettings -PresetOverride $Preset
if ($null -ne $EffSettings) {
    if ($EffSettings.model) { $ModelName = "$($EffSettings.model)" }
}

# --no-commit flag or config field "no_commit" -> skip auto-commits
if ($NoCommit) { $AutoCommit = $false }
elseif ($null -ne $EffSettings -and $EffSettings.no_commit) { $AutoCommit = $false }
elseif ($null -ne $RawCfg -and $RawCfg.no_commit) { $AutoCommit = $false }
else { $AutoCommit = $true }

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host " lclaude --cycle | Автономный итерационный режим            " -ForegroundColor Cyan
Write-Host " Папка проекта: $ProjectDir" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

if ([string]::IsNullOrWhiteSpace($Mode)) {
    Write-Host "Профиль инструментов:"
    Write-Host " [1] Локальный ($ModelName, MCP выкл.) [Enter]" -ForegroundColor Green
    Write-Host " [2] Локальный ($ModelName + MCP)"
    $mPick = (Read-Host "Выберите профиль (1/2)").Trim()
    $Mode = if ($mPick -eq "2") { "local-mcp" } else { "local" }
}

# Priority: explicit CLI (--minutes/--warn-before/--ctx-left) > --preset > config > safe defaults.
$cfgHasMinutes = ($null -ne $RawCfg -and $null -ne $RawCfg.minutes)
$cfgHasPreset = ($null -ne $RawCfg -and -not [string]::IsNullOrWhiteSpace("$($RawCfg.preset)"))

if ($Minutes -le 0 -and $null -ne $EffSettings) { $Minutes = [int]$EffSettings.minutes }

if ($Minutes -le 0) {
    # v1-compatible interactive prompt only when nothing preset/config-driven is known.
    if (-not $cfgHasMinutes -and -not $cfgHasPreset -and [string]::IsNullOrWhiteSpace($Preset)) {
        $ans = (Read-Host "Лимит времени на 1 цикл в минутах (сворачивание за $WarnBefore мин до конца) [60]").Trim()
        $Minutes = if ($ans -match '^\d+$' -and [int]$ans -ge 2) { [int]$ans } else { 60 }
    } else {
        $Minutes = 60
    }
}

if ($WarnBefore -lt 0) {
    $WarnBefore = if ($null -ne $EffSettings) { [int]$EffSettings.warn_before } else { 8 }
}
if ($CtxLeft -lt 0) {
    $CtxLeft = if ($null -ne $EffSettings) { [int]$EffSettings.ctx_left } else { 24000 }
}

if ($MaxCycles -lt 0) {
    $ans = (Read-Host "Максимум циклов (0 = бесконечно до STATUS: ALL_DONE) [10]").Trim()
    $MaxCycles = if ($ans -match '^\d+$') { [int]$ans } else { 10 }
}

if ([string]::IsNullOrWhiteSpace($Prompt) -and [string]::IsNullOrWhiteSpace($PromptFile)) {
    $autoPromptFiles = @(
        (Join-Path $ProjectDir "cycle_prompt.txt"),
        (Join-Path $ProjectDir "new_files\cycle_prompt.txt")
    )
    $foundFile = $autoPromptFiles | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if ($foundFile) {
        $useFound = (Read-Host "Найден файл промпта '$foundFile'. Использовать его? [Y/n]").Trim().ToLower()
        if ($useFound -notin @("n", "no", "н", "нет")) {
            $PromptFile = $foundFile
        }
    }
    if ([string]::IsNullOrWhiteSpace($PromptFile)) {
        $Prompt = (Read-Host "Задача для автономного цикла (Enter = продолжать по SPEC.md / memory.md / CLAUDE.md)").Trim()
    }
}

if (-not [string]::IsNullOrWhiteSpace($PromptFile)) {
    if (-not (Test-Path -LiteralPath $PromptFile)) {
        Write-Host "Ошибка: файл промпта не найден: $PromptFile" -ForegroundColor Red
        exit 1
    }
    $Prompt = Get-Content -LiteralPath $PromptFile -Raw -Encoding UTF8
}

if ([string]::IsNullOrWhiteSpace($Prompt)) {
    $Prompt = "Ты в автономном итерационном цикле: пользователя рядом нет, не задавай вопросов. Продолжай работу по SPEC.md, CLAUDE.md и memory.md. Когда хук сообщит о завершении цикла — сразу кратко запиши итоги в memory.md (1. Что сделано, 2. На чём остановился, 3. Куда двигаться дальше; если этап завершён — STATUS: STAGE_DONE; если всё выполнено — STATUS: ALL_DONE) и заверши ответ."
}

$BaseSettingsFile = if ($Mode -eq "local-mcp") {
    Join-Path $ClaudeDir "lclaude-local-mcp.settings.json"
} else {
    Join-Path $ClaudeDir "lclaude-local.settings.json"
}
if (-not (Test-Path -LiteralPath $BaseSettingsFile)) {
    Write-Host "Ошибка: файл настроек не найден: $BaseSettingsFile" -ForegroundColor Red
    exit 1
}

$RunId = [Guid]::NewGuid().ToString("N").Substring(0, 10)
$StateDir = Join-Path $env:TEMP "lclaude_cycle\$RunId"
$LogDir = Join-Path $env:TEMP "lclaude_cycle\logs"
New-Item -ItemType Directory -Force -Path $StateDir, $LogDir | Out-Null

$CycleDoneFlag = Join-Path $StateDir ".cycle_done"
$AllDoneFlag = Join-Path $StateDir ".all_done"
$MergedSettingsPath = Join-Path $StateDir "cycle.settings.json"

$pyHookFwd = $PyExe.Replace("\", "/")
$hookFwd = $HookScript.Replace("\", "/")
$hookCmd = "`"$pyHookFwd`" `"$hookFwd`""

$settingsObj = Get-Content -LiteralPath $BaseSettingsFile -Raw -Encoding UTF8 | ConvertFrom-Json
$hookEntry = @(@{ hooks = @(@{ type = "command"; command = $hookCmd }) })
$hooksObj = [PSCustomObject]@{
    SessionStart = $hookEntry
    PostToolUse  = $hookEntry
    Stop         = $hookEntry
}
$settingsObj | Add-Member -NotePropertyName "hooks" -NotePropertyValue $hooksObj -Force
$settingsObj | Add-Member -NotePropertyName "skipDangerousModePermissionPrompt" -NotePropertyValue $true -Force
$settingsJson = $settingsObj | ConvertTo-Json -Depth 10
[System.IO.File]::WriteAllText($MergedSettingsPath, $settingsJson, (New-Object System.Text.UTF8Encoding($false)))

function Get-AuthHeaders {
    return @{ "Authorization" = "Bearer $AuthToken" }
}

function Test-ServerLoaded {
    try {
        $m = Invoke-RestMethod -Uri "$BaseUrl/v1/models" -Headers (Get-AuthHeaders) -TimeoutSec 3 -ErrorAction Stop
        $items = @(if ($m.data) { $m.data } else { $m.models })
        if ($items.Count -gt 0) {
            if ($null -eq $items[0].status -or $items[0].status.value -eq "loaded") { return $true }
        }
    } catch {}
    return $false
}

function Test-ServerBusy {
    try {
        $slots = Invoke-RestMethod -Uri "$BaseUrl/slots" -Headers (Get-AuthHeaders) -TimeoutSec 2 -ErrorAction Stop
        foreach ($s in @($slots)) {
            if ($s.is_processing -eq $true) { return $true }
        }
    } catch {}
    return $false
}

function Reset-ServerReasoning {
    try {
        $body = '{"reset": true}'
        Invoke-RestMethod -Uri "$BaseUrl/v1/reasoning" -Method Post -Headers (Get-AuthHeaders) -ContentType "application/json" -Body $body -TimeoutSec 3 -ErrorAction Stop | Out-Null
    } catch {}
}

function Stop-ProcessTree($Proc) {
    if ($null -eq $Proc) { return }
    try {
        if (-not $Proc.HasExited) {
            & taskkill /T /F /PID $Proc.Id 2>$null | Out-Null
        }
    } catch {}
    try { $Proc.WaitForExit(5000) | Out-Null } catch {}
}

$script:NoCommitLogged = $false

function Invoke-GitCycleCommit([int]$CycleNum, [bool]$IsAllDone) {
    if (-not $AutoCommit) {
        if (-not $script:NoCommitLogged) {
            $script:NoCommitLogged = $true
            Write-CycleLog "--no-commit: автокоммит чекпоинтов пропущен — правки остаются для ручного ревью."
        }
        return
    }
    $gitCmd = Get-Command git -ErrorAction SilentlyContinue
    if (-not $gitCmd) { return }
    try {
        $inRepo = (& git -C $ProjectDir rev-parse --is-inside-work-tree 2>$null)
        if ($LASTEXITCODE -ne 0 -or ($inRepo + "").Trim() -ne "true") { return }
        $changes = & git -C $ProjectDir status --porcelain 2>$null
        if (-not $changes) { return }
        & git -C $ProjectDir add -A 2>$null | Out-Null
        $tag = if ($IsAllDone) { "all_done" } else { "checkpoint" }
        $msg = "lclaude cycle ${CycleNum}: $tag"
        & git -C $ProjectDir commit -m $msg 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) {
            Write-CycleLog "Git: создан автокоммит '$msg'."
        }
    } catch {}
}

$env:ANTHROPIC_BASE_URL = $BaseUrl
$env:ANTHROPIC_AUTH_TOKEN = $AuthToken
$env:CLAUDE_CODE_ATTRIBUTION_HEADER = "0"
$env:CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC = "1"
$env:DISABLE_AUTOUPDATER = "1"
$env:ENABLE_TOOL_SEARCH = "true"
$env:ANTHROPIC_MODEL = $ModelName
if ($Monochrome) { $env:NO_COLOR = "1" }
Remove-Item Env:ANTHROPIC_API_KEY -ErrorAction SilentlyContinue

$env:LCYCLE_BASE_URL = $BaseUrl
$env:LCYCLE_AUTH_TOKEN = $AuthToken
$env:LCYCLE_LIMIT_MIN = "$Minutes"
$env:LCYCLE_WARN_BEFORE_MIN = "$WarnBefore"
$env:LCYCLE_MIN_CTX_LEFT = "$CtxLeft"
$env:LCYCLE_WRAP_EFFORT = "low"
$env:LCYCLE_WRAP_BUDGET = "2000"
$env:LCYCLE_STATE_DIR = $StateDir
$env:LCYCLE_MEMORY_FILE = (Join-Path $ProjectDir "memory.md")

$HardTimeoutMin = $Minutes + 2
$WarnAtMin = [Math]::Max(1, $Minutes - $WarnBefore)
$LogFile = Join-Path $LogDir ("cycle_{0}.log" -f (Get-Date -Format "yyyy-MM-dd_HH-mm-ss"))

function Write-CycleLog([string]$msg) {
    $line = "[$(Get-Date -Format 'HH:mm:ss')] $msg"
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue
}

$activePresetName = if ($null -ne $EffSettings) { "$($EffSettings.preset)" } elseif (-not [string]::IsNullOrWhiteSpace($Preset)) { $Preset } else { "-" }
$autoCommitText = if ($AutoCommit) { "вкл" } else { "выкл (--no-commit)" }

Write-Host ""
Write-Host "Параметры цикла:" -ForegroundColor Green
Write-Info "  Сервер:         $BaseUrl | Модель: $ModelName | Профиль: $Mode | Пресет: $activePresetName"
Write-Info "  Таймер:         $Minutes мин (сворачивание на $WarnAtMin мин = за $WarnBefore мин до конца, жёсткий килл: $HardTimeoutMin мин)"
if ($null -ne $EffSettings) {
    Write-Info ("  Контекст:       {0} (kv={1}) | сворачивание при остатке <= {2} токенов (Basalt /slots)" -f $EffSettings.context, $EffSettings.kv_cache, $CtxLeft)
    Write-Info ("  Ризонинг:        {0} / {1} токенов" -f $(if ($EffSettings.reasoning_effort) { $EffSettings.reasoning_effort } else { "-" }), $(if ($EffSettings.reasoning_budget) { $EffSettings.reasoning_budget } else { "-" }))
} else {
    Write-Info "  Контекст:       сворачивание при остатке <= $CtxLeft токенов (Basalt /slots)"
}
Write-Info "  Антизависание:  перезапуск цикла при простое >= $IdleTimeoutMin мин"
Write-Info "  Сворачивание:   POST /v1/reasoning -> low / 2000 токенов -> memory.md -> новый цикл"
Write-Info "  Автокоммит:     $autoCommitText"
Write-Info "  Макс. циклов:   $(if ($MaxCycles -eq 0) { 'бесконечно' } else { $MaxCycles }) | Лог: $LogFile"
Write-Host "  Остановка:      Ctrl+C в этом окне" -ForegroundColor Yellow
Write-Host ""

$proc = $null
try {
    $cycle = 0
    while ($true) {
        while (-not (Test-ServerLoaded)) {
            Write-CycleLog "Ожидание готовности сервера на $BaseUrl..."
            Start-Sleep -Seconds 10
        }

        $cycle++
        Remove-Item -LiteralPath $CycleDoneFlag, $AllDoneFlag -Force -ErrorAction SilentlyContinue
        Reset-ServerReasoning

        $promptArg = ($Prompt -replace "`r`n|`r|`n", " ").Trim().Replace('"', "'")
        $sysPromptArg = if (Test-Path -LiteralPath $CycleSysPrompt) { " --append-system-prompt-file `"$CycleSysPrompt`"" } else { "" }
        $argLine = "--setting-sources project,local --settings `"$MergedSettingsPath`" --model $ModelName --tools `"Bash,Read,Edit,Write,Glob,Grep`" --allowedTools Bash Read Edit Write Glob Grep --permission-mode acceptEdits$sysPromptArg `"$promptArg`""

        Write-CycleLog "=== Цикл $cycle | старт живого окна Claude Code ==="
        $cycleStart = Get-Date
        $proc = Start-Process -FilePath $ClaudeExe -ArgumentList $argLine -WorkingDirectory $ProjectDir -PassThru

        $deadline = (Get-Date).AddMinutes($HardTimeoutMin)
        $timerStateFile = Join-Path $StateDir "timer.json"
        $lastActivity = Get-Date
        $lastTimerMtime = [DateTime]::MinValue
        $result = "timeout"
        while ($true) {
            Start-Sleep -Seconds $PollSeconds
            if (Test-Path -LiteralPath $CycleDoneFlag) {
                Start-Sleep -Seconds $FinishGraceSeconds
                $result = "done"
                break
            }
            if ((Get-Date) -ge $deadline) {
                $result = "timeout"
                break
            }
            if ($proc.HasExited) {
                $result = "exited"
                break
            }
            if ($IdleTimeoutMin -gt 0) {
                if (Test-Path -LiteralPath $timerStateFile) {
                    $curMtime = (Get-Item -LiteralPath $timerStateFile -ErrorAction SilentlyContinue).LastWriteTimeUtc
                    if ($null -ne $curMtime -and $curMtime -gt $lastTimerMtime) {
                        $lastTimerMtime = $curMtime
                        $lastActivity = Get-Date
                    }
                }
                if (Test-ServerBusy) {
                    $lastActivity = Get-Date
                } else {
                    $runMin = ((Get-Date) - $cycleStart).TotalMinutes
                    $idleMin = ((Get-Date) - $lastActivity).TotalMinutes
                    if ($runMin -ge 2.0 -and $idleMin -ge $IdleTimeoutMin) {
                        $result = "stalled"
                        break
                    }
                }
            }
        }

        if ($result -eq "exited" -and (Test-Path -LiteralPath $CycleDoneFlag)) {
            Start-Sleep -Seconds $FinishGraceSeconds
            $result = "done"
        }

        Stop-ProcessTree $proc
        $proc = $null
        Reset-ServerReasoning

        $mins = [Math]::Round(((Get-Date) - $cycleStart).TotalMinutes, 1)
        $allDone = Test-Path -LiteralPath $AllDoneFlag
        Remove-Item -LiteralPath $CycleDoneFlag, $AllDoneFlag -Force -ErrorAction SilentlyContinue

        if ($allDone) {
            Invoke-GitCycleCommit $cycle $true
            Write-CycleLog "Цикл ${cycle}: обнаружен STATUS: ALL_DONE за $mins мин. Все задачи выполнены!"
            break
        } elseif ($result -eq "done") {
            Invoke-GitCycleCommit $cycle $false
            Write-CycleLog "Цикл ${cycle}: завершён штатно за $mins мин (memory.md сохранён). Пауза $PauseSeconds с."
            Start-Sleep -Seconds $PauseSeconds
        } elseif ($result -eq "stalled") {
            Write-CycleLog "Цикл ${cycle}: простой >= $IdleTimeoutMin мин (сервер idle, нет вызовов инструментов) — окно закрыто, перезапуск. Пауза $PauseSeconds с."
            Start-Sleep -Seconds $PauseSeconds
        } elseif ($result -eq "timeout") {
            Write-CycleLog "Цикл ${cycle}: жёсткий таймаут $HardTimeoutMin мин — окно закрыто. Пауза $PauseSeconds с."
            Start-Sleep -Seconds $PauseSeconds
        } else {
            Write-CycleLog "Цикл ${cycle}: окно закрылось само через $mins мин без .cycle_done. Пауза 30 с."
            Start-Sleep -Seconds 30
        }

        if ($MaxCycles -gt 0 -and $cycle -ge $MaxCycles) {
            Write-CycleLog "Достигнут лимит циклов ($MaxCycles). Работа завершена."
            break
        }
    }
} finally {
    Stop-ProcessTree $proc
    Reset-ServerReasoning
    Remove-Item -LiteralPath $StateDir -Recurse -Force -ErrorAction SilentlyContinue
}
