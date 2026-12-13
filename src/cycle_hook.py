#!/usr/bin/env python3
"""
Global iterative-cycle hook for `lclaude --cycle` (v1.1).

Features:
  - Auto-initialization of starter memory.md if absent
  - Automatic Aider RepoMap injection on SessionStart (Tree-sitter + PageRank
    or zero-dependency stdlib fallback via ~/.claude/lclaude_repomap/repomap_runner.py)
  - Context (GET /slots) and timer triggers with live reasoning cap (POST /v1/reasoning)
  - STAGE_DONE / ALL_DONE detection and Stop guard
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)).strip())
    except Exception:
        return default


BASE_URL = os.environ.get("LCYCLE_BASE_URL", "http://127.0.0.1:8080").rstrip("/")
AUTH_TOKEN = os.environ.get("LCYCLE_AUTH_TOKEN", "basalt")
LIMIT_MIN = max(2, _env_int("LCYCLE_LIMIT_MIN", 60))
WARN_BEFORE_MIN = max(1, _env_int("LCYCLE_WARN_BEFORE_MIN", 8))
MIN_CTX_LEFT = max(1000, _env_int("LCYCLE_MIN_CTX_LEFT", 20000))
WRAP_EFFORT = os.environ.get("LCYCLE_WRAP_EFFORT", "low").strip() or "low"
WRAP_BUDGET = max(256, _env_int("LCYCLE_WRAP_BUDGET", 2000))

REPOMAP_PY = os.environ.get("LCLAUDE_REPOMAP_PY", "").strip() or sys.executable
REPOMAP_SCRIPT = os.environ.get("LCLAUDE_REPOMAP_SCRIPT", "").strip() or str(
    Path.home() / ".claude" / "lclaude_repomap" / "repomap_runner.py"
)
REPOMAP_TOKENS = max(0, _env_int("LCLAUDE_REPOMAP_TOKENS", 1400))
REPOMAP_CACHE = os.environ.get("LCLAUDE_REPOMAP_CACHE", "").strip()

STATE_DIR = Path(os.environ.get("LCYCLE_STATE_DIR") or (Path.home() / ".claude" / "cycle_state"))
STATE_DIR.mkdir(parents=True, exist_ok=True)
TIMER_FILE = STATE_DIR / "timer.json"
CYCLE_DONE = STATE_DIR / ".cycle_done"
ALL_DONE = STATE_DIR / ".all_done"
REPOMAP_STATS_FILE = STATE_DIR / "repomap_stats.jsonl"

STARTER_MEMORY_TEMPLATE = """# Память проекта (lclaude)

## Что сделано
- (пока нет завершённых этапов)

## На чём остановился
- Старт проекта.

## Важные нюансы
- (фиксируй здесь ключевые особенности среды, команды тестов и архитектурные решения)

## Куда двигаться дальше
1. Выполнить первый незавершённый этап из SPEC.md / задачи.
"""


def _headers() -> dict[str, str]:
    h = {"Content-Type": "application/json"}
    if AUTH_TOKEN:
        h["Authorization"] = f"Bearer {AUTH_TOKEN}"
        h["X-Remote-Token"] = AUTH_TOKEN
    return h


def _post_reasoning(payload: dict[str, Any]) -> bool:
    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{BASE_URL}/v1/reasoning",
            data=data,
            headers=_headers(),
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def _get_context_usage() -> tuple[int, int]:
    """Returns (ctx_used, n_ctx) from Basalt-Ada GET /slots, or (0, 0) if unavailable."""
    try:
        req = urllib.request.Request(f"{BASE_URL}/slots", headers=_headers(), method="GET")
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            slots = json.loads(resp.read().decode("utf-8", errors="replace"))
        if not isinstance(slots, list) or not slots:
            return 0, 0
        best_used = 0
        best_nctx = 0
        for s in slots:
            if not isinstance(s, dict):
                continue
            n_ctx = int(s.get("n_ctx") or 0)
            used = int(s.get("ctx_used") or 0)
            if used == 0:
                used = int(s.get("prompt_tokens") or 0) + int(s.get("generated") or 0)
            if used >= best_used:
                best_used = used
                best_nctx = n_ctx
        return best_used, best_nctx
    except Exception:
        return 0, 0


def _load_state() -> dict[str, Any]:
    if TIMER_FILE.exists():
        try:
            return json.loads(TIMER_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"start": time.time(), "wrap_triggered": False, "stop_nudged": False, "reason": None}


def _save_state(data: dict[str, Any]) -> None:
    TIMER_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _project_root(payload: dict[str, Any]) -> Path:
    env_proj = os.environ.get("LCLAUDE_PROJECT_DIR", "").strip()
    if env_proj:
        return Path(env_proj)
    cwd = payload.get("cwd")
    if cwd:
        return Path(cwd)
    return Path.cwd()


def _memory_path(payload: dict[str, Any]) -> Path:
    env_mem = os.environ.get("LCYCLE_MEMORY_FILE", "").strip()
    if env_mem:
        return Path(env_mem)
    return _project_root(payload) / "memory.md"


def _ensure_memory_initialized(mem_path: Path) -> bool:
    if mem_path.is_file():
        return False
    try:
        mem_path.parent.mkdir(parents=True, exist_ok=True)
        mem_path.write_text(STARTER_MEMORY_TEMPLATE, encoding="utf-8")
        return True
    except Exception:
        return False


def _generate_repomap(project_root: Path, mem_path: Path) -> str:
    if REPOMAP_TOKENS <= 0 or not REPOMAP_PY or not Path(REPOMAP_PY).is_file():
        return ""
    if not Path(REPOMAP_SCRIPT).is_file():
        return ""
    cmd = [
        REPOMAP_PY,
        REPOMAP_SCRIPT,
        "--root",
        str(project_root),
        "--tokens",
        str(REPOMAP_TOKENS),
        "--memory",
        str(mem_path),
        "--stats-file",
        str(REPOMAP_STATS_FILE),
    ]
    spec_path = project_root / "SPEC.md"
    if spec_path.is_file():
        cmd.extend(["--spec", str(spec_path)])
    if REPOMAP_CACHE:
        cmd.extend(["--cache-dir", REPOMAP_CACHE])
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if res.returncode == 0:
            return (res.stdout or "").strip()
    except Exception:
        pass
    return ""


def _is_memory_write(tool_name: str, payload: dict[str, Any], mem_path: Path) -> bool:
    if tool_name not in ("Write", "Edit"):
        return False
    tool_input = payload.get("tool_input") or {}
    target = str(tool_input.get("file_path") or tool_input.get("path") or "").strip()
    if not target:
        return False
    try:
        return Path(target).name.lower() == mem_path.name.lower()
    except Exception:
        return target.lower().endswith("memory.md")


def _has_all_done_marker(mem_path: Path) -> bool:
    if not mem_path.is_file():
        return False
    try:
        text = mem_path.read_text(encoding="utf-8", errors="replace")
        return bool(re.search(r"^\s*(?:STATUS:\s*ALL_DONE|\[ALL_DONE\])\s*$", text, re.MULTILINE))
    except Exception:
        return False


def _has_stage_done_marker(mem_path: Path) -> bool:
    if not mem_path.is_file():
        return False
    try:
        text = mem_path.read_text(encoding="utf-8", errors="replace")
        return bool(re.search(r"^\s*(?:STATUS:\s*STAGE_DONE|\[STAGE_DONE\])\s*$", text, re.MULTILINE))
    except Exception:
        return False


def main() -> int:
    raw = sys.stdin.read().lstrip("\ufeff").strip()
    payload = json.loads(raw) if raw else {}
    event = str(payload.get("hook_event_name") or "")
    tool_name = str(payload.get("tool_name") or "")
    proj_root = _project_root(payload)
    mem_path = _memory_path(payload)
    now = time.time()

    if event == "SessionStart":
        base_used, _ = _get_context_usage()
        _save_state({
            "start": now,
            "last_tool": now,
            "tool_calls": 0,
            "baseline_ctx": base_used,
            "wrap_triggered": False,
            "stop_nudged": False,
            "reason": None,
        })
        for flag in (CYCLE_DONE, ALL_DONE):
            try:
                flag.unlink(missing_ok=True)
            except Exception:
                pass
        _post_reasoning({"reset": True})

        _ensure_memory_initialized(mem_path)

        context_parts: list[str] = []
        if mem_path.is_file():
            try:
                raw_mem = mem_path.read_text(encoding="utf-8", errors="replace")
                cleaned_mem = re.sub(
                    r"(?m)^\s*(?:STATUS:\s*STAGE_DONE|\[STAGE_DONE\])\s*\r?\n?", "", raw_mem
                )
                if cleaned_mem != raw_mem:
                    mem_path.write_text(cleaned_mem, encoding="utf-8")
                content = cleaned_mem.strip()
                if content:
                    context_parts.append(
                        "Контекст состояния проекта из файла memory.md:\n\n"
                        f"{content}"
                    )
            except Exception:
                pass

        repo_map = _generate_repomap(proj_root, mem_path)
        if repo_map:
            context_parts.append(
                "Актуальная карта репозитория (Aider RepoMap — файлы, классы и сигнатуры; "
                "используй её сразу, не сканируй проект с нуля через Glob/Read без необходимости):\n\n"
                f"```text\n{repo_map}\n```"
            )

        if context_parts:
            context_parts.append(
                "Продолжай работу с пункта «Куда двигаться дальше». "
                "После завершения текущего этапа обнови memory.md и добавь `STATUS: STAGE_DONE` "
                "(или `STATUS: ALL_DONE`, если вся задача полностью выполнена)."
            )
            out = {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": "\n\n---\n\n".join(context_parts),
                }
            }
            print(json.dumps(out, ensure_ascii=False))
        return 0

    if event == "Stop":
        if CYCLE_DONE.exists():
            return 0
        state = _load_state()
        if state.get("wrap_triggered") and not state.get("stop_nudged"):
            state["stop_nudged"] = True
            _save_state(state)
            out = {
                "decision": "block",
                "reason": (
                    "Перед завершением цикла обязательно запиши краткие итоги сессии в memory.md "
                    "(1. Что сделано, 2. На чём остановился, 3. Куда двигаться дальше), затем заверши ответ."
                ),
            }
            print(json.dumps(out, ensure_ascii=False))
        return 0

    if event != "PostToolUse":
        return 0

    state = _load_state()
    state["last_tool"] = now
    state["tool_calls"] = int(state.get("tool_calls", 0)) + 1
    _save_state(state)

    if CYCLE_DONE.exists():
        out = {
            "decision": "block",
            "reason": (
                "Прогресс сессии уже сохранён в memory.md (флаг .cycle_done). "
                "Немедленно заверши ответ без вызова инструментов — запускается новый цикл."
            ),
        }
        print(json.dumps(out, ensure_ascii=False))
        return 0

    if _is_memory_write(tool_name, payload, mem_path):
        if _has_all_done_marker(mem_path):
            ALL_DONE.write_text("all_done\n", encoding="utf-8")
            CYCLE_DONE.write_text("all_done\n", encoding="utf-8")
            return 0
        if _has_stage_done_marker(mem_path):
            CYCLE_DONE.write_text("stage_done\n", encoding="utf-8")
            return 0
        if state.get("wrap_triggered"):
            CYCLE_DONE.write_text(str(state.get("reason") or "wrap") + "\n", encoding="utf-8")
            return 0
        return 0

    if state.get("wrap_triggered"):
        return 0

    trigger_reason = None
    trigger_detail = ""

    ctx_used, n_ctx = _get_context_usage()
    stale_ctx = (
        int(state.get("tool_calls", 0)) < 2
        and ctx_used > 0
        and ctx_used == int(state.get("baseline_ctx", 0))
    )
    if n_ctx > 0 and ctx_used > 0 and not stale_ctx:
        eff_min_ctx_left = min(MIN_CTX_LEFT, max(4000, n_ctx // 4))
        ctx_left = n_ctx - ctx_used
        if ctx_left <= eff_min_ctx_left:
            trigger_reason = "context"
            trigger_detail = (
                f"до конца контекста осталось {ctx_left} токенов "
                f"(занято {ctx_used} из {n_ctx}, порог {eff_min_ctx_left})"
            )

    if trigger_reason is None:
        elapsed_sec = now - float(state.get("start", now))
        warn_at_sec = max(60, (LIMIT_MIN - WARN_BEFORE_MIN) * 60)
        if elapsed_sec >= warn_at_sec:
            left_min = max(0, round((LIMIT_MIN * 60 - elapsed_sec) / 60, 1))
            trigger_reason = "timer"
            trigger_detail = (
                f"до конца лимита времени ({LIMIT_MIN} мин) осталось ~{left_min} мин "
                f"(порог {WARN_BEFORE_MIN} мин)"
            )

    if trigger_reason is not None:
        state["wrap_triggered"] = True
        state["reason"] = trigger_reason
        _save_state(state)

        switched = _post_reasoning({"effort": WRAP_EFFORT, "budget": WRAP_BUDGET})
        switch_note = (
            f"Ограничение размышлений переключено на {WRAP_EFFORT} / {WRAP_BUDGET} токенов."
            if switched
            else f"Держи размышления минимальными ({WRAP_EFFORT}, <= {WRAP_BUDGET} токенов)."
        )

        out = {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": (
                    f"ВНИМАНИЕ — ЗАВЕРШЕНИЕ ЦИКЛА ({trigger_detail}). "
                    f"{switch_note} "
                    "Больше НЕ начинай новых действий и не вызывай других инструментов. "
                    f"Сразу кратко запиши итоги этой сессии в {mem_path.name}: "
                    "1) Что сделано, 2) На чём остановился, 3) Куда двигаться дальше "
                    "(если вся задача полностью завершена, добавь ОТДЕЛЬНОЙ строкой `STATUS: ALL_DONE`; не пиши эту фразу внутри планов на будущее). "
                    "После записи memory.md НЕМЕДЛЕННО заверши ответ — откроется новая чистая сессия."
                ),
            }
        }
        print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
