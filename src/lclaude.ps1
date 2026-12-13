[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding  = [System.Text.Encoding]::UTF8

$ErrorActionPreference = "Continue"

# ---------------------------------------------------------------------------
# Helpers: config path (LCLAUDE_CONFIG override for isolated/testing setups),
# python lookup and model_presets.py bridge (single source of truth for
# presets/catalog/ctx-left logic — never duplicated here).
# ---------------------------------------------------------------------------

function Get-LclaudeConfigPath {
    if (-not [string]::IsNullOrWhiteSpace($env:LCLAUDE_CONFIG)) { return $env:LCLAUDE_CONFIG }
    return (Join-Path (Join-Path $env:USERPROFILE ".claude") "lclaude.json")
}

function Find-PythonExe {
    if (-not [string]::IsNullOrWhiteSpace($env:LCLAUDE_PYTHON)) {
        if (Test-Path -LiteralPath $env:LCLAUDE_PYTHON) { return $env:LCLAUDE_PYTHON }
    }
    $py = Get-Command python -ErrorAction SilentlyContinue
    if ($py) { return $py.Source }
    return $null
}

$ConfigPath = Get-LclaudeConfigPath
$PresetsScript = Join-Path $PSScriptRoot "model_presets.py"

function Invoke-ModelPresets {
    # Runs model_presets.py with the given arguments; returns captured output lines or $null.
    param([string[]]$ScriptArgs = @())
    if (-not (Test-Path -LiteralPath $PresetsScript)) { return $null }
    $py = Find-PythonExe
    if ([string]::IsNullOrWhiteSpace($py)) { return $null }
    try {
        $out = & $py @ScriptArgs 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        return @($out)
    } catch {
        return $null
    }
}

function Get-EffectiveSettings {
    # Effective settings (preset + config + CLI priority) as a PS object, or $null.
    param([string]$PresetOverride = "")
    $pyArgs = @($PresetsScript, "--resolve", "--json", "--config", $ConfigPath)
    if (-not [string]::IsNullOrWhiteSpace($PresetOverride)) { $pyArgs += @("--preset", $PresetOverride) }
    $out = Invoke-ModelPresets -ScriptArgs $pyArgs
    if ($null -eq $out) { return $null }
    $json = ($out -join "`n").Trim()
    if (-not $json) { return $null }
    try { return ($json | ConvertFrom-Json) } catch { return $null }
}

function Write-Info([string]$text) {
    if ($env:NO_COLOR -eq "1") { Write-Host $text } else { Write-Host $text -ForegroundColor Cyan }
}

function Write-ParamSummary {
    # Compact one-block summary of active parameters (NO_COLOR aware).
    param(
        [string]$Profile = "",
        [string]$Preset = "-",
        [string]$Model = "-",
        [string]$Url = "-",
        $Eff = $null,
        [string]$NoCommitState = "вкл"
    )
    Write-Info "[lclaude] профиль: $Profile | пресет: $Preset | модель: $Model | сервер: $Url"
    if ($null -ne $Eff) {
        try {
            Write-Info ("[lclaude] контекст: {0} (kv={1}) | ctx-left: {2} | таймер: {3} мин (сворачивание за {4}) | ризонинг: {5}/{6} | автокоммит: {7}" -f `
                $Eff.context, $Eff.kv_cache, $Eff.ctx_left, $Eff.minutes, $Eff.warn_before, `
                $Eff.reasoning_effort, $Eff.reasoning_budget, $NoCommitState)
        } catch {}
    }
}

# ---------------------------------------------------------------------------
# Argument parsing (single pass; informational commands are handled before
# the claude.exe check so they work on any machine).
# ---------------------------------------------------------------------------

$mode = $null
$cycleMode = $false
$showPresets = $false
$showModels = $false
$configCmd = $false
$configShow = $false
$presetName = $null
$noCommit = $false
$forwardArgs = @()

for ($i = 0; $i -lt $args.Count; $i++) {
    $a = $args[$i]
    switch ($a) {
        "--cycle"     { $cycleMode = $true }
        "-c"          { $cycleMode = $true }
        "--normal"    { if ($null -eq $mode) { $mode = "normal" } else { $forwardArgs += $a } }
        "-n"          { if ($null -eq $mode) { $mode = "normal" } else { $forwardArgs += $a } }
        "--local"     { if ($null -eq $mode) { $mode = "local" } else { $forwardArgs += $a } }
        "-l"          { if ($null -eq $mode) { $mode = "local" } else { $forwardArgs += $a } }
        "--local-mcp" { if ($null -eq $mode) { $mode = "local-mcp" } else { $forwardArgs += $a } }
        "-lm"         { if ($null -eq $mode) { $mode = "local-mcp" } else { $forwardArgs += $a } }
        "--presets"   { $showPresets = $true }
        "--models"    { $showModels = $true }
        "--config"    {
            $configCmd = $true
            if (($i + 1) -lt $args.Count -and $args[$i + 1] -eq "--show") { $configShow = $true; $i++ }
        }
        "--preset"    {
            if (($i + 1) -lt $args.Count -and $args[$i + 1] -notmatch "^-") { $presetName = $args[++$i] }
            else { Write-Host "Ошибка: флаг --preset требует имя пресета (см. --presets)." -ForegroundColor Red; exit 1 }
        }
        "--no-commit" { $noCommit = $true }
        default       { $forwardArgs += $a }
    }
}

# ---------------------------------------------------------------------------
# Informational commands: --presets / --models / --config [--show]
# ---------------------------------------------------------------------------

if ($showPresets) {
    $out = Invoke-ModelPresets -ScriptArgs @($PresetsScript, "--list")
    if ($null -eq $out) {
        Write-Host "Ошибка: не удалось запустить model_presets.py (нужен Python 3.10+ в PATH или LCLAUDE_PYTHON)." -ForegroundColor Red
        exit 1
    }
    $out | ForEach-Object { Write-Host $_ }
    exit 0
}

if ($showModels) {
    $out = Invoke-ModelPresets -ScriptArgs @($PresetsScript, "--list-models")
    if ($null -eq $out) {
        Write-Host "Ошибка: не удалось запустить model_presets.py (нужен Python 3.10+ в PATH или LCLAUDE_PYTHON)." -ForegroundColor Red
        exit 1
    }
    $out | ForEach-Object { Write-Host $_ }
    exit 0
}

if ($configCmd) {
    $eff = Get-EffectiveSettings -PresetOverride $presetName
    Write-Host "Конфигурация: $ConfigPath"
    if ($null -ne $eff) {
        Write-Host ("Пресет:    {0}" -f $eff.preset)
        Write-Host ("Модель:    {0} (catalog: {1}, path: {2})" -f $eff.model, $(if ($eff.model_id) { $eff.model_id } else { "-" }), $(if ($eff.model_path) { $eff.model_path } else { "-" }))
        Write-Host ("Движок:    {0}" -f $eff.engine)
        Write-Host ("Сервер:    {0}" -f $eff.base_url)
        Write-Host ("Контекст:  {0} (kv={1}, ctx_left={2})" -f $eff.context, $eff.kv_cache, $eff.ctx_left)
        Write-Host ("Ризонинг:  {0} / {1} токенов" -f $eff.reasoning_effort, $eff.reasoning_budget)
        Write-Host ("Таймер:    {0} мин (сворачивание за {1} мин)" -f $eff.minutes, $eff.warn_before)
        Write-Host ("Автокоммит (--cycle): {0}" -f $(if ($eff.no_commit) { "выкл" } else { "вкл" }))
    } else {
        Write-Host "(эффективные настройки недоступны: нет Python или model_presets.py — показываю сырой конфиг)"
        if (Test-Path -LiteralPath $ConfigPath) {
            Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | Write-Host
        } else {
            Write-Host "(файл конфига отсутствует — будут использованы безопасные дефолты)"
        }
    }
    if ($configShow) { exit 0 }

    # Interactive quick-change: preset / model / context (Enter = keep current).
    if ([Console]::IsInputRedirected) { exit 0 }
    $curPreset = if ($null -ne $eff) { [string]$eff.preset } else { "" }
    $curModel = if ($null -ne $eff) { [string]$eff.model } else { "" }
    $curCtx = if ($null -ne $eff) { [string]$eff.context } else { "" }
    $newPreset = (Read-Host "Пресет (Enter = оставить '$curPreset'; варианты: --presets, custom)").Trim()
    $newModel = (Read-Host "Модель (Enter = оставить '$curModel')").Trim()
    $newCtx = (Read-Host "Контекст, токенов (Enter = оставить '$curCtx')").Trim()
    if (-not $newPreset -and -not $newModel -and -not $newCtx) {
        Write-Host "Изменений нет."
        exit 0
    }
    $cfgObj = $null
    if (Test-Path -LiteralPath $ConfigPath) {
        try { $cfgObj = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json } catch { $cfgObj = $null }
    }
    if ($null -eq $cfgObj) { $cfgObj = [PSCustomObject]@{ version = 2 } }
    if ($newPreset) { $cfgObj | Add-Member -NotePropertyName "preset" -NotePropertyValue $newPreset -Force }
    if ($newModel) { $cfgObj | Add-Member -NotePropertyName "model" -NotePropertyValue $newModel -Force }
    if ($newCtx -match '^\d+$') { $cfgObj | Add-Member -NotePropertyName "context" -NotePropertyValue ([int]$newCtx) -Force }

    # [6] custom preset: configure context / KV / reasoning / timer / ctx-left by hand
    if ($newPreset -and ($newPreset -eq "custom")) {
        $defCtx = if ($newCtx -match '^\d+$') { $newCtx } elseif ($null -ne $eff -and $eff.context) { "$($eff.context)" } else { "65536" }
        $defKv = if ($null -ne $eff -and $eff.kv_cache) { "$($eff.kv_cache)" } else { "k8v4" }
        $defEffort = if ($null -ne $eff -and $eff.reasoning_effort) { "$($eff.reasoning_effort)" } else { "low" }
        $defBudget = if ($null -ne $eff -and $eff.reasoning_budget) { "$($eff.reasoning_budget)" } else { "2500" }
        $defMin = if ($null -ne $eff -and $eff.minutes) { "$($eff.minutes)" } else { "30" }
        $defLeft = if ($null -ne $eff -and $eff.ctx_left) { "$($eff.ctx_left)" } else { "0" }
        $inKv = (Read-Host "KV-кэш (Enter = $defKv)").Trim()
        $inEffort = (Read-Host "Ризонинг low/medium/high (Enter = $defEffort)").Trim()
        $inBudget = (Read-Host "Бюджет ризонинга, токенов (Enter = $defBudget)").Trim()
        $inMin = (Read-Host "Минут на цикл (Enter = $defMin)").Trim()
        $inLeft = (Read-Host "ctx-left, токенов (0 = авто; Enter = $defLeft)").Trim()
        $cpCtx = if ($defCtx -match '^\d+$') { [int]$defCtx } else { 65536 }
        $cpBudget = if ($inBudget -match '^\d+$') { [int]$inBudget } elseif ($defBudget -match '^\d+$') { [int]$defBudget } else { 2500 }
        $cpMin = if ($inMin -match '^\d+$' -and [int]$inMin -ge 1) { [int]$inMin } elseif ($defMin -match '^\d+$') { [int]$defMin } else { 30 }
        $cpLeft = if ($inLeft -match '^\d+$') { [int]$inLeft } elseif ($defLeft -match '^\d+$') { [int]$defLeft } else { 0 }
        $cpWarn = if ($null -ne $eff -and $eff.warn_before) { [int]$eff.warn_before } else { 8 }
        $cpKv = if ($inKv) { $inKv } else { $defKv }
        $cpEffort = if ($inEffort) { $inEffort } else { $defEffort }
        $customObj = [PSCustomObject]@{
            context          = $cpCtx
            kv_cache         = $cpKv
            reasoning_effort = $cpEffort
            reasoning_budget = $cpBudget
            minutes          = $cpMin
            warn_before      = $cpWarn
            ctx_left         = $cpLeft
        }
        $cfgObj | Add-Member -NotePropertyName "custom_preset" -NotePropertyValue $customObj -Force
        Write-Host "Пресет 'custom' сохранён в конфиг (значения возьмут lclaude и lclaude --cycle)." -ForegroundColor Green
    }
    $cfgDir = Split-Path -Parent $ConfigPath
    if ($cfgDir -and -not (Test-Path -LiteralPath $cfgDir)) { New-Item -ItemType Directory -Force -Path $cfgDir | Out-Null }
    [System.IO.File]::WriteAllText($ConfigPath, ($cfgObj | ConvertTo-Json -Depth 10), (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "Конфиг сохранён: $ConfigPath" -ForegroundColor Green
    exit 0
}

# ---------------------------------------------------------------------------
# claude.exe check (only for actual runs)
# ---------------------------------------------------------------------------

$ClaudeCmd = Get-Command claude -ErrorAction SilentlyContinue
if ($ClaudeCmd) {
    $ClaudeExe = $ClaudeCmd.Source
} else {
    $ClaudeExe = Join-Path $env:USERPROFILE ".local\bin\claude.exe"
}

if (-not (Test-Path -LiteralPath $ClaudeExe)) {
    Write-Host "Ошибка: Claude Code CLI (claude) не найден. Установите Claude Code перед использованием lclaude." -ForegroundColor Red
    exit 1
}

$ClaudeDir = Join-Path $env:USERPROFILE ".claude"
$LocalSettings = Join-Path $ClaudeDir "lclaude-local.settings.json"
$LocalMcpSettings = Join-Path $ClaudeDir "lclaude-local-mcp.settings.json"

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

if ($cycleMode) {
    $cycleScript = Join-Path $PSScriptRoot "lclaude_cycle.ps1"
    $cycleParams = @{}
    if ($mode -in @("local", "local-mcp")) { $cycleParams["Mode"] = $mode }
    if (-not [string]::IsNullOrWhiteSpace($presetName)) { $cycleParams["Preset"] = $presetName }
    if ($noCommit) { $cycleParams["NoCommit"] = $true }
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
    }
    & $cycleScript @cycleParams
    exit $LASTEXITCODE
}

if ($null -eq $mode) {
    Write-Host "=================================================" -ForegroundColor Cyan
    Write-Host " lclaude — выбор профиля запуска Claude Code     " -ForegroundColor Cyan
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

# Effective settings (preset > config > defaults) for env + startup summary.
$effSettings = Get-EffectiveSettings -PresetOverride $presetName
if ($null -ne $effSettings) {
    if ($effSettings.base_url) { $BaseUrl = "$($effSettings.base_url)".TrimEnd("/") }
    if ($effSettings.model) { $ModelName = "$($effSettings.model)" }
}
$activePreset = if ($null -ne $effSettings) { [string]$effSettings.preset } elseif ($presetName) { $presetName } else { "-" }
$noCommitState = if ($noCommit) { "выкл (--no-commit)" } else { "вкл" }
Write-ParamSummary -Profile $mode -Preset $activePreset -Model $ModelName -Url $BaseUrl -Eff $effSettings -NoCommitState $noCommitState

$env:ANTHROPIC_BASE_URL = $BaseUrl
$env:ANTHROPIC_AUTH_TOKEN = $AuthToken
$env:CLAUDE_CODE_ATTRIBUTION_HEADER = "0"
$env:CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC = "1"
$env:DISABLE_AUTOUPDATER = "1"
$env:ENABLE_TOOL_SEARCH = "true"
$env:ANTHROPIC_MODEL = $ModelName
if ($Monochrome) { $env:NO_COLOR = "1" }
Remove-Item Env:ANTHROPIC_API_KEY -ErrorAction SilentlyContinue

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
        Write-Host "Сначала запустите сервер модели (например Basalt-Ada) и повторите запуск lclaude." -ForegroundColor Yellow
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

$settingsFile = if ($useMcp) { $LocalMcpSettings } else { $LocalSettings }
$toolsList = @("Bash", "Read", "Edit", "Write", "Glob", "Grep") + $extraTools
$toolsCsv = $toolsList -join ","

$cliArgs = @(
    "--setting-sources", "project,local",
    "--settings", $settingsFile,
    "--model", $ModelName,
    "--tools", $toolsCsv,
    "--allowedTools", "Bash", "Read", "Edit", "Write", "Glob", "Grep"
)
if ($forwardArgs -notcontains "--permission-mode") {
    $cliArgs += @("--permission-mode", "acceptEdits")
}

$cliArgs += $forwardArgs
& $ClaudeExe @cliArgs
exit $LASTEXITCODE