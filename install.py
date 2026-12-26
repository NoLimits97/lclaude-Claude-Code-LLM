#!/usr/bin/env python3
"""
Interactive installer for lmclaude + lmclaude --cycle (Windows).
Uses Python 3 stdlib only. Does NOT modify your existing ~/.claude/settings.json.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

PKG_DIR = Path(__file__).resolve().parent
SRC_DIR = PKG_DIR / "src"


def detect_existing_mcp_servers(home: Path) -> list[str]:
    names: set[str] = set()
    for path in (home / ".claude.json", home / "settings.json"):
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            mcp = data.get("mcpServers")
            if isinstance(mcp, dict):
                names.update(str(k) for k in mcp.keys())
        except Exception:
            pass
    return sorted(names)


def ensure_user_path(dir_to_add: Path) -> bool:
    if os.name != "nt":
        return False
    import winreg

    target = str(dir_to_add)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment", 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            current, reg_type = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            current, reg_type = "", winreg.REG_EXPAND_SZ

        parts = [p.strip() for p in current.split(";") if p.strip()]
        if any(os.path.normcase(p) == os.path.normcase(target) for p in parts):
            return False

        new_path = ";".join(parts + [target])
        winreg.SetValueEx(key, "Path", 0, reg_type, new_path)

    try:
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 3000, None)
    except Exception:
        pass
    return True


def write_utf8_bom(src: Path, dst: Path) -> None:
    text = src.read_text(encoding="utf-8-sig")
    dst.write_text(text, encoding="utf-8-sig", newline="\r\n")


def write_crlf_ascii(src: Path, dst: Path) -> None:
    text = src.read_text(encoding="utf-8")
    dst.write_text(text, encoding="utf-8", newline="\r\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Установщик lmclaude + lmclaude --cycle")
    parser.add_argument("--defaults", action="store_true", help="Установить с параметрами по умолчанию без вопросов")
    parser.add_argument("--target-home", default=None, help="Альтернативная домашняя папка (для тестирования)")
    parser.add_argument("--no-path", action="store_true", help="Не менять User PATH в реестре")
    args = parser.parse_args()

    home = Path(args.target_home).resolve() if args.target_home else Path.home()
    bin_dir = home / ".local" / "bin"
    profile_dir = home / ".claude-local"
    claude_dir = profile_dir / "lmclaude"
    if any((bin_dir / name).exists() for name in ("lclaude.cmd", "lclaude.ps1", "lclaude_cycle.ps1")):
        print("Сначала запустите uninstall.bat из старого пакета lclaude, затем install.bat из lmclaude.")
        return 1
    if (bin_dir / "lmclaude.ps1").exists() and (profile_dir / "remote" / "qwen-remote.json").exists():
        print("Уже установлен удалённый клиент lmclaude. Используйте отдельный профиль Windows.")
        return 1

    print("============================================================")
    print(" Установщик lmclaude + lmclaude --cycle (Windows)             ")
    print("============================================================")
    print()

    claude_path = shutil.which("claude") or (
        str(bin_dir / "claude.exe") if (bin_dir / "claude.exe").exists() else None
    )
    if claude_path:
        print(f"[OK] Найден Claude Code CLI: {claude_path}")
    else:
        print("[!] Claude Code CLI (claude) не найден в PATH.")
        print("    Установщик продолжит, но для работы lmclaude нужен установленный Claude Code.")

    print(f"[OK] Python: {sys.executable} ({sys.version.split()[0]})")
    print()

    existing: dict[str, Any] = {}
    cfg_path = claude_dir / "lmclaude.json"
    if cfg_path.is_file():
        try:
            existing = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    def_url = str(existing.get("base_url") or "http://127.0.0.1:8080")
    def_model = str(existing.get("model") or "qwen4-35b-a3b")
    def_token = str(existing.get("auth_token") or "basalt")
    def_bat = str(existing.get("server_bat") or "")
    def_mono = bool(existing.get("monochrome", True))

    if args.defaults:
        base_url, model, auth_token, server_bat, monochrome = def_url, def_model, def_token, def_bat, def_mono
    else:
        base_url = (input(f"Base URL локального сервера [{def_url}]: ").strip() or def_url).rstrip("/")
        model = input(f"Имя модели / alias на сервере [{def_model}]: ").strip() or def_model
        auth_token = input(f"Токен авторизации (заглушка для локального сервера) [{def_token}]: ").strip() or def_token
        mono_prompt = "Монохромный интерфейс (NO_COLOR=1)? [Y/n]: " if def_mono else "Монохромный интерфейс (NO_COLOR=1)? [y/N]: "
        mono_ans = input(mono_prompt).strip().lower()
        if not mono_ans:
            monochrome = def_mono
        else:
            monochrome = mono_ans not in ("n", "no", "н", "нет")
        bat_hint = f" [{def_bat}]" if def_bat else " (Enter = пропустить)"
        bat_raw = input(f"Путь к .bat запуска сервера (опционально){bat_hint}: ").strip().strip('"')
        server_bat = bat_raw if bat_raw else def_bat

    bin_dir.mkdir(parents=True, exist_ok=True)
    claude_dir.mkdir(parents=True, exist_ok=True)

    # 1. Save universal lmclaude.json
    cfg = {
        **existing,
        "base_url": base_url,
        "auth_token": auth_token,
        "model": model,
        "python_exe": sys.executable,
        "server_bat": server_bat,
        "monochrome": monochrome,
    }
    cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # 2. Create lmclaude profile settings (never touches ~/.claude/settings.json)
    mcp_names = detect_existing_mcp_servers(profile_dir)
    common_env: dict[str, str] = {
        "ANTHROPIC_BASE_URL": base_url,
        "ANTHROPIC_AUTH_TOKEN": auth_token,
        "CLAUDE_CODE_ATTRIBUTION_HEADER": "0",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "ENABLE_TOOL_SEARCH": "true",
    }
    if monochrome:
        common_env["NO_COLOR"] = "1"

    allow_tools = ["Bash", "Bash(*)", "Read", "Edit", "Write", "Glob", "Grep"]

    local_settings = {
        "env": dict(common_env),
        "model": model,
        "skipDangerousModePermissionPrompt": True,
        "enableAllProjectMcpServers": False,
        "disabledMcpServers": mcp_names,
        "permissions": {
            "defaultMode": "acceptEdits",
            "allow": allow_tools,
        },
    }

    local_mcp_settings = {
        "env": dict(common_env),
        "model": model,
        "skipDangerousModePermissionPrompt": True,
        "enableAllProjectMcpServers": True,
        "permissions": {
            "defaultMode": "acceptEdits",
            "allow": allow_tools,
        },
    }

    (claude_dir / "lmclaude-local.settings.json").write_text(
        json.dumps(local_settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (claude_dir / "lmclaude-local-mcp.settings.json").write_text(
        json.dumps(local_mcp_settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    # 3. Copy runtime files + vendored RepoMap (Aider-based, Apache-2.0)
    shutil.copy2(SRC_DIR / "context_builder.py", claude_dir / "context_builder.py")
    shutil.copy2(SRC_DIR / "session_hook.py", claude_dir / "session_hook.py")
    shutil.copy2(SRC_DIR / "cycle_hook.py", claude_dir / "cycle_hook.py")
    shutil.copy2(SRC_DIR / "cycle_system_prompt.md", claude_dir / "cycle_system_prompt.md")
    write_utf8_bom(SRC_DIR / "lmclaude_init.ps1", claude_dir / "lmclaude_init.ps1")
    repomap_src = SRC_DIR / "repomap"
    repomap_dst = claude_dir / "lmclaude_repomap"
    if repomap_src.is_dir():
        if repomap_dst.exists():
            # Preserve optional .venv if user already installed Tree-sitter deps there
            for item in repomap_dst.iterdir():
                if item.name == ".venv":
                    continue
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()
        repomap_dst.mkdir(parents=True, exist_ok=True)
        for item in repomap_src.iterdir():
            dst_item = repomap_dst / item.name
            if item.is_dir():
                shutil.copytree(item, dst_item, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dst_item)
    write_utf8_bom(SRC_DIR / "lmclaude.ps1", bin_dir / "lmclaude.ps1")
    write_utf8_bom(SRC_DIR / "lmclaude_cycle.ps1", bin_dir / "lmclaude_cycle.ps1")
    write_crlf_ascii(SRC_DIR / "lmclaude.cmd", bin_dir / "lmclaude.cmd")

    path_added = False if args.no_path else ensure_user_path(bin_dir)

    print()
    print("============================================================")
    print(" Установка lmclaude завершена!                               ")
    print("============================================================")
    print(f" Команды установлены в: {bin_dir}")
    print(f" Профили и хуки в:      {claude_dir}")
    print(f" Aider RepoMap в:       {claude_dir / 'lmclaude_repomap'}")
    print(f" Сервер / модель:       {base_url} / {model}")
    print(f" Монохром (NO_COLOR):   {'ВКЛ' if monochrome else 'ВЫКЛ'}")
    if mcp_names:
        print(f" Отключённые MCP в [2]: {', '.join(mcp_names)}")
    if path_added:
        print(f" Добавлено в PATH:      {bin_dir} (откройте новое окно терминала)")
    print()
    print(" Опционально — полный Tree-sitter + PageRank для RepoMap (иначе работает встроенный stdlib-режим):")
    print(f"   uv venv \"{claude_dir / 'lmclaude_repomap' / '.venv'}\"")
    print(f"   uv pip install --python \"{claude_dir / 'lmclaude_repomap' / '.venv' / 'Scripts' / 'python.exe'}\" -r \"{claude_dir / 'lmclaude_repomap' / 'requirements-repomap.txt'}\"")
    print()
    print(" Команды (в любом новом окне терминала):")
    print("   lmclaude          — выбор профиля ([1] обычный / [2] локальный / [3] конструктор)")
    print("   lmclaude -l       — локальный профиль (.lmclaude/ память + RepoMap + 6 инструментов)")
    print("   lmclaude --cycle  — автономный многоцикловый режим в текущей папке (.lmclaude/ + RepoMap)")
    print("============================================================")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
