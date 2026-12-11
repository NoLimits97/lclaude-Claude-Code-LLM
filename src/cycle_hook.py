#!/usr/bin/env python3
"""
Global iterative-cycle hook for `lclaude --cycle` (Claude Code + Basalt-Ada).

Configured via environment variables (no project .claude/settings.json needed):
  LCYCLE_BASE_URL         Base URL of Basalt-Ada or remote gateway (default http://127.0.0.1:8080)
  LCYCLE_AUTH_TOKEN       Bearer / X-Remote-Token (default basalt)
  LCYCLE_LIMIT_MIN        Total cycle duration in minutes (default 60)
  LCYCLE_WARN_BEFORE_MIN  Minutes before end to trigger wrap-up (default 8)
  LCYCLE_MIN_CTX_LEFT     Remaining context tokens threshold to trigger wrap-up (default 20000)
  LCYCLE_WRAP_EFFORT      Reasoning effort during wrap-up (default low)
  LCYCLE_WRAP_BUDGET      Reasoning token budget during wrap-up (default 2000)
  LCYCLE_STATE_DIR        Directory for .timer.json / .cycle_done / .all_done
  LCYCLE_MEMORY_FILE      Path to project memory.md (default <cwd>/memory.md)
"""

from __future__ import annotations

import json
import os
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

STATE_DIR = Path(os.environ.get("LCYCLE_STATE_DIR") or (Path.home() / ".claude" / "cycle_state"))
STATE_DIR.mkdir(parents=True, exist_ok=True)
TIMER_FILE = STATE_DIR / "timer.json"
CYCLE_DONE = STATE_DIR / ".cycle_done"
ALL_DONE = STATE_DIR / ".all_done"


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


def _memory_path(payload: dict[str, Any]) -> Path:
    env_mem = os.environ.get("LCYCLE_MEMORY_FILE", "").strip()
    if env_mem:
        return Path(env_mem)
    cwd = payload.get("cwd")
    if cwd:
        return Path(cwd) / "memory.md"
    return Path.cwd() / "memory.md"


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
        import re
        text = mem_path.read_text(encoding="utf-8", errors="replace")
        return bool(re.search(r"^\s*(?:STATUS:\s*ALL_DONE|\[ALL_DONE\])\s*$", text, re.MULTILINE))
    except Exception:
        return False


def _has_stage_done_marker(mem_path: Path) -> bool:
    if not mem_path.is_file():
        return False
    try:
        import re
        text = mem_path.read_text(encoding="utf-8", errors="replace")
        return bool(re.search(r"^\s*(?:STATUS:\s*STAGE_DONE|\[STAGE_DONE\])\s*$", text, re.MULTILINE))
    except Exception:
        return False


def main() -> int:
    raw = sys.stdin.read().lstrip("\ufeff").strip()
    payload = json.loads(raw) if raw else {}
    event = str(payload.get("hook_event_name") or "")
    tool_name = str(payload.get("tool_name") or "")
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
        # Restore normal reasoning settings for the new cycle
        _post_reasoning({"reset": True})

        if mem_path.is_file():
            try:
                import re
                raw_mem = mem_path.read_text(encoding="utf-8", errors="replace")
                cleaned_mem = re.sub(r"(?m)^\s*(?:STATUS:\s*STAGE_DONE|\[STAGE_DONE\])\s*\r?\n?", "", raw_mem)
                if cleaned_mem != raw_mem:
                    mem_path.write_text(cleaned_mem, encoding="utf-8")
                content = cleaned_mem.strip()
                if content:
                    out = {
                        "hookSpecificOutput": {
                            "hookEventName": "SessionStart",
                            "additionalContext": (
                                "Контекст предыдущей сессии из файла memory.md:\n\n"
                                f"{content}\n\n"
                                "Продолжай работу с пункта «куда двигаться дальше». "
                                "Если вся задача полностью выполнена — напиши в memory.md строку `STATUS: ALL_DONE`."
                            ),
                        }
                    }
                    print(json.dumps(out, ensure_ascii=False))
            except Exception:
                pass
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

    # After memory.md was saved and .cycle_done created, block any further tool calls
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

    # Check if model just wrote memory.md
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
        # Voluntary mid-cycle memory.md update without STAGE_DONE/ALL_DONE — let it continue
        return 0

    if state.get("wrap_triggered"):
        return 0

    # Evaluate triggers: (1) Context remaining <= MIN_CTX_LEFT, (2) Timer remaining <= WARN_BEFORE_MIN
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

        # Immediately cap reasoning to low / 2000 tokens for the wrap-up turn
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
