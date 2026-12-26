#!/usr/bin/env python3
"""
Shared workspace & SessionStart context builder for `lmclaude` v1.3
(both interactive mode and `--cycle` mode).

Workspace layout (default in `<project>/.lmclaude/`):
  - .lmclaude/CLAUDE.md   Project rules, stack, test commands (injected if not in root/.claude/)
  - .lmclaude/TODO.md     Concrete task checklist ([ ] / [~] / [x])
  - .lmclaude/memory.md   Shift handoff snapshot (overwritten each shift, <= 40-50 lines)
  - .lmclaude/errors.md   Long-lived errors, gotchas, dead APIs, fragile invariants (loaded in full)

Legacy compatibility:
  If a project already stores CLAUDE.md / TODO.md / memory.md / errors.md in its root,
  those files are discovered automatically without creating conflicting empty duplicates.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


WORKSPACE_DIR_NAME = ".lmclaude"

DEFAULT_MEMORY_MAX_CHARS = 4096
DEFAULT_MEMORY_MAX_LINES = 100
DEFAULT_ERRORS_WARN_BYTES = 4096
DEFAULT_ERRORS_WARN_LINES = 80
DEFAULT_TODO_MAX_CHARS = 4096
DEFAULT_TODO_MAX_LINES = 80
DEFAULT_CLAUDE_MD_MAX_CHARS = 16384


STARTER_CLAUDE_MD = """# Правила проекта (lmclaude)

## Стек и окружение
- (заполни: язык, venv/рантайм, ключевые зависимости)

## Команды проверки и тестов
- (заполни: команда запуска тестов / сборки / линтера)

## Ограничения
- Не редактируй `.env` и секреты.
- После изменений прогоняй тесты.
"""

STARTER_TODO_MD = """# TODO — план задач проекта

> Статусы: `[ ]` не начато · `[~]` в работе · `[x]` готово

## Текущие задачи
- [ ] Определить и выполнить первую задачу
"""

STARTER_MEMORY_MD = """# Передача смены (Handoff)

> Перезаписывай этот файл ЦЕЛИКОМ (не копи историю всех прошлых задач — она в `git log` и `TODO.md`, лимит ~40-50 строк).

## Что сделано в последней смене
- (пока нет записей)

## Недоделано / текущее состояние
- Старт проекта.

## Следующий шаг
1. Проверить `TODO.md` и начать первую открытую задачу.
"""

STARTER_ERRORS_MD = """# Ошибки, грабли и ограничения

> Дописывай сюда коротко (1-2 строки) только реальные грабли: падения среды, мёртвые API, хрупкие инварианты и неочевидные фиксы. Не пиши сюда прогресс задач.
> Держи файл компактным: удаляй устаревшие/исправленные пункты, а повторяющиеся и системные ограничения переноси как правила в `CLAUDE.md`.

- (пока нет записей)
"""


@dataclass(frozen=True)
class WorkspaceFiles:
    project_root: Path
    ws_dir: Path
    claude_md: Path
    claude_md_from_ws_dir: bool
    todo_md: Path
    memory_md: Path
    errors_md: Path


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)).strip())
    except Exception:
        return default


def find_repomap_py(claude_home: Path) -> str:
    env_py = os.environ.get("LMCLAUDE_REPOMAP_PY", "").strip()
    if env_py and Path(env_py).is_file():
        return env_py
    venv_py = claude_home / "lmclaude_repomap" / ".venv" / "Scripts" / "python.exe"
    if venv_py.is_file():
        return str(venv_py)
    for env_key in ("APPDATA", "LOCALAPPDATA"):
        base = os.environ.get(env_key, "").strip()
        if base:
            cand = Path(base) / "uv" / "tools" / "aider-chat" / "Scripts" / "python.exe"
            if cand.is_file():
                return str(cand)
    return sys.executable


def is_safe_project_dir(path: Path) -> bool:
    """Refuse auto-initialization in drive roots or generic user/system folders."""
    try:
        resolved = path.resolve()
    except Exception:
        return False

    if resolved == resolved.parent:
        return False

    norm = str(resolved).rstrip("\\/").lower()
    blocked: set[str] = set()
    home = Path.home().resolve()
    blocked.add(str(home).rstrip("\\/").lower())
    for sub in ("desktop", "downloads", "documents", "appdata", "pictures", "videos", "music"):
        blocked.add(str((home / sub).resolve()).rstrip("\\/").lower())

    for env_name in (
        "TEMP",
        "TMP",
        "WINDIR",
        "SystemRoot",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramData",
    ):
        val = os.environ.get(env_name, "").strip()
        if val:
            try:
                blocked.add(str(Path(val).resolve()).rstrip("\\/").lower())
            except Exception:
                pass

    return norm not in blocked


def _pick_file(project_root: Path, filename: str, env_override: str = "") -> Path:
    if env_override:
        return Path(env_override)
    ws_cand = project_root / WORKSPACE_DIR_NAME / filename
    if ws_cand.is_file():
        return ws_cand
    root_cand = project_root / filename
    if root_cand.is_file():
        return root_cand
    return ws_cand


def resolve_workspace_files(project_root: Path) -> WorkspaceFiles:
    ws_dir = project_root / WORKSPACE_DIR_NAME

    env_mem = os.environ.get("LCYCLE_MEMORY_FILE", "").strip()
    memory_md = _pick_file(project_root, "memory.md", env_override=env_mem)
    errors_md = _pick_file(project_root, "errors.md")
    todo_md = _pick_file(project_root, "TODO.md")

    ws_claude = ws_dir / "CLAUDE.md"
    root_claude = project_root / "CLAUDE.md"
    dot_claude = project_root / ".claude" / "CLAUDE.md"
    if ws_claude.is_file():
        claude_md = ws_claude
        claude_from_ws = True
    elif root_claude.is_file():
        claude_md = root_claude
        claude_from_ws = False
    elif dot_claude.is_file():
        claude_md = dot_claude
        claude_from_ws = False
    else:
        claude_md = ws_claude
        claude_from_ws = False

    return WorkspaceFiles(
        project_root=project_root,
        ws_dir=ws_dir,
        claude_md=claude_md,
        claude_md_from_ws_dir=claude_from_ws,
        todo_md=todo_md,
        memory_md=memory_md,
        errors_md=errors_md,
    )


def init_workspace_info(project_root: Path) -> tuple[WorkspaceFiles, bool, list[str]]:
    """
    Create `.lmclaude/` and missing starter templates without clobbering legacy root files.
    Returns (workspace_files, is_safe_dir, created_relative_paths).
    """
    safe = is_safe_project_dir(project_root)
    created: list[str] = []

    if safe:
        ws_dir = project_root / WORKSPACE_DIR_NAME
        try:
            ws_dir.mkdir(parents=True, exist_ok=True)
            if not any(
                p.is_file()
                for p in (
                    ws_dir / "CLAUDE.md",
                    project_root / "CLAUDE.md",
                    project_root / ".claude" / "CLAUDE.md",
                )
            ):
                (ws_dir / "CLAUDE.md").write_text(STARTER_CLAUDE_MD, encoding="utf-8")
                created.append(f"{WORKSPACE_DIR_NAME}/CLAUDE.md")

            for fname, template in (
                ("TODO.md", STARTER_TODO_MD),
                ("memory.md", STARTER_MEMORY_MD),
                ("errors.md", STARTER_ERRORS_MD),
            ):
                if not (ws_dir / fname).is_file() and not (project_root / fname).is_file():
                    (ws_dir / fname).write_text(template, encoding="utf-8")
                    created.append(f"{WORKSPACE_DIR_NAME}/{fname}")
        except Exception:
            pass

    return resolve_workspace_files(project_root), safe, created


def ensure_workspace_initialized(project_root: Path) -> WorkspaceFiles:
    """Create `.lmclaude/` and missing starter templates without clobbering legacy root files."""
    ws, _, _ = init_workspace_info(project_root)
    return ws


def _rel_display(path: Path, project_root: Path) -> str:
    try:
        return path.resolve().relative_to(project_root.resolve()).as_posix()
    except Exception:
        return path.name


_STARTER_TEMPLATES_NORMALIZED = {
    tpl.strip()
    for tpl in (STARTER_CLAUDE_MD, STARTER_TODO_MD, STARTER_MEMORY_MD, STARTER_ERRORS_MD)
}

_PLACEHOLDER_LINES = {
    "- старт проекта.",
    "1. проверить `todo.md` и начать первую открытую задачу.",
    "- [ ] определить и выполнить первую задачу",
}


def _is_placeholder_only(text: str) -> bool:
    stripped_all = text.strip()
    if not stripped_all or stripped_all in _STARTER_TEMPLATES_NORMALIZED:
        return True
    meaningful = []
    for line in stripped_all.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith(">"):
            continue
        low = s.lower()
        if "(пока нет записей)" in low or "(заполни:" in low or low in _PLACEHOLDER_LINES:
            continue
        meaningful.append(s)
    return len(meaningful) == 0


def read_capped_markdown(
    path: Path,
    *,
    max_chars: int = DEFAULT_MEMORY_MAX_CHARS,
    max_lines: int = DEFAULT_MEMORY_MAX_LINES,
    strip_stage_done: bool = False,
    keep_tail: bool = False,
) -> tuple[str, bool, int]:
    """
    Read markdown file with optional char/line caps (pass <= 0 to disable capping).
    When `keep_tail=True`, keeps the most recent tail of the file if truncated.
    Returns (text, was_truncated, original_bytes).
    """
    if not path.is_file():
        return "", False, 0
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
        orig_bytes = len(raw.encode("utf-8"))
    except Exception:
        return "", False, 0

    if strip_stage_done:
        cleaned = re.sub(
            r"(?m)^\s*(?:STATUS:\s*STAGE_DONE|\[STAGE_DONE\])\s*\r?\n?", "", raw
        )
        if cleaned != raw:
            try:
                path.write_text(cleaned, encoding="utf-8")
            except Exception:
                pass
        raw = cleaned

    text = raw.strip()
    if not text:
        return "", False, orig_bytes

    lines = text.splitlines()
    truncated = False
    if max_lines > 0 and len(lines) > max_lines:
        lines = lines[-max_lines:] if keep_tail else lines[:max_lines]
        truncated = True
    joined = "\n".join(lines)
    if max_chars > 0 and len(joined) > max_chars:
        if keep_tail:
            joined = joined[-max_chars:].lstrip()
            first_nl = joined.find("\n")
            if 0 <= first_nl < max_chars // 2:
                joined = joined[first_nl + 1 :].lstrip("\r\n")
        else:
            joined = joined[:max_chars].rstrip()
            last_nl = joined.rfind("\n")
            if last_nl > max_chars // 2:
                joined = joined[:last_nl]
        truncated = True

    return joined, truncated, orig_bytes


_CHECKBOX_RE = re.compile(r"^(\s*(?:[-*+]|\d+[.)])\s*)\[([ xX~])\]\s*(.*)$")
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")


def parse_todo_open_summary(
    todo_path: Path,
    *,
    max_chars: int = DEFAULT_TODO_MAX_CHARS,
    max_lines: int = DEFAULT_TODO_MAX_LINES,
) -> str:
    """
    Deterministically extract ONLY open `[ ]` and in-progress `[~]` tasks from TODO.md,
    preserving their parent headings and reporting done/total counts.
    Falls back to capped raw TODO.md if tasks are written without markdown checkboxes.
    """
    if not todo_path.is_file():
        return ""
    try:
        raw = todo_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""

    if _is_placeholder_only(raw):
        return ""

    done_count = 0
    in_progress_count = 0
    open_count = 0

    headings: dict[int, str] = {}
    emitted_headings: set[tuple[int, str]] = set()
    out_lines: list[str] = []

    capturing_sublines = False
    parent_indent = 0

    for line in raw.splitlines():
        hm = _HEADING_RE.match(line.strip())
        if hm:
            level = len(hm.group(1))
            title = line.strip()
            headings[level] = title
            for deeper in [k for k in headings if k > level]:
                del headings[deeper]
            capturing_sublines = False
            continue

        cm = _CHECKBOX_RE.match(line)
        if cm:
            indent_len = len(line) - len(line.lstrip(" \t"))
            state = cm.group(2).lower()
            if state == "x":
                done_count += 1
                capturing_sublines = False
                continue

            if state == "~":
                in_progress_count += 1
            else:
                open_count += 1

            for lvl in sorted(headings):
                if lvl == 1:
                    continue
                key = (lvl, headings[lvl])
                if key not in emitted_headings:
                    out_lines.append(headings[lvl])
                    emitted_headings.add(key)

            out_lines.append(line.rstrip())
            capturing_sublines = True
            parent_indent = indent_len
            continue

        if capturing_sublines:
            stripped = line.strip()
            if not stripped:
                capturing_sublines = False
            else:
                cur_indent = len(line) - len(line.lstrip(" \t"))
                if cur_indent > parent_indent:
                    out_lines.append(line.rstrip())
                else:
                    capturing_sublines = False

    total = done_count + in_progress_count + open_count
    if total == 0:
        fallback_text, fallback_trunc, _ = read_capped_markdown(
            todo_path,
            max_chars=max_chars,
            max_lines=max_lines,
        )
        if not fallback_text or _is_placeholder_only(fallback_text):
            return ""
        if fallback_trunc:
            fallback_text += "\n... (TODO сокращён по лимиту бюджета)"
        return fallback_text

    header = f"Прогресс TODO: выполнено {done_count}/{total}"
    if in_progress_count:
        header += f", в работе: {in_progress_count}"
    header += f", открыто: {open_count}."

    if not out_lines:
        return f"{header}\nОткрытых пунктов в TODO нет."

    truncated = False
    if len(out_lines) > max_lines:
        out_lines = out_lines[:max_lines]
        truncated = True

    body = "\n".join(out_lines)
    if len(body) > max_chars:
        body = body[:max_chars].rstrip()
        last_nl = body.rfind("\n")
        if last_nl > max_chars // 2:
            body = body[:last_nl]
        truncated = True

    result = f"{header}\n\n{body}"
    if truncated:
        result += "\n... (список открытых задач сокращён по лимиту бюджета)"
    return result


def collect_git_log(project_root: Path, limit: int = 8) -> str:
    """Return short recent `git log --oneline` if project_root is a git work tree."""
    try:
        chk = subprocess.run(
            ["git", "-C", str(project_root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
        )
        if chk.returncode != 0 or chk.stdout.strip().lower() != "true":
            return ""
        res = subprocess.run(
            ["git", "-C", str(project_root), "log", f"-n{limit}", "--oneline"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
        )
        if res.returncode == 0:
            return (res.stdout or "").strip()
    except Exception:
        pass
    return ""


def generate_repomap(
    project_root: Path,
    *,
    claude_home: Path,
    mem_path: Path | None = None,
    todo_path: Path | None = None,
    tokens: int | None = None,
    cache_dir: str = "",
    stats_file: str = "",
) -> str:
    rm_tokens = _env_int("LMCLAUDE_REPOMAP_TOKENS", 4000) if tokens is None else max(0, tokens)
    rm_py = find_repomap_py(claude_home)
    rm_script = os.environ.get("LMCLAUDE_REPOMAP_SCRIPT", "").strip() or str(
        claude_home / "lmclaude_repomap" / "repomap_runner.py"
    )
    if rm_tokens <= 0 or not rm_py or not Path(rm_py).is_file() or not Path(rm_script).is_file():
        return ""

    cmd = [
        rm_py,
        rm_script,
        "--root",
        str(project_root),
        "--tokens",
        str(rm_tokens),
    ]
    if mem_path and mem_path.is_file():
        cmd.extend(["--memory", str(mem_path)])
    if todo_path and todo_path.is_file():
        cmd.extend(["--todo", str(todo_path)])
    spec_path = project_root / "SPEC.md"
    if spec_path.is_file():
        cmd.extend(["--spec", str(spec_path)])
    eff_cache = cache_dir or os.environ.get("LMCLAUDE_REPOMAP_CACHE", "").strip()
    if eff_cache:
        cmd.extend(["--cache-dir", eff_cache])
    eff_stats = stats_file or os.environ.get("LMCLAUDE_REPOMAP_STATS", "").strip()
    if eff_stats:
        cmd.extend(["--stats-file", eff_stats])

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


def build_session_context(
    project_root: Path,
    *,
    claude_home: Path,
    cycle_mode: bool = False,
    stats_file: str = "",
) -> tuple[str, WorkspaceFiles]:
    """
    Build deterministic SessionStart `additionalContext` shared across
    both interactive `lmclaude` and `lmclaude --cycle`.
    """
    ws = ensure_workspace_initialized(project_root)

    mem_rel = _rel_display(ws.memory_md, project_root)
    err_rel = _rel_display(ws.errors_md, project_root)
    todo_rel = _rel_display(ws.todo_md, project_root)
    claude_rel = _rel_display(ws.claude_md, project_root)

    parts: list[str] = []

    # 1. Project rules from `.lmclaude/CLAUDE.md` (Claude Code only auto-loads root or `.claude/CLAUDE.md`)
    if ws.claude_md_from_ws_dir and ws.claude_md.is_file():
        claude_text, claude_trunc, _ = read_capped_markdown(
            ws.claude_md,
            max_chars=DEFAULT_CLAUDE_MD_MAX_CHARS,
            max_lines=400,
        )
        if claude_text and not _is_placeholder_only(claude_text):
            block = f"Инструкции проекта из `{claude_rel}`:\n\n{claude_text}"
            if claude_trunc:
                block += "\n\n(Инструкции сокращены по лимиту бюджета.)"
            parts.append(block)

    # 2. Recent git history (~100 tokens)
    git_log = collect_git_log(project_root, limit=8)
    if git_log:
        parts.append(f"Последние коммиты (`git log -n 8 --oneline`):\n\n```text\n{git_log}\n```")

    # 3. Open / in-progress tasks from TODO.md (only unfinished items + X/Y progress)
    todo_summary = parse_todo_open_summary(ws.todo_md)
    if todo_summary:
        parts.append(f"Активные задачи из `{todo_rel}`:\n\n{todo_summary}")

    # 4. Shift handoff from memory.md (hard-capped at 4 KB / 100 lines, keeping most recent tail)
    mem_text, mem_trunc, mem_bytes = read_capped_markdown(
        ws.memory_md,
        max_chars=DEFAULT_MEMORY_MAX_CHARS,
        max_lines=DEFAULT_MEMORY_MAX_LINES,
        strip_stage_done=cycle_mode,
        keep_tail=True,
    )
    if mem_text and not _is_placeholder_only(mem_text):
        if mem_trunc:
            kb = round(mem_bytes / 1024, 1)
            block = (
                f"Передача смены из `{mem_rel}` (показан свежий хвост — файл {kb} КБ > 4 КБ):\n\n"
                f"[... ранние записи обрезаны ...]\n{mem_text}\n\n"
                f"[ВНИМАНИЕ: `{mem_rel}` разросся ({kb} КБ > 4 КБ). "
                "При следующем обновлении ПЕРЕЗАПИШИ его ЦЕЛИКОМ и компактно (<= 40-50 строк): только текущая смена и следующий шаг; "
                "не храни там лог всех прошлых задач — они уже в `git log` и `TODO.md`.]"
            )
        else:
            block = f"Передача смены из `{mem_rel}`:\n\n{mem_text}"
        parts.append(block)

    # 5. Long-lived errors & gotchas from errors.md (loaded in FULL without truncation)
    err_text, _, err_bytes = read_capped_markdown(
        ws.errors_md,
        max_chars=0,
        max_lines=0,
    )
    if err_text and not _is_placeholder_only(err_text):
        block = f"Ошибки, грабли и ограничения из `{err_rel}`:\n\n{err_text}"
        err_lines = len(err_text.splitlines())
        if err_bytes > DEFAULT_ERRORS_WARN_BYTES or err_lines > DEFAULT_ERRORS_WARN_LINES:
            kb = round(err_bytes / 1024, 1)
            block += (
                f"\n\n[РЕКОМЕНДАЦИЯ: `{err_rel}` уже крупный ({kb} КБ, {err_lines} строк), хотя загружен целиком. "
                f"Держи его маленьким: удаляй устаревшие/исправленные записи, а повторяющиеся и системные ограничения переноси в правила `{claude_rel}`.]"
            )
        parts.append(block)

    # 6. Aider RepoMap
    repo_map = generate_repomap(
        project_root,
        claude_home=claude_home,
        mem_path=ws.memory_md if ws.memory_md.is_file() else None,
        todo_path=ws.todo_md if ws.todo_md.is_file() else None,
        stats_file=stats_file,
    )
    if repo_map:
        parts.append(
            "Актуальная карта репозитория (Aider RepoMap — файлы, классы и сигнатуры; "
            "используй её сразу, не сканируй проект с нуля через find/Glob/Read без необходимости):\n\n"
            f"```text\n{repo_map}\n```"
        )

    # 7. Concise Memory Protocol footer
    if parts or is_safe_project_dir(project_root):
        protocol_lines = [
            "Протокол памяти проекта (`lmclaude`):",
            f"- `{mem_rel}` — **только передача смены**: перезаписывай ЦЕЛИКОМ (<= 40-50 строк: что сделано и как, что недоделано и в каком состоянии, следующий шаг). Не копи историю прошлых задач.",
            f"- `{err_rel}` — **ошибки, грабли и ограничения** (грузится целиком): дописывай коротко (1-2 строки) только реальные баги, падения среды, мёртвые API и хрупкие инварианты. Держи файл маленьким: удаляй неактуальное, а повторяющиеся/системные уроки переноси как правила в `{claude_rel}`.",
            f"- `{todo_rel}` — **план и статусы задач**: отмечай прогресс `[ ]` / `[~]` / `[x]`.",
        ]
        if cycle_mode:
            protocol_lines.append(
                f"Продолжай работу с актуальной открытой задачи / следующего шага. "
                f"После завершения текущего этапа сначала обнови `{todo_rel}` (и при необходимости `{err_rel}`), "
                f"а последним шагом перезапиши `{mem_rel}` и добавь отдельной строкой `STATUS: STAGE_DONE` "
                "(или `STATUS: ALL_DONE`, если вся задача полностью выполнена)."
            )
        parts.append("\n".join(protocol_lines))

    return "\n\n---\n\n".join(parts), ws


def _cli_main() -> int:
    parser = argparse.ArgumentParser(description="lmclaude workspace helper CLI.")
    parser.add_argument("--init", default="", help="Initialize .lmclaude workspace in given project directory")
    parser.add_argument("--is-safe", default="", help="Check if directory is safe for auto-init")
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if args.is_safe:
        safe = is_safe_project_dir(Path(args.is_safe))
        print(json.dumps({"safe": safe}, ensure_ascii=False))
        return 0

    if args.init:
        proj = Path(args.init)
        ws, safe, created = init_workspace_info(proj)
        print(
            json.dumps(
                {
                    "safe": safe,
                    "ws_dir": str(ws.ws_dir),
                    "claude_file": str(ws.claude_md),
                    "todo_file": str(ws.todo_md),
                    "memory_file": str(ws.memory_md),
                    "errors_file": str(ws.errors_md),
                    "created": created,
                },
                ensure_ascii=False,
            )
        )
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
