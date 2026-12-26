[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding  = [System.Text.Encoding]::UTF8

$ClaudeCmd = Get-Command claude -ErrorAction SilentlyContinue
if ($ClaudeCmd) {
    $ClaudeExe = $ClaudeCmd.Source
} else {
    $ClaudeExe = Join-Path $env:USERPROFILE ".local\bin\claude.exe"
}

if (-not (Test-Path -LiteralPath $ClaudeExe)) {
    Write-Host "Ошибка: Claude Code CLI (claude) не найден. Установите Claude Code перед использованием lmclaude." -ForegroundColor Red
    exit 1
}

$ProfileDir = Join-Path $env:USERPROFILE ".claude-local"
$ClaudeDir = Join-Path $ProfileDir "lmclaude"
$ConfigPath = Join-Path $ClaudeDir "lmclaude.json"
$LocalSettings = Join-Path $ClaudeDir "lmclaude-local.settings.json"
$LocalMcpSettings = Join-Path $ClaudeDir "lmclaude-local-mcp.settings.json"

# Load universal user config (falls back to safe defaults if missing)
$BaseUrl = "http://127.0.0.1:8080"
$AuthToken = "basalt"
$ModelName = "qwen4-35b-a3b"
$ServerBat = ""
$Monochrome = $true

if (Test-Path -LiteralPath $ConfigPath) {
    try {
        $cfg = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($cfg.base_url)   { $BaseUrl = "$($cfg.base_url)".TrimEnd("/") }
        if ($cfg.auth_token) { $AuthToken = "$($cfg.auth_token)" }
        if ($cfg.model)      { $ModelName = "$($cfg.model)" }
        if ($cfg.server_bat) { $ServerBat = "$($cfg.server_bat)" }
        if ($null -ne $cfg.monochrome) { $Monochrome = [bool]$cfg.monochrome }
    } catch {}
}

$mode = $null
$cycleMode = $false
$repoMapTokens = 4000
$repoMapOverride = $false
$forwardArgs = @()

for ($i = 0; $i -lt $args.Count; $i++) {
    $a = $args[$i]
    switch ($a) {
        "--cycle"          { $cycleMode = $true }
        "-c"               { $cycleMode = $true }
        "--normal"         { if ($null -eq $mode) { $mode = "normal" } else { $forwardArgs += $a } }
        "-n"               { if ($null -eq $mode) { $mode = "normal" } else { $forwardArgs += $a } }
        "--local"          { if ($null -eq $mode) { $mode = "local" } else { $forwardArgs += $a } }
        "-l"               { if ($null -eq $mode) { $mode = "local" } else { $forwardArgs += $a } }
        "--local-mcp"      { if ($null -eq $mode) { $mode = "local-mcp" } else { $forwardArgs += $a } }
        "-lm"              { if ($null -eq $mode) { $mode = "local-mcp" } else { $forwardArgs += $a } }
        "--no-repomap"     { $repoMapTokens = 0; $repoMapOverride = $true }
        "--repomap-tokens" {
            if (($i + 1) -lt $args.Count -and $args[$i + 1] -match '^\d+$') {
                $repoMapTokens = [int]$args[++$i]
                $repoMapOverride = $true
            } else {
                $forwardArgs += $a
            }
        }
        default            { $forwardArgs += $a }
    }
}

if ($cycleMode -and $mode -eq "normal") {
    throw "--normal and --cycle cannot be combined."
}
if ($cycleMode) {
    $cycleScript = Join-Path $PSScriptRoot "lmclaude_cycle.ps1"
    $cycleParams = @{}
    if ($mode -in @("local", "local-mcp")) { $cycleParams["Mode"] = $mode }
    if ($repoMapOverride) {
        if ($repoMapTokens -le 0) { $cycleParams["NoRepoMap"] = $true }
        else { $cycleParams["RepoMapTokens"] = $repoMapTokens }
    }
    for ($j = 0; $j -lt $forwardArgs.Count; $j++) {
        $k = $forwardArgs[$j]
        if ($k -eq "--minutes" -and ($j + 1) -lt $forwardArgs.Count) { $cycleParams["Minutes"] = [int]$forwardArgs[++$j] }
        elseif ($k -eq "--warn-before" -and ($j + 1) -lt $forwardArgs.Count) { $cycleParams["WarnBefore"] = [int]$forwardArgs[++$j] }
        elseif ($k -eq "--ctx-left" -and ($j + 1) -lt $forwardArgs.Count) { $cycleParams["CtxLeft"] = [int]$forwardArgs[++$j] }
        elseif ($k -eq "--idle-timeout" -and ($j + 1) -lt $forwardArgs.Count) { $cycleParams["IdleTimeoutMin"] = [int]$forwardArgs[++$j] }
        elseif ($k -eq "--max-cycles" -and ($j + 1) -lt $forwardArgs.Count) { $cycleParams["MaxCycles"] = [int]$forwardArgs[++$j] }
        elseif ($k -eq "--pause" -and ($j + 1) -lt $forwardArgs.Count) { $cycleParams["PauseSeconds"] = [int]$forwardArgs[++$j] }
        elseif ($k -eq "--prompt" -and ($j + 1) -lt $forwardArgs.Count) { $cycleParams["Prompt"] = $forwardArgs[++$j] }
        elseif ($k -eq "--prompt-file" -and ($j + 1) -lt $forwardArgs.Count) { $cycleParams["PromptFile"] = $forwardArgs[++$j] }
        elseif ($k -eq "--repomap-tokens" -and ($j + 1) -lt $forwardArgs.Count) { $cycleParams["RepoMapTokens"] = [int]$forwardArgs[++$j] }
        elseif ($k -eq "--no-repomap") { $cycleParams["NoRepoMap"] = $true }
    }
    & $cycleScript @cycleParams
    exit $LASTEXITCODE
}

if ($null -eq $mode) {
    Write-Host "=================================================" -ForegroundColor Cyan
    Write-Host " lmclaude — выбор профиля запуска Claude Code     " -ForegroundColor Cyan
    Write-Host "=================================================" -ForegroundColor Cyan
    Write-Host " [1] Обычный Claude (глобальный конфиг, всё включено)"
    Write-Host " [2] Локальный (${ModelName}: 6 базовых инструментов, acceptEdits, MCP выкл.) [Enter]" -ForegroundColor Green
    Write-Host " [3] Локальный расширенный (выбор доп. опций: MCP, ScheduleWakeup, Skill, ToolSearch)"
    $pick = (Read-Host "Выберите профиль (1/2/3)").Trim()
    switch ($pick) {
        "1" { $mode = "normal" }
        "3" { $mode = "local-custom" }
        default { $mode = "local" }
    }
}

$useMcp = ($mode -eq "local-mcp")
$extraTools = @()

if ($mode -eq "local-custom") {
    Write-Host ""
    Write-Host "Дополнительные инструменты (базовые 6: Bash, Read, Edit, Write, Glob, Grep уже включены):" -ForegroundColor Cyan
    Write-Host " [1] MCP-серверы (проектные .mcp.json — по умолчанию отключены)"
    Write-Host " [2] ScheduleWakeup (планировщик пробуждений/таймеров)"
    Write-Host " [3] Skill (вызов скиллов/слэш-команд моделью)"
    Write-Host " [4] ToolSearch (отложенные: WebFetch, WebSearch, NotebookEdit, PlanMode, Todo/Task, Worktree, Cron)"
    Write-Host "     Можно выбрать несколько сразу (напр. 1 3, 24, a = всё, Enter = только базовые 6 без доп. опций):"
    $sel = (Read-Host "Что включить").Trim().ToLower()
    $wantAll = ($sel -eq "a" -or $sel -eq "all")
    if ($wantAll -or $sel.Contains("1")) { $useMcp = $true }
    if ($wantAll -or $sel.Contains("2")) { $extraTools += "ScheduleWakeup" }
    if ($wantAll -or $sel.Contains("3")) { $extraTools += "Skill" }
    if ($wantAll -or $sel.Contains("4")) { $extraTools += "ToolSearch" }
    $chosenSummary = @()
    if ($useMcp) { $chosenSummary += "MCP" }
    $chosenSummary += $extraTools
    $sumText = if ($chosenSummary.Count -gt 0) { $chosenSummary -join ", " } else { "только базовые 6 (MCP выкл.)" }
    Write-Host "Выбрано: $sumText" -ForegroundColor Green
}

if ($mode -eq "normal") {
    & $ClaudeExe @forwardArgs
    exit $LASTEXITCODE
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
    LMCLAUDE_HOME = $ClaudeDir
    ANTHROPIC_API_KEY = $null
}
if ($Monochrome) { $localEnv.NO_COLOR = "1" }

function Test-LocalServerReady {
    try {
        $headers = @{ "Authorization" = "Bearer $AuthToken" }
        $m = Invoke-RestMethod -Uri "$BaseUrl/v1/models" -Headers $headers -TimeoutSec 2 -ErrorAction Stop
        $items = @(if ($m.data) { $m.data } else { $m.models })
        if ($items.Count -gt 0) {
            if ($null -eq $items[0].status -or $items[0].status.value -eq "loaded") {
                return $true
            }
        }
    } catch {}
    return $false
}

if (-not (Test-LocalServerReady)) {
    $isPrint = ($forwardArgs -contains "-p") -or ($forwardArgs -contains "--print") -or ([Console]::IsInputRedirected)
    if ($isPrint -or [string]::IsNullOrWhiteSpace($ServerBat) -or -not (Test-Path -LiteralPath $ServerBat)) {
        Write-Host "Ошибка: локальный сервер модели не отвечает на $BaseUrl." -ForegroundColor Red
        Write-Host "Сначала запустите сервер модели (например Basalt-Ada) и повторите запуск lmclaude." -ForegroundColor Yellow
        exit 1
    }

    Write-Host "Сервер модели сейчас НЕ запущен на $BaseUrl." -ForegroundColor Yellow
    $ans = (Read-Host "Запустить '$ServerBat' в отдельном окне и дождаться загрузки модели? [Y/n]").Trim().ToLower()
    if ($ans -in @("n", "no", "н", "нет")) {
        Write-Host "Запуск отменён." -ForegroundColor Yellow
        exit 1
    }

    $serverDir = Split-Path -Parent $ServerBat
    Start-Process "cmd.exe" -ArgumentList "/c `"$ServerBat`"" -WorkingDirectory $serverDir
    Write-Host "Открыто окно запуска сервера. Подтвердите там параметры запуска." -ForegroundColor Cyan
    Write-Host "Ожидание готовности модели на $BaseUrl" -NoNewline

    $loaded = $false
    for ($i = 0; $i -lt 300; $i++) {
        if (Test-LocalServerReady) {
            $loaded = $true
            break
        }
        Write-Host "." -NoNewline
        Start-Sleep -Seconds 1
    }
    Write-Host ""

    if (-not $loaded) {
        Write-Host "Таймаут ожидания сервера (300 сек)." -ForegroundColor Red
        exit 1
    }
    Write-Host "Модель загружена! Запускаю Claude Code..." -ForegroundColor Green
}

$ProjectDir = (Get-Location).Path
$isNonInteractive = ($forwardArgs -contains "-p") -or ($forwardArgs -contains "--print") -or ([Console]::IsInputRedirected)

$InitHelperScript = Join-Path $ClaudeDir "lmclaude_init.ps1"
if (-not (Test-Path -LiteralPath $InitHelperScript)) { throw "Run install.bat to repair lmclaude." }
. $InitHelperScript
$HookPyExe = Find-LmClaudePython -ConfigPath $ConfigPath
$RepoMapPy = Find-LmClaudeRepoMapPython -ConfigPath $ConfigPath -FallbackPy $HookPyExe
if ([string]::IsNullOrWhiteSpace($HookPyExe) -and $RepoMapPy) { $HookPyExe = $RepoMapPy }
$null = Initialize-LmClaudeWorkspace -ProjectDir $ProjectDir -PyExe $HookPyExe -Quiet:$isNonInteractive
Invoke-LmClaudeGitPrompt -ProjectDir $ProjectDir -IsNonInteractive $isNonInteractive -PyExe $HookPyExe

$settingsFile = if ($useMcp) { $LocalMcpSettings } else { $LocalSettings }
$effectiveSettingsFile = $settingsFile
$tempSettingsFile = $null

# Inject SessionStart context (.lmclaude/ memory, TODO, errors, git log, Aider RepoMap) by default
$SessionHookScript = Join-Path $ClaudeDir "session_hook.py"
$RepoMapScript     = Join-Path $ClaudeDir "lmclaude_repomap\repomap_runner.py"

if ($HookPyExe -and (Test-Path -LiteralPath $SessionHookScript) -and (Test-Path -LiteralPath $settingsFile)) {
    try {
        $localEnv.LMCLAUDE_PROJECT_DIR    = $ProjectDir
        $localEnv.LMCLAUDE_REPOMAP_PY     = $RepoMapPy
        $localEnv.LMCLAUDE_REPOMAP_SCRIPT = $RepoMapScript
        $localEnv.LMCLAUDE_REPOMAP_TOKENS = "$repoMapTokens"
        $localEnv.LMCLAUDE_REPOMAP_CACHE  = (Join-Path $env:TEMP "lmclaude_repomap_cache")
        $localEnv.LMCLAUDE_REPOMAP_STATS  = (Join-Path $ClaudeDir "lmclaude_repomap\repomap_stats.jsonl")

        $mergedDir = Join-Path $env:TEMP "lmclaude_session"
        New-Item -ItemType Directory -Force -Path $mergedDir | Out-Null
        $tempSettingsFile = Join-Path $mergedDir ("session_{0}_{1}.settings.json" -f $PID, ([Guid]::NewGuid().ToString("N").Substring(0, 8)))

        $settingsObj = Get-Content -LiteralPath $settingsFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $hookCmd = "`"$($HookPyExe.Replace('\', '/'))`" `"$($SessionHookScript.Replace('\', '/'))`""
        $sessionStartEntry = @(@{ hooks = @(@{ type = "command"; command = $hookCmd }) })

        if ($null -eq $settingsObj.hooks) {
            $hooksObj = [PSCustomObject]@{ SessionStart = $sessionStartEntry }
            $settingsObj | Add-Member -NotePropertyName "hooks" -NotePropertyValue $hooksObj -Force
        } else {
            $existingStart = @()
            if ($null -ne $settingsObj.hooks.SessionStart) {
                $existingStart = @($settingsObj.hooks.SessionStart)
            }
            $settingsObj.hooks | Add-Member -NotePropertyName "SessionStart" -NotePropertyValue ($existingStart + $sessionStartEntry) -Force
        }

        $settingsJson = $settingsObj | ConvertTo-Json -Depth 10
        [System.IO.File]::WriteAllText($tempSettingsFile, $settingsJson, (New-Object System.Text.UTF8Encoding($false)))
        $effectiveSettingsFile = $tempSettingsFile
    } catch {
        $effectiveSettingsFile = $settingsFile
    }
}

$toolsList = @("Bash", "Read", "Edit", "Write", "Glob", "Grep") + $extraTools
$toolsCsv = $toolsList -join ","

$cliArgs = @(
    "--setting-sources", "project,local",
    "--settings", $effectiveSettingsFile,
    "--model", $ModelName,
    "--tools", $toolsCsv,
    "--allowedTools", "Bash", "Read", "Edit", "Write", "Glob", "Grep"
)
if ($forwardArgs -notcontains "--permission-mode") {
    $cliArgs += @("--permission-mode", "acceptEdits")
}

$cliArgs += $forwardArgs
try {
    Invoke-LmClaudeProcess $localEnv { & $ClaudeExe @cliArgs }
    $exitCode = $LASTEXITCODE
} finally {
    if ($tempSettingsFile -and (Test-Path -LiteralPath $tempSettingsFile)) {
        Remove-Item -LiteralPath $tempSettingsFile -Force -ErrorAction SilentlyContinue
    }
}
exit $exitCode
