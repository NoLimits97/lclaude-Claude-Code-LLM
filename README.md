🇬🇧 **English** | [🇷🇺 Русский](README.ru.md)

# `lclaude` — Lightweight Claude Code Wrapper for Local LLMs & Autonomous Cycles (`--cycle`)

![lclaude monochrome UI in --cycle mode](assets/lclaude-monochrome.png)

> [!IMPORTANT]
> **Tested Stack & Scope**
> This toolkit was built and tested **exclusively** on the following setup:
> - **Inference Engine:** `Basalt-Ada` (Ada `sm_89`, with the included local patch for `POST /v1/reasoning` and server-side `--reasoning-budget-tokens` priority).
> - **Model:** `Qwen4-35B-A3B` (`unsloth/Qwen4-35B-A3B-GGUF`, **`UD-IQ3_XXS`** repacked to `.basalt` + `DFlash2` speculative drafter, KV cache `k8v4`).
> - **Environment:** Windows 11, RTX 4070 Laptop 8 GB VRAM, 16 GB RAM, Claude Code CLI `v2.1.316–v2.1.341`.
>
> **Other models and inference servers (`llama.cpp`, `Strata`, `LM Studio`, `Ollama`, `vLLM`, etc.) have NOT been tested.** In theory, the base `lclaude` profile, RepoMap, and timer-based `--cycle` should work with any server exposing Anthropic `/v1/messages`, while live context checks (`GET /slots`) and live reasoning throttling (`POST /v1/reasoning`) require patched `Basalt-Ada`.

---

## What's New in `v1.1.0`

- **Automatic Aider RepoMap on `SessionStart`:** every autonomous cycle automatically builds a compact signature map (files, classes, methods ranked by Personalized PageRank, default `1 400` tokens) and injects it into `SessionStart` right below `memory.md`.
  - Adapted from **[Aider](https://github.com/Aider-AI/aider)** (`aider/repomap.py` + 31 Tree-sitter `.scm` tag queries, Apache-2.0 — see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
  - **Dual-mode engine:** uses full **Tree-sitter + Personalized PageRank** when optional dependencies (`src/repomap/requirements-repomap.txt`) or an existing `aider-chat` uv environment are present, and automatically falls back to a **zero-dependency Python stdlib** signature mapper otherwise.
  - SQLite tag caches are stored in `%TEMP%\lclaude_repomap_cache` — zero clutter inside target repositories.
  - Configurable via `--repomap-tokens N` (default `1400`) or disabled via `--no-repomap`.
- **Automatic Project Initialization:**
  - If `memory.md` is missing in the project folder, `lclaude --cycle` creates a clean compact starter `memory.md` automatically.
  - If `SPEC.md` exists and no `cycle_prompt.txt` / `--prompt` is given, `lclaude --cycle` automatically selects the staged cycle prompt (explicitly instructing the model not to re-read the already-injected `memory.md`).
- **Measured Impact on Real Codebases:** on a 60-file (~14k LOC) Python project (`TG_Dowloader_bot`, `/find` feature benchmark), Aider RepoMap generated the signature map in **`0.65 s`** and cut code exploration calls (`Read`/`Glob`/`Grep`) by **−52%** (`29 → 14`, `Grep: 7 → 0`), assistant turns by **−25%**, and `Edit` retries by **−34%**.

---

## Quick Install (Windows)

### Requirements
- Installed **Claude Code CLI** (`claude` in `PATH` or `%USERPROFILE%\.local\bin\claude.exe`)
- **Python 3.10+** (stdlib only for core install; optional packages below unlock full Tree-sitter + PageRank RepoMap)
- Local LLM server (verified with `Basalt-Ada` + `Qwen4-35B-A3B UD-IQ3_XXS`)

### Install from Release ZIP
1. Download `lclaude-cycle-v1.1.zip` from **[Releases](https://github.com/NoLimits97/lclaude-Claude-Code-LLM-/releases)** and extract it anywhere.
2. Run **`install.bat`** (double-click or from terminal).
3. Confirm your server URL (`http://127.0.0.1:8080`), model alias (`qwen4-35b-a3b`), monochrome theme (`NO_COLOR=1`), and optional server `.bat` path.
4. Open a new terminal window and run **`lclaude`** or **`lclaude --cycle`**.

> The installer **never modifies** your existing `%USERPROFILE%\.claude\settings.json`. To remove everything cleanly, run **`uninstall.bat`**.

### Optional: Enable Full Tree-sitter + PageRank RepoMap
Out of the box, `lclaude --cycle` uses the built-in zero-dependency stdlib RepoMap fallback (or automatically picks up `aider-chat` if installed via `uv tool`). To enable the full vendored Aider Tree-sitter + PageRank engine in an isolated venv:
```powershell
uv venv "%USERPROFILE%\.claude\lclaude_repomap\.venv"
uv pip install --python "%USERPROFILE%\.claude\lclaude_repomap\.venv\Scripts\python.exe" -r "%USERPROFILE%\.claude\lclaude_repomap\requirements-repomap.txt"
```
*(Or use plain `python -m venv` + `pip install -r` into the same `.venv` path — `lclaude_cycle.ps1` detects it automatically.)*

### Optional `Basalt-Ada` Patch (Live Reasoning Cap `POST /v1/reasoning`)
To let the `--cycle` hook dynamically cap reasoning to `low / 2000` tokens right before saving `memory.md` without restarting the server, apply the patch in your `Basalt-Ada` repo root:
```powershell
git apply patches\basalt-ada-reasoning.patch
```

### Package Layout
```text
lclaude-cycle/
├── install.bat / install.py          # Interactive Windows installer (adds ~/.local/bin to PATH)
├── uninstall.bat                     # Clean uninstall without touching ~/.claude/settings.json
├── src/
│   ├── lclaude.cmd / lclaude.ps1     # Profile launcher & CLI wrapper
│   ├── lclaude_cycle.ps1             # Autonomous multi-cycle orchestrator (auto-init + RepoMap)
│   ├── cycle_hook.py                 # SessionStart / PostToolUse / Stop hooks
│   ├── cycle_system_prompt.md        # System prompt appended in --cycle mode
│   └── repomap/                      # Vendored Aider RepoMap (Apache-2.0) + stdlib fallback
│       ├── aider_repomap.py          # Adapted from Aider (Tree-sitter + PageRank)
│       ├── repomap_runner.py         # Dual-mode CLI runner (external %TEMP% cache)
│       ├── requirements-repomap.txt  # Optional Tree-sitter/PageRank deps
│       └── queries/                  # 31 Tree-sitter .scm tag query files
├── examples/                         # SPEC.example.md and cycle_prompt.example.txt
├── patches/                          # basalt-ada-reasoning.patch
├── assets/                           # Screenshots
├── README.md                         # English documentation
├── README.ru.md                      # Russian documentation
├── THIRD_PARTY_NOTICES.md            # Apache-2.0 attribution for Aider RepoMap
└── LICENSE                           # MIT
```

---

## 1. Why `lclaude` Exists

Standard **Claude Code CLI** is engineered for cloud models with 200k–1M context windows and fast server-side safety classifiers. Connecting it directly to a local LLM hits four structural bottlenecks:

1. **Heavy startup (~13k tokens):** default `claude` ships 14+ built-in tool schemas (`Agent`, `Workflow`, `ToolSearch`, `Skill`, etc., `~36.7 KB`), burning a huge chunk of local context before turn 1.
2. **Broken `auto mode`:** the background safety classifier sends hidden requests to the same local server, evicting the KV cache (`slots=1`) and blocking tool calls on minor format deviations.
3. **Broken auto-compact on local windows:** for unknown models, Claude Code assumes 200k–1M context and `--autocompact` won't trigger below 100k, overflowing 45k–64k local windows.
4. **Long-session drift:** after 40–60 minutes in one session, a local 35B model loses focus and repeats mistakes — restarting with a clean context + concise `memory.md` + fresh RepoMap works far better.

**`lclaude`** fixes all four **without patching `claude.exe`** — purely via documented CLI flags, isolated profile settings, and hooks.

---

## 2. `lclaude` vs Standard `claude`

| Parameter | Standard `claude` | `lclaude` (`[2] -l`) | `lclaude` (`[3]` customizer) |
|---|---|---|---|
| **Base system prompt** | Default (~6.9 KB) | Untouched (~6.8 KB) | Untouched |
| **Built-in tools** | 14+ (`Agent`, `Workflow`, `ToolSearch`, `Skill`, ...) | **6 core tools:** `Bash, Read, Edit, Write, Glob, Grep` | Core 6 + optional (`MCP`, `ScheduleWakeup`, `Skill`, `ToolSearch`) |
| **Tool schema overhead** | ~36.7 KB (~12.9k startup tokens) | ~12 KB (~5.5k startup tokens, **−57%**) | Depends on selection |
| **Permissions** | `auto mode` (background classifier) | **`acceptEdits`** + `Bash(*)` allow-list (no classifier) | `acceptEdits` + `Bash(*)` |
| **MCP servers** | All enabled | Disabled (`enableAllProjectMcpServers: false`) | Optional `[1]` |
| **Global `~/.claude/settings.json`** | Used | Isolated (`--setting-sources project,local`) | Isolated |
| **Theme** | Colored | Monochrome (`NO_COLOR=1`) | Monochrome (`NO_COLOR=1`) |

---

## 3. How Autonomous `lclaude --cycle` Works

`--cycle` runs a chain of **live visible Claude Code windows**, each starting with a fresh context. State flows between cycles via **`memory.md`** (auto-created if absent) plus a freshly generated **Aider RepoMap** on every `SessionStart`.

```mermaid
flowchart TD
    A["Cycle N Start (lclaude --cycle)"] --> B["SessionStart hook:<br/>reset /v1/reasoning,<br/>auto-init memory.md,<br/>build Aider RepoMap (~1s),<br/>inject memory.md + RepoMap"]
    B --> C["Agent works<br/>(live Claude Code window)"]
    C --> D{"PostToolUse hook<br/>checks triggers"}
    D -->|"Normal step"| C
    D -->|"memory.md contains<br/>STATUS: STAGE_DONE"| G["Create .cycle_done<br/>+ block further tools"]
    D -->|"memory.md contains<br/>STATUS: ALL_DONE"| H["Create .all_done + .cycle_done"]
    D -->|"Context left <= 24k (GET /slots)<br/>OR timer left <= 8 min"| E["POST /v1/reasoning<br/>effort=low, budget=2000"]
    E --> F["Instruct model:<br/>save concise summary to memory.md<br/>and finish immediately"]
    F --> G
    G --> I["Close window -> git commit checkpoint<br/>-> pause 8s -> Cycle N+1"]
    H --> J["Close window -> git commit all_done<br/>-> stop autonomous loop"]
    I --> A
```

### Key Mechanics
- **Zero repo pollution:** hooks (`SessionStart`, `PostToolUse`, `Stop`) are wired via a temporary `cycle.settings.json` in `%TEMP%`, and RepoMap SQLite caches live in `%TEMP%\lclaude_repomap_cache`.
- **Auto-initialization:** if `memory.md` does not exist, a compact starter template is created automatically; if `SPEC.md` exists without `cycle_prompt.txt`, a staged execution prompt is auto-selected.
- **Live reasoning throttle:** when `<= 8 min` or `<= 24k` context tokens remain, the hook calls `POST /v1/reasoning {"effort": "low", "budget": 2000}` — keeping the KV cache hot while wrapping up `memory.md` in seconds.
- **Stall protection & Git checkpoints:** restarts stalled windows after `IdleTimeoutMin` (default 10 min) and creates clean `lclaude cycle N: checkpoint` / `all_done` git commits if inside a git repo.

---

## 4. Command Reference

### Interactive Launch
```powershell
lclaude            # Profile menu: [1] normal, [2] local, [3] customizer
lclaude -n         # Standard Claude Code (colored, global config)
lclaude -l         # Local profile (6 core tools, acceptEdits, MCP off)
lclaude -lm        # Local profile + project MCP servers
```

### Autonomous Cycle (`--cycle`)
```powershell
# Interactive start in current directory (auto-detects cycle_prompt.txt or SPEC.md)
lclaude --cycle

# Non-interactive staged build with RepoMap (default 1400 tokens)
lclaude --cycle -l --minutes 25 --max-cycles 6 --ctx-left 24000

# Custom RepoMap token budget or disable RepoMap
lclaude --cycle -l --minutes 30 --repomap-tokens 2000 --prompt-file cycle_prompt.txt
lclaude --cycle -l --minutes 25 --no-repomap --prompt "Refactor module X per SPEC.md"
```

| `--cycle` Flag | Default | Purpose |
|---|---|---|
| `-l` / `-lm` | prompted | Local profile without or with project MCP |
| `--minutes N` | `60` | Time limit per cycle (wrap-up starts `warn-before` min early) |
| `--warn-before N` | `8` | Minutes before end to throttle reasoning and save `memory.md` |
| `--ctx-left N` | `24000` | Remaining KV context threshold (tokens) for graceful wrap-up |
| `--max-cycles N` | `10` | Maximum cycles (`0` = unlimited until `STATUS: ALL_DONE`) |
| `--pause N` | `8` | Pause in seconds between cycles |
| `--repomap-tokens N` | `1400` | Target token budget for Aider RepoMap (`0` disables) |
| `--no-repomap` | off | Disable RepoMap generation |
| `--prompt "..."` | — | Direct task prompt |
| `--prompt-file path` | auto `cycle_prompt.txt` / `SPEC.md` | Path to prompt file |

---

## 5. Benchmarks & Real-World Results

**Hardware:** Laptop **RTX 4070 (8 GB VRAM, Ada `sm_89`)**, Intel Core i7-12700H, 16 GB RAM, Windows 11.  
**Stack:** `Basalt-Ada` + `Qwen4-35B-A3B UD-IQ3_XXS` + `DFlash2`, KV cache `k8v4`.

### Benchmark 1 — Large Existing Codebase (`TG_Dowloader_bot`, 60 Python files, ~14k LOC): Adding `/find` Feature
Identical prompt, exact pre-feature snapshot (`406 passed` baseline tests), strict zero-leak isolation.

| Metric | Baseline `lclaude` (`v1.0`, `low / 2300`) | `lclaude v1.1` (`RepoMap`, `high / 5000`) | Delta |
|---|---|---|---|
| **RepoMap generation** | — | **`0.65 s`** (`60 files → ~1 357 tok`) | `+0.05%` overhead |
| **Code exploration (`Read + Glob + Grep`)** | `29` (`Read=22, Grep=7`) | **`14`** (`Read=14, Grep=0`) | **−52% (2.1× fewer)** |
| **`Grep` calls** | `7` | **`0`** | **−100%** |
| **Assistant turns** | `165` | **`124`** | **−25%** |
| **`Edit` calls** | `32` | **`21`** | **−34%** |
| **Output tokens** | `128 236` | **`122 486`** | **−4.5%** |
| **Thinking characters (`<think>`)** | `81 992` | `109 867` | `+34%` (due to `high / 5000`) |
| **Session wall-clock time** | `22m 40s` | **`22m 40s`** (`~29–34.5 t/s` avg in `server.log`) | Same wall time despite 2× higher thinking budget |
| **Independent `pytest -q`** | `439 passed` (+32) | **`432 passed in 15.09s`** (+26, 0 regressions) | **100% pass** |

### Benchmark 2 — Greenfield 5-Stage Project (`KanbanLite`: SQLite + Tracker + REST/SSE + Web UI + CLI/E2E)
Identical 5-stage `SPEC.md`; in `v1.1` the folder started with **only `SPEC.md`** (`memory.md` and cycle prompt auto-initialized).

| Stage | Baseline `lclaude` (`v1.0`, `low / 2300`) | `lclaude v1.1` (`RepoMap + auto-init`, `high / 2600`) | Notes |
|---|---|---|---|
| **Stage 1** (`models.py`, `db.py`, tests) | `16.1 min` (Cycle 1) | **`14.7 min`** (Cycle 1) | **−9%** |
| **Stage 2** (`tracker.py`, tests) | `9.4 min` (Cycle 2) | **`9.4 min`** (Cycle 2, RepoMap `1.15 s`) | Equal |
| **Stage 3** (`server.py` REST + SSE, tests) | `22.0 min` (**2 cycles**: `19.5 + 2.5`) | **`14.9 min`** (**1 cycle**, RepoMap `1.01 s`) | **−32%**, saved an entire cycle |
| **Stage 4** (`static/index.html`, tests) | `13.0 min` (877 lines) | `18.9 min` (**1 137 lines**, RepoMap `0.87 s`) | Larger UI |
| **Stage 5** (`cli.py`, E2E, `README.md`) | `15.1 min` (in-memory timer) | `23.3 min` (**+SQLite persistent timer**, RepoMap `0.86 s`) | Cross-process CLI timer persisted in SQLite `meta` table |
| **Total** | `1h 16m 14s` (**6 cycles**, ~4 300 LOC, 137 tests OK) | `1h 21m 49s` (**5 cycles**, **~5 000 LOC**, 101 tests OK, 0 warnings) | **−1 cycle**, **+8.3% LOC/min** (`61.1` vs `56.4`) |

---

## 6. Credits & License

- `lclaude-cycle` is released under the **MIT License** ([LICENSE](LICENSE)).
- The repository map engine (`src/repomap/aider_repomap.py` and `src/repomap/queries/tree-sitter-language-pack/*.scm`) is adapted from **[Aider](https://github.com/Aider-AI/aider)** under the **Apache License 2.0**. Full attribution and modification summary are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
