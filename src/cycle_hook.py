#!/usr/bin/env python3
"""
Global iterative-cycle hook for `lmclaude --cycle` (v1.3).

Features:
  - Unified `.lmclaude/` workspace & SessionStart context injection via `context_builder.py`
    (`.lmclaude/CLAUDE.md`, `git log`, open `TODO.md` tasks, capped tail of `memory.md`,
     full `errors.md`, and Aider RepoMap / stdlib fallback)
  - Context (GET /slots) and timer triggers with live reasoning cap (POST /v1/reasoning)
  - Order-independent STAGE_DONE / ALL_DONE detection (allows follow-up updates to
    TODO.md / errors.md even if memory.md is written first) and Stop guard
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from context_builder import (  # noqa: E402
    build_session_context,
    resolve_workspace_files,
)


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

CLAUDE_HOME = Path(os.environ.get("LMCLAUDE_HOME") or _SCRIPT_DIR)
STATE_DIR = Path(
    os.environ.get("LCYCLE_STATE_DIR") or (CLAUDE_HOME / "cycle_state")
)
STATE_DIR.mkdir(parents=True, exist_ok=True)
TIMER_FILE = STATE_DIR / "timer.json"
CYCLE_DONE = STATE_DIR / ".cycle_done"
ALL_DONE = STATE_DIR / ".all_done"
REPOMAP_STATS_FILE = STATE_DIR / "repomap_stats.jsonl"

MAX_PENDING_META_OPS = 5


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
            if used == 0:
                used = int(s.get("n_past") or s.get("n_decoded") or 0)
            if used == 0 and isinstance(s.get("next_token"), list) and s["next_token"]:
                nt = s["next_token"][0]
                if isinstance(nt, dict):
                    used = int(nt.get("n_decoded") or 0)
            if n_ctx > best_nctx:
                best_nctx = n_ctx
            if used > best_used:
                best_used = used
        return best_used, best_nctx
    except Exception:
        return 0, 0


def _load_state() -> dict[str, Any]:
    if TIMER_FILE.exists():
        try:
            return json.loads(TIMER_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "start": time.time(),
        "last_tool": time.time(),
        "tool_calls": 0,
        "baseline_ctx": 0,
        "wrap_triggered": False,
        "stop_nudged": False,
        "reason": None,
        "pending_done": None,
        "pending_meta_ops": 0,
    }


def _save_state(data: dict[str, Any]) -> None:
    TIMER_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _project_root(payload: dict[str, Any]) -> Path:
    env_proj = os.environ.get("LMCLAUDE_PROJECT_DIR", "").strip()
    if env_proj:
        return Path(env_proj)
    cwd = payload.get("cwd")
    if cwd:
        return Path(cwd)
    return Path.cwd()


def _rel_display(path: Path, project_root: Path) -> str:
    try:
        return path.resolve().relative_to(project_root.resolve()).as_posix()
    except Exception:
        return path.name


def _resolve_tool_path(payload: dict[str, Any], proj_root: Path) -> Path | None:
    tool_input = payload.get("tool_input") or {}
    target = str(tool_input.get("file_path") or tool_input.get("path") or "").strip()
    if not target:
        return None
    p = Path(target)
    if not p.is_absolute():
        p = proj_root / p
    try:
        return p.resolve()
    except Exception:
        return p


def _norm_path(p: Path) -> str:
    try:
        return str(p.resolve()).lower()
    except Exception:
        return str(p).lower()


def _allowed_memory_paths(proj_root: Path, mem_path: Path) -> set[str]:
    return {
        _norm_path(mem_path),
        _norm_path(proj_root / ".lmclaude" / "memory.md"),
        _norm_path(proj_root / "memory.md"),
    }


def _allowed_workspace_meta_paths(proj_root: Path, ws: Any) -> set[str]:
    cands = [
        ws.memory_md,
        ws.todo_md,
        ws.errors_md,
        ws.claude_md,
        proj_root / ".claude" / "CLAUDE.md",
    ]
    for name in ("memory.md", "TODO.md", "errors.md", "CLAUDE.md"):
        cands.append(proj_root / ".lmclaude" / name)
        cands.append(proj_root / name)
    return {_norm_path(c) for c in cands}


def _is_memory_write(
    tool_name: str, payload: dict[str, Any], proj_root: Path, mem_path: Path
) -> bool:
    if tool_name not in ("Write", "Edit"):
        return False
    resolved = _resolve_tool_path(payload, proj_root)
    if resolved is None:
        return False
    return _norm_path(resolved) in _allowed_memory_paths(proj_root, mem_path)


def _is_workspace_meta_op(
    tool_name: str, payload: dict[str, Any], proj_root: Path, ws: Any
) -> bool:
    if tool_name not in ("Write", "Edit", "Read"):
        return False
    resolved = _resolve_tool_path(payload, proj_root)
    if resolved is None:
        return False
    return _norm_path(resolved) in _allowed_workspace_meta_paths(proj_root, ws)


def _finalize_cycle_flags(pending_done: str) -> None:
    if pending_done == "all_done":
        ALL_DONE.write_text("all_done\n", encoding="utf-8")
    CYCLE_DONE.write_text(f"{pending_done}\n", encoding="utf-8")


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
    try:
        payload = json.loads(raw) if raw else {}
    except Exception:
        payload = {}

    event = str(payload.get("hook_event_name") or "")
    tool_name = str(payload.get("tool_name") or "")
    proj_root = _project_root(payload)
    ws = resolve_workspace_files(proj_root)
    mem_path = ws.memory_md
    mem_rel = _rel_display(mem_path, proj_root)
    err_rel = _rel_display(ws.errors_md, proj_root)
    todo_rel = _rel_display(ws.todo_md, proj_root)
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
            "pending_done": None,
            "pending_meta_ops": 0,
        })
        for flag in (CYCLE_DONE, ALL_DONE):
            try:
                flag.unlink(missing_ok=True)
            except Exception:
                pass
        _post_reasoning({"reset": True})

        context, _ = build_session_context(
            proj_root,
            claude_home=CLAUDE_HOME,
            cycle_mode=True,
            stats_file=str(REPOMAP_STATS_FILE),
        )
        if context:
            out = {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": context,
                }
            }
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            print(json.dumps(out, ensure_ascii=False))
        return 0

    if event == "Stop":
        if CYCLE_DONE.exists():
            return 0
        state = _load_state()
        pending = state.get("pending_done")
        if pending:
            _finalize_cycle_flags(str(pending))
            return 0
        if state.get("wrap_triggered") and not state.get("stop_nudged"):
            state["stop_nudged"] = True
            _save_state(state)
            out = {
                "decision": "block",
                "reason": (
                    f"Перед завершением цикла обязательно перезапиши краткую передачу смены в `{mem_rel}` "
                    "(1. Что сделано, 2. Что недоделано и в каком состоянии, 3. Следующий шаг), затем заверши ответ."
                ),
            }
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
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
                f"Прогресс сессии уже сохранён в `{mem_rel}` (флаг .cycle_done). "
                "Немедленно заверши ответ без вызова инструментов — запускается новый цикл."
            ),
        }
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        print(json.dumps(out, ensure_ascii=False))
        return 0

    if _is_memory_write(tool_name, payload, proj_root, mem_path):
        written_path = _resolve_tool_path(payload, proj_root)
        check_path = written_path if written_path and written_path.is_file() else mem_path

        new_pending: str | None = None
        if _has_all_done_marker(check_path):
            new_pending = "all_done"
        elif _has_stage_done_marker(check_path):
            new_pending = "stage_done"
        elif state.get("wrap_triggered"):
            new_pending = str(state.get("reason") or "wrap")

        if new_pending is not None:
            already_pending = bool(state.get("pending_done"))
            if state.get("pending_done") != "all_done":
                state["pending_done"] = new_pending
            if already_pending:
                meta_ops = int(state.get("pending_meta_ops", 0)) + 1
                state["pending_meta_ops"] = meta_ops
                _save_state(state)
                if meta_ops > MAX_PENDING_META_OPS:
                    _finalize_cycle_flags(str(state["pending_done"]))
                    out = {
                        "decision": "block",
                        "reason": (
                            f"Прогресс цикла уже сохранён в `{mem_rel}` (завершение зафиксировано). "
                            "Немедленно заверши ответ без вызова инструментов — запускается новый цикл."
                        ),
                    }
                    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
                    print(json.dumps(out, ensure_ascii=False))
                return 0
            _save_state(state)
        return 0

    pending = state.get("pending_done")
    if pending:
        meta_ops = int(state.get("pending_meta_ops", 0))
        if _is_workspace_meta_op(tool_name, payload, proj_root, ws) and meta_ops < MAX_PENDING_META_OPS:
            state["pending_meta_ops"] = meta_ops + 1
            _save_state(state)
            return 0
        _finalize_cycle_flags(str(pending))
        out = {
            "decision": "block",
            "reason": (
                f"Прогресс цикла уже сохранён в `{mem_rel}` (завершение зафиксировано). "
                "Не начинай новых действий по коду — немедленно заверши ответ без вызова инструментов, запускается новый цикл."
            ),
        }
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        print(json.dumps(out, ensure_ascii=False))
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
                    f"Сразу обнови `{todo_rel}` (и при важных граблях кратко допиши их в `{err_rel}`), "
                    f"затем ПЕРЕЗАПИШИ передачу смены в `{mem_rel}` (<= 40-50 строк): "
                    "1) Что сделано в этой смене и как, 2) Что недоделано и в каком состоянии, 3) Следующий шаг "
                    "(если вся задача полностью завершена, добавь ОТДЕЛЬНОЙ строкой `STATUS: ALL_DONE`). "
                    f"После сохранения памяти НЕМЕДЛЕННО заверши ответ — откроется новая чистая сессия."
                ),
            }
        }
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
