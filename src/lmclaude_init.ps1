# Shared workspace & local git initialization helpers for `lmclaude` (v1.3)
# Sourced by both `lmclaude.ps1` and `lmclaude_cycle.ps1`.
# Single source of truth for starter templates & safe-dir rules lives in `context_builder.py`.

$script:LmClaudeInitDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$script:ContextBuilderPy = Join-Path $script:LmClaudeInitDir "context_builder.py"

# PowerShell can resolve lmclaude to the .ps1 in the caller's process.
# Limit all profile changes to the launch, including failures and Ctrl+C.
function Invoke-LmClaudeProcess {
    param([hashtable]$Variables, [scriptblock]$Launch)
    $savedEnv = @{}
    try {
        foreach ($name in $Variables.Keys) {
            $savedEnv[$name] = [Environment]::GetEnvironmentVariable($name)
            [Environment]::SetEnvironmentVariable($name, $Variables[$name])
        }
        & $Launch
    } finally {
        foreach ($name in $savedEnv.Keys) {
            [Environment]::SetEnvironmentVariable($name, $savedEnv[$name])
        }
    }
}

function Find-LmClaudePython {
    param(
        [string]$ConfigPath = "",
        [string]$RepoMapPy = ""
    )
    if (-not [string]::IsNullOrWhiteSpace($ConfigPath) -and (Test-Path -LiteralPath $ConfigPath)) {
        try {
            $cfg = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($cfg.python_exe -and (Test-Path -LiteralPath "$($cfg.python_exe)")) {
                return "$($cfg.python_exe)"
            }
        } catch {}
    }
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pyCmd) { return $pyCmd.Source }
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $resolved = (& $pyLauncher.Source -3 -c "import sys; print(sys.executable)" 2>$null)
            if ($LASTEXITCODE -eq 0 -and $resolved -and (Test-Path -LiteralPath ("$resolved").Trim())) {
                return ("$resolved").Trim()
            }
        } catch {}
    }
    if (-not [string]::IsNullOrWhiteSpace($RepoMapPy) -and (Test-Path -LiteralPath $RepoMapPy)) {
        return $RepoMapPy
    }
    $rmVenv = Join-Path $script:LmClaudeInitDir "lmclaude_repomap\.venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $rmVenv) { return $rmVenv }
    foreach ($rc in @(
        (Join-Path $env:APPDATA "uv\tools\aider-chat\Scripts\python.exe"),
        (Join-Path $env:LOCALAPPDATA "uv\tools\aider-chat\Scripts\python.exe")
    )) {
        if ($rc -and (Test-Path -LiteralPath $rc)) { return $rc }
    }
    return ""
}

function Find-LmClaudeRepoMapPython {
    param(
        [string]$ConfigPath = "",
        [string]$FallbackPy = ""
    )
    if (-not [string]::IsNullOrWhiteSpace($ConfigPath) -and (Test-Path -LiteralPath $ConfigPath)) {
        try {
            $cfg = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($cfg.repomap_python -and (Test-Path -LiteralPath "$($cfg.repomap_python)")) {
                return "$($cfg.repomap_python)"
            }
        } catch {}
    }
    foreach ($rc in @(
        (Join-Path $script:LmClaudeInitDir "lmclaude_repomap\.venv\Scripts\python.exe"),
        (Join-Path $env:APPDATA "uv\tools\aider-chat\Scripts\python.exe"),
        (Join-Path $env:LOCALAPPDATA "uv\tools\aider-chat\Scripts\python.exe"),
        $FallbackPy
    )) {
        if ($rc -and (Test-Path -LiteralPath $rc)) { return $rc }
    }
    return ""
}

function Test-LmClaudeSafeProjectDir {
    param(
        [string]$ProjectDir,
        [string]$PyExe = ""
    )
    if ([string]::IsNullOrWhiteSpace($ProjectDir)) { return $false }
    if ([string]::IsNullOrWhiteSpace($PyExe)) { $PyExe = Find-LmClaudePython }

    if ($PyExe -and (Test-Path -LiteralPath $script:ContextBuilderPy)) {
        try {
            $raw = & $PyExe $script:ContextBuilderPy --is-safe $ProjectDir 2>$null
            if ($LASTEXITCODE -eq 0 -and $raw) {
                $obj = ($raw -join "`n") | ConvertFrom-Json
                return [bool]$obj.safe
            }
        } catch {}
    }

    try {
        $resolved = (Resolve-Path -LiteralPath $ProjectDir -ErrorAction Stop).Path.TrimEnd("\", "/")
        if ($resolved -match '^[A-Za-z]:$') { return $false }
        return $true
    } catch {
        return $false
    }
}

function Initialize-LmClaudeWorkspace {
    param(
        [string]$ProjectDir,
        [string]$PyExe = "",
        [switch]$Quiet
    )

    if ([string]::IsNullOrWhiteSpace($PyExe)) { $PyExe = Find-LmClaudePython }
    $wsDir = Join-Path $ProjectDir ".lmclaude"

    if ($PyExe -and (Test-Path -LiteralPath $script:ContextBuilderPy)) {
        try {
            $raw = & $PyExe $script:ContextBuilderPy --init $ProjectDir 2>$null
            if ($LASTEXITCODE -eq 0 -and $raw) {
                $res = ($raw -join "`n") | ConvertFrom-Json
                $created = @($res.created)
                if (-not $Quiet -and $created.Count -gt 0) {
                    Write-Host ("Авто-инициализация lmclaude: созданы " + ($created -join ", ")) -ForegroundColor Green
                }
                return [PSCustomObject]@{
                    Safe       = [bool]$res.safe
                    WsDir      = "$($res.ws_dir)"
                    ClaudeFile = "$($res.claude_file)"
                    TodoFile   = "$($res.todo_file)"
                    MemoryFile = "$($res.memory_file)"
                    ErrorsFile = "$($res.errors_file)"
                    Created    = $created
                }
            }
        } catch {}
    }

    $memPath = if (Test-Path -LiteralPath (Join-Path $wsDir "memory.md")) {
        Join-Path $wsDir "memory.md"
    } elseif (Test-Path -LiteralPath (Join-Path $ProjectDir "memory.md")) {
        Join-Path $ProjectDir "memory.md"
    } else {
        Join-Path $wsDir "memory.md"
    }

    return [PSCustomObject]@{
        Safe       = $false
        WsDir      = $wsDir
        ClaudeFile = Join-Path $wsDir "CLAUDE.md"
        TodoFile   = Join-Path $wsDir "TODO.md"
        MemoryFile = $memPath
        ErrorsFile = Join-Path $wsDir "errors.md"
        Created    = @()
    }
}

function Invoke-LmClaudeGitCommit {
    param(
        [string]$ProjectDir,
        [string]$Message
    )

    $gitCmd = Get-Command git -ErrorAction SilentlyContinue
    if (-not $gitCmd) { return [PSCustomObject]@{ Ok = $false; Reason = "git not found" } }

    $userName = (& git -C $ProjectDir config user.name 2>$null)
    $userEmail = (& git -C $ProjectDir config user.email 2>$null)

    $commitArgs = @("-C", $ProjectDir)
    $fallbackUser = if ($env:USERNAME) { $env:USERNAME } else { "localuser" }
    if ([string]::IsNullOrWhiteSpace(("$userName").Trim())) {
        $commitArgs += @("-c", "user.name=$fallbackUser")
    }
    if ([string]::IsNullOrWhiteSpace(("$userEmail").Trim())) {
        $commitArgs += @("-c", "user.email=$fallbackUser@local")
    }
    $commitArgs += @("commit", "-m", $Message)

    $out = (& git @commitArgs 2>&1)
    if ($LASTEXITCODE -eq 0) {
        return [PSCustomObject]@{ Ok = $true; Reason = "" }
    }
    $errText = (($out | Out-String).Trim() -replace "\r?\n", " ")
    return [PSCustomObject]@{ Ok = $false; Reason = $errText }
}

function Invoke-LmClaudeGitPrompt {
    param(
        [string]$ProjectDir,
        [bool]$IsNonInteractive = $false,
        [string]$PyExe = ""
    )

    if ($IsNonInteractive) { return }
    if (-not (Test-LmClaudeSafeProjectDir -ProjectDir $ProjectDir -PyExe $PyExe)) { return }

    $optOutFile = Join-Path $ProjectDir ".lmclaude\.no_git_prompt"
    if (Test-Path -LiteralPath $optOutFile) { return }

    $gitCmd = Get-Command git -ErrorAction SilentlyContinue
    if (-not $gitCmd) { return }

    $inRepo = (& git -C $ProjectDir rev-parse --is-inside-work-tree 2>$null)
    if ($LASTEXITCODE -eq 0 -and ("$inRepo").Trim().ToLowerInvariant() -eq "true") {
        return
    }

    Write-Host ""
    Write-Host "В папке '$ProjectDir' нет git-репозитория." -ForegroundColor Yellow
    Write-Host "С локальным git точнее работает индексация Aider RepoMap (через .gitignore), git log и откат правок." -ForegroundColor Gray
    $ans = (Read-Host "Инициализировать локальный git-репозиторий и сделать стартовый коммит? [Y/n]").Trim().ToLowerInvariant()
    if ($ans -in @("n", "no", "н", "нет")) {
        $wsDir = Join-Path $ProjectDir ".lmclaude"
        if (Test-Path -LiteralPath $wsDir) {
            try {
                [System.IO.File]::WriteAllText($optOutFile, "skip git init prompt`n", (New-Object System.Text.UTF8Encoding($false)))
                Write-Host "Запомнил отказ в .lmclaude/.no_git_prompt (больше не буду спрашивать в этой папке; удали файл, чтобы вернуть запрос)." -ForegroundColor Gray
            } catch {}
        }
        return
    }

    $defaultIgnores = @(
        ".env",
        ".env.*",
        ".venv/",
        "venv/",
        "__pycache__/",
        "*.pyc",
        ".pytest_cache/",
        "node_modules/",
        "dist/",
        "build/",
        "*.log",
        "*.db",
        "*.sqlite*",
        ".claude/settings.local.json",
        ".lmclaude/.no_git_prompt"
    )

    Write-Host "Базовые исключения (.gitignore): $($defaultIgnores -join ', ')" -ForegroundColor Cyan
    Write-Host "Папка .lmclaude/ по умолчанию коммитится локально (удобно для отката памяти/TODO)." -ForegroundColor Gray
    $extraRaw = (Read-Host "Какие ещё файлы/папки исключить из индексации (.gitignore)? (через запятую, Enter = оставить базовый)").Trim()

    $extraItems = @()
    if (-not [string]::IsNullOrWhiteSpace($extraRaw)) {
        foreach ($piece in ($extraRaw -split ',')) {
            $trimmed = $piece.Trim()
            if (-not [string]::IsNullOrWhiteSpace($trimmed)) {
                $extraItems += $trimmed
            }
        }
    }

    & git -C $ProjectDir init 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Не удалось выполнить git init." -ForegroundColor Red
        return
    }

    $gitignorePath = Join-Path $ProjectDir ".gitignore"
    $existingLines = @()
    if (Test-Path -LiteralPath $gitignorePath) {
        $existingLines = @(Get-Content -LiteralPath $gitignorePath -Encoding UTF8 -ErrorAction SilentlyContinue)
    }
    $existingSet = New-Object System.Collections.Generic.HashSet[string]
    foreach ($l in $existingLines) {
        [void]$existingSet.Add($l.Trim())
    }

    $toAdd = @()
    foreach ($entry in ($defaultIgnores + $extraItems)) {
        if (-not $existingSet.Contains($entry)) {
            $toAdd += $entry
            [void]$existingSet.Add($entry)
        }
    }

    if ($toAdd.Count -gt 0) {
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        $prefix = if ($existingLines.Count -gt 0) { ($existingLines -join "`n").TrimEnd("`r", "`n") + "`n`n" } else { "" }
        $block = "# Added by lmclaude`n" + ($toAdd -join "`n") + "`n"
        [System.IO.File]::WriteAllText($gitignorePath, $prefix + $block, $utf8NoBom)
    }

    & git -C $ProjectDir add -A 2>$null | Out-Null
    $commitRes = Invoke-LmClaudeGitCommit -ProjectDir $ProjectDir -Message "Initial commit"
    if ($commitRes.Ok) {
        Write-Host "Локальный git инициализирован, .gitignore обновлён, создан стартовый коммит (remote не добавляется)." -ForegroundColor Green
    } else {
        Write-Host "Локальный git инициализирован и .gitignore обновлён, но стартовый коммит не создался: $($commitRes.Reason)" -ForegroundColor Yellow
    }
}
