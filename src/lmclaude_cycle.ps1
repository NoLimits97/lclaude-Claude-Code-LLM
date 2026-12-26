param(
    [string]$Mode = "",
    [int]$Minutes = 0,
    [int]$WarnBefore = 8,
    [int]$CtxLeft = 24000,
    [int]$IdleTimeoutMin = 10,
    [int]$MaxCycles = -1,
    [int]$PauseSeconds = 8,
    [int]$PollSeconds = 4,
    [int]$FinishGraceSeconds = 5,
    [string]$Prompt = "",
    [string]$PromptFile = "",
    [int]$RepoMapTokens = 4000,
    [switch]$NoRepoMap
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding  = [System.Text.Encoding]::UTF8

$ErrorActionPreference = "Continue"

$ProjectDir = (Get-Location).Path
$ProfileDir = Join-Path $env:USERPROFILE ".claude-local"
$ClaudeDir = Join-Path $ProfileDir "lmclaude"
$ConfigPath = Join-Path $ClaudeDir "lmclaude.json"
$HookScript = Join-Path $ClaudeDir "cycle_hook.py"
$CycleSysPrompt = Join-Path $ClaudeDir "cycle_system_prompt.md"
$InitHelperScript = Join-Path $ClaudeDir "lmclaude_init.ps1"
$RepoMapDir = Join-Path $ClaudeDir "lmclaude_repomap"
$RepoMapScript = Join-Path $RepoMapDir "repomap_runner.py"

if (-not (Test-Path -LiteralPath $InitHelperScript)) { throw "Run install.bat to repair lmclaude." }
. $InitHelperScript

# Load universal config
$BaseUrl = "http://127.0.0.1:8080"
$AuthToken = "basalt"
$ModelName = "qwen4-35b-a3b"
$PyExe = ""
$RepoMapPy = ""
$Monochrome = $true

if (Test-Path -LiteralPath $ConfigPath) {
    try {
        $cfg = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($cfg.base_url)       { $BaseUrl = "$($cfg.base_url)".TrimEnd("/") }
        if ($cfg.auth_token)     { $AuthToken = "$($cfg.auth_token)" }
        if ($cfg.model)          { $ModelName = "$($cfg.model)" }
        if ($cfg.python_exe)     { $PyExe = "$($cfg.python_exe)" }
        if ($cfg.repomap_python) { $RepoMapPy = "$($cfg.repomap_python)" }
        if ($null -ne $cfg.monochrome) { $Monochrome = [bool]$cfg.monochrome }
    } catch {}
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
    if (Get-Command Find-LmClaudePython -ErrorAction SilentlyContinue) {
        $PyExe = Find-LmClaudePython -ConfigPath $ConfigPath -RepoMapPy $RepoMapPy
    } else {
        $pyCmd = Get-Command python -ErrorAction SilentlyContinue
        if ($pyCmd) { $PyExe = $pyCmd.Source }
    }
}
if ([string]::IsNullOrWhiteSpace($PyExe) -or -not (Test-Path -LiteralPath $PyExe)) {
    Write-Host "Ошибка: Python не найден (укажите python_exe в $ConfigPath или добавьте python в PATH)." -ForegroundColor Red
    exit 1
}

# Resolve Python for RepoMap (prefers dedicated venv or existing aider-chat venv for Tree-sitter + PageRank,
# otherwise falls back to $PyExe which runs the built-in stdlib signature mapper).
if ([string]::IsNullOrWhiteSpace($RepoMapPy) -or -not (Test-Path -LiteralPath $RepoMapPy)) {
    if (Get-Command Find-LmClaudeRepoMapPython -ErrorAction SilentlyContinue) {
        $RepoMapPy = Find-LmClaudeRepoMapPython -ConfigPath $ConfigPath -FallbackPy $PyExe
    } else {
        $rmCandidates = @(
            (Join-Path $RepoMapDir ".venv\Scripts\python.exe"),
            (Join-Path $env:APPDATA "uv\tools\aider-chat\Scripts\python.exe"),
            (Join-Path $env:LOCALAPPDATA "uv\tools\aider-chat\Scripts\python.exe"),
            $PyExe
        )
        foreach ($rc in $rmCandidates) {
            if ($rc -and (Test-Path -LiteralPath $rc)) { $RepoMapPy = $rc; break }
        }
    }
}
if ($NoRepoMap) { $RepoMapTokens = 0 }

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host " lmclaude --cycle | Автономный итерационный режим            " -ForegroundColor Cyan
Write-Host " Папка проекта: $ProjectDir" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

if ([string]::IsNullOrWhiteSpace($Mode)) {
    Write-Host "Профиль инструментов:"
    Write-Host " [1] Локальный ($ModelName, MCP выкл.) [Enter]" -ForegroundColor Green
    Write-Host " [2] Локальный ($ModelName + MCP)"
    $mPick = (Read-Host "Выберите профиль (1/2)").Trim()
    $Mode = if ($mPick -eq "2") { "local-mcp" } else { "local" }
}

if ($Minutes -le 0) {
    $ans = (Read-Host "Лимит времени на 1 цикл в минутах (сворачивание за $WarnBefore мин до конца) [60]").Trim()
    $Minutes = if ($ans -match '^\d+$' -and [int]$ans -ge 2) { [int]$ans } else { 60 }
}

if ($MaxCycles -lt 0) {
    $ans = (Read-Host "Максимум циклов (0 = бесконечно до STATUS: ALL_DONE) [10]").Trim()
    $MaxCycles = if ($ans -match '^\d+$') { [int]$ans } else { 10 }
}

if ([string]::IsNullOrWhiteSpace($Prompt) -and [string]::IsNullOrWhiteSpace($PromptFile)) {
    $autoPromptFiles = @(
        (Join-Path $ProjectDir ".lmclaude\cycle_prompt.txt"),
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
        $specPath = Join-Path $ProjectDir "SPEC.md"
        if (Test-Path -LiteralPath $specPath) {
            $Prompt = "Контекст памяти (.lmclaude/memory.md, errors.md, открытые задачи TODO.md), git log и карта репозитория уже переданы на старте сессии (не перечитывай их с нуля без нужды). Прочитай SPEC.md, определи следующий незавершённый этап из ТЗ. Выполни СТРОГО ЭТОТ ОДИН ЭТАП полностью, напиши и прогони все тесты (включая предыдущие этапы), добейся 100% pass. Затем сначала обнови TODO.md (и при наличии граблей добавь их в errors.md), а последним шагом компактно перезапиши передачу смены в memory.md, добавь отдельной строкой STATUS: STAGE_DONE (или STATUS: ALL_DONE после финального этапа) и сразу заверши ответ."
            Write-Host "Авто-инициализация: найден SPEC.md — выбран стандартный поэтапный промпт цикла." -ForegroundColor Green
        } else {
            $Prompt = (Read-Host "Задача для автономного цикла (Enter = продолжать по TODO.md / memory.md / CLAUDE.md)").Trim()
        }
    }
}

# Auto-initialize .lmclaude/ workspace (CLAUDE.md, TODO.md, memory.md, errors.md) + offer local git init
$MemoryFilePath = Join-Path $ProjectDir ".lmclaude\memory.md"
if (Get-Command Initialize-LmClaudeWorkspace -ErrorAction SilentlyContinue) {
    $wsInfo = Initialize-LmClaudeWorkspace -ProjectDir $ProjectDir -PyExe $PyExe
    $MemoryFilePath = $wsInfo.MemoryFile
    Invoke-LmClaudeGitPrompt -ProjectDir $ProjectDir -IsNonInteractive ([Console]::IsInputRedirected) -PyExe $PyExe
}

if (-not [string]::IsNullOrWhiteSpace($PromptFile)) {
    if (-not (Test-Path -LiteralPath $PromptFile)) {
        Write-Host "Ошибка: файл промпта не найден: $PromptFile" -ForegroundColor Red
        exit 1
    }
    $Prompt = Get-Content -LiteralPath $PromptFile -Raw -Encoding UTF8
}

if ([string]::IsNullOrWhiteSpace($Prompt)) {
    $Prompt = "Ты в автономном итерационном цикле lmclaude: пользователя рядом нет, не задавай вопросов. Открытые задачи TODO.md, передача смены memory.md, ошибки errors.md, git log и карта репозитория уже переданы на старте сессии — сразу продолжай работу. Когда хук сообщит о завершении цикла — сначала обнови TODO.md (и при необходимости errors.md), затем компактно ПЕРЕЗАПИШИ передачу смены в memory.md (<= 40-50 строк: что сделано, что недоделано, следующий шаг; если всё выполнено — добавь STATUS: ALL_DONE) и заверши ответ."
}

$BaseSettingsFile = if ($Mode -eq "local-mcp") {
    Join-Path $ClaudeDir "lmclaude-local-mcp.settings.json"
} else {
    Join-Path $ClaudeDir "lmclaude-local.settings.json"
}
if (-not (Test-Path -LiteralPath $BaseSettingsFile)) {
    Write-Host "Ошибка: файл настроек не найден: $BaseSettingsFile" -ForegroundColor Red
    exit 1
}

$RunId = [Guid]::NewGuid().ToString("N").Substring(0, 10)
$StateDir = Join-Path $env:TEMP "lmclaude_cycle\$RunId"
$LogDir = Join-Path $env:TEMP "lmclaude_cycle\logs"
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

function Invoke-GitCycleCommit([int]$CycleNum, [bool]$IsAllDone) {
    $gitCmd = Get-Command git -ErrorAction SilentlyContinue
    if (-not $gitCmd) { return }
    try {
        $inRepo = (& git -C $ProjectDir rev-parse --is-inside-work-tree 2>$null)
        if ($LASTEXITCODE -ne 0 -or ($inRepo + "").Trim() -ne "true") { return }
        $changes = & git -C $ProjectDir status --porcelain 2>$null
        if (-not $changes) { return }
        & git -C $ProjectDir add -A 2>$null | Out-Null
        $tag = if ($IsAllDone) { "all_done" } else { "checkpoint" }
        $msg = "lmclaude cycle ${CycleNum}: $tag"
        if (Get-Command Invoke-LmClaudeGitCommit -ErrorAction SilentlyContinue) {
            $res = Invoke-LmClaudeGitCommit -ProjectDir $ProjectDir -Message $msg
            if ($res.Ok) {
                Write-CycleLog "Git: создан автокоммит '$msg'."
            } else {
                Write-CycleLog "Git: предупреждение — автокоммит не создался ($($res.Reason))."
            }
        } else {
            & git -C $ProjectDir commit -m $msg 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) {
                Write-CycleLog "Git: создан автокоммит '$msg'."
            }
        }
    } catch {}
}

if (-not (Test-Path -LiteralPath $ClaudeDir -PathType Container)) {
    throw "Missing profile: $ClaudeDir. Run the installer first."
}
$localEnv = @{
    CLAUDE_CONFIG_DIR = $ProfileDir
    ANTHROPIC_BASE_URL = $BaseUrl
    ANTHROPIC_AUTH_TOKEN = $AuthToken
    CLAUDE_CODE_ATTRIBUTION_HEADER = "0"
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC = "1"
    DISABLE_AUTOUPDATER = "1"
    ENABLE_TOOL_SEARCH = "true"
    ANTHROPIC_MODEL = $ModelName
    ANTHROPIC_API_KEY = $null

    LCYCLE_BASE_URL = $BaseUrl
    LCYCLE_AUTH_TOKEN = $AuthToken
    LCYCLE_LIMIT_MIN = "$Minutes"
    LCYCLE_WARN_BEFORE_MIN = "$WarnBefore"
    LCYCLE_MIN_CTX_LEFT = "$CtxLeft"
    LCYCLE_WRAP_EFFORT = "low"
    LCYCLE_WRAP_BUDGET = "2000"
    LCYCLE_STATE_DIR = $StateDir
    LCYCLE_MEMORY_FILE = $MemoryFilePath
    LMCLAUDE_HOME = $ClaudeDir
    LMCLAUDE_PROJECT_DIR = $ProjectDir
    LMCLAUDE_REPOMAP_PY = $RepoMapPy
    LMCLAUDE_REPOMAP_SCRIPT = $RepoMapScript
    LMCLAUDE_REPOMAP_TOKENS = "$RepoMapTokens"
    LMCLAUDE_REPOMAP_CACHE = (Join-Path $env:TEMP "lmclaude_repomap_cache")
}
if ($Monochrome) { $localEnv.NO_COLOR = "1" }

$HardTimeoutMin = $Minutes + 2
$WarnAtMin = [Math]::Max(1, $Minutes - $WarnBefore)
$LogFile = Join-Path $LogDir ("cycle_{0}.log" -f (Get-Date -Format "yyyy-MM-dd_HH-mm-ss"))

function Write-CycleLog([string]$msg) {
    $line = "[$(Get-Date -Format 'HH:mm:ss')] $msg"
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue
}

Write-Host ""
Write-Host "Параметры цикла:" -ForegroundColor Green
Write-Host "  Сервер:         $BaseUrl | Модель: $ModelName | Профиль: $Mode"
Write-Host "  Память:         $MemoryFilePath (+ .lmclaude/TODO.md, errors.md, CLAUDE.md)"
Write-Host "  RepoMap:        $(if ($RepoMapTokens -gt 0 -and (Test-Path -LiteralPath $RepoMapScript)) { "ВКЛ (бюджет $RepoMapTokens tok, кэш в %TEMP%, Aider RepoMap)" } else { "ВЫКЛ" })"
Write-Host "  Таймер:         $Minutes мин (сворачивание на $WarnAtMin мин = за $WarnBefore мин до конца, жёсткий килл: $HardTimeoutMin мин)"
Write-Host "  Контекст:       сворачивание при остатке <= $CtxLeft токенов (Basalt-Ada /slots)"
Write-Host "  Антизависание:  перезапуск цикла при простое >= $IdleTimeoutMin мин"
Write-Host "  Сворачивание:   POST /v1/reasoning -> low / 2000 токенов -> память -> новый цикл"
Write-Host "  Макс. циклов:   $(if ($MaxCycles -eq 0) { 'бесконечно' } else { $MaxCycles }) | Лог: $LogFile"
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
        $argLine = "--setting-sources project,local --settings `"$MergedSettingsPath`" --model `"$ModelName`" --tools `"Bash,Read,Edit,Write,Glob,Grep`" --allowedTools Bash Read Edit Write Glob Grep --permission-mode acceptEdits$sysPromptArg `"$promptArg`""

        Write-CycleLog "=== Цикл $cycle | старт живого окна Claude Code ==="
        $cycleStart = Get-Date
        $proc = Invoke-LmClaudeProcess $localEnv {
            Start-Process -FilePath $ClaudeExe -ArgumentList $argLine -WorkingDirectory $ProjectDir -PassThru -ErrorAction Stop
        }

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

        $rmStatsFile = Join-Path $StateDir "repomap_stats.jsonl"
        if (Test-Path -LiteralPath $rmStatsFile) {
            try {
                $lastLine = (Get-Content -LiteralPath $rmStatsFile -Tail 1 -Encoding UTF8)
                if ($lastLine) {
                    $st = $lastLine | ConvertFrom-Json
                    Write-CycleLog "RepoMap (Цикл ${cycle}, $($st.engine)): files=$($st.files), ~$($st.est_tokens) tok ($($st.chars) chars), $($st.elapsed_ms) ms"
                }
            } catch {}
        }

        if ($allDone) {
            Invoke-GitCycleCommit $cycle $true
            Write-CycleLog "Цикл ${cycle}: обнаружен STATUS: ALL_DONE за $mins мин. Все задачи выполнены!"
            break
        } elseif ($result -eq "done") {
            Invoke-GitCycleCommit $cycle $false
            Write-CycleLog "Цикл ${cycle}: завершён штатно за $mins мин (память сохранена). Пауза $PauseSeconds с."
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
