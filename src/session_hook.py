#!/usr/bin/env python3
"""
SessionStart hook for interactive `lmclaude` (v1.3).

Uses shared `context_builder.py` to inject:
  - `.lmclaude/CLAUDE.md` (when present in `.lmclaude/`)
  - Recent `git log -n 8 --oneline` (when in a git repo)
  - Open/in-progress tasks from `TODO.md` (+ done/total progress)
  - Shift handoff from `memory.md` (capped <= 4 KB, keeping freshest tail)
  - Errors/gotchas from `errors.md` (loaded in full)
  - Aider RepoMap (Tree-sitter + PageRank or built-in stdlib fallback)

No timers and no cycle wrap-up guards in interactive mode.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from context_builder import build_session_context  # noqa: E402


CLAUDE_HOME = Path(os.environ.get("LMCLAUDE_HOME") or _SCRIPT_DIR)
REPOMAP_STATS = os.environ.get("LMCLAUDE_REPOMAP_STATS", "").strip() or str(
    CLAUDE_HOME / "lmclaude_repomap" / "repomap_stats.jsonl"
)


def _project_root(payload: dict[str, Any]) -> Path:
    env_proj = os.environ.get("LMCLAUDE_PROJECT_DIR", "").strip()
    if env_proj:
        return Path(env_proj)
    cwd = payload.get("cwd")
    if cwd:
        return Path(cwd)
    return Path.cwd()


def main() -> int:
    raw = sys.stdin.read().lstrip("\ufeff").strip()
    try:
        payload = json.loads(raw) if raw else {}
    except Exception:
        payload = {}

    event = str(payload.get("hook_event_name") or "")
    if event != "SessionStart":
        return 0

    proj_root = _project_root(payload)
    context, _ = build_session_context(
        proj_root,
        claude_home=CLAUDE_HOME,
        cycle_mode=False,
        stats_file=REPOMAP_STATS,
    )
    if not context:
        return 0

    out = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": context,
        }
    }
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
