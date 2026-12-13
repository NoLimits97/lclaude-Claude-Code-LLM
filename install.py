#!/usr/bin/env python3
"""
Interactive installer for lclaude + lclaude --cycle (Windows).

A step-by-step "Yes/No" wizard (Enter = accept the default) that:
  * detects the GPU and proposes a matching Basalt engine (Ada / Blackwell / Ampere);
  * offers a transparent cycle preset ([6] custom = configure context / KV /
    reasoning / timer / ctx-left by hand) and a model pack from the built-in
    catalog (or a custom local file / custom Hugging Face link);
  * can download and unpack basalt.exe automatically (or skip / point to an existing one);
  * generates start_basalt.bat wired to the chosen engine, model and preset;
  * writes ~/.claude/lclaude.json (NEVER touches ~/.claude/settings.json).

Flags: --non-interactive / --defaults, --install-dir, --preset, --model, --engine,
--skip-download, --basalt-exe, --yes, --skip-claude-install, --install-claude,
plus legacy --target-home / --no-path.
Python 3.10+, stdlib only.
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
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import basalt_setup as bs  # noqa: E402
import model_presets as mp  # noqa: E402

NEGATIVE_ANSWERS = ("n", "no", "н", "нет", "y-", "не")


# --------------------------------------------------------------------------
# Small I/O helpers (keep main() testable)
# --------------------------------------------------------------------------


def ask_yes_no(prompt: str, default: bool = True) -> bool:
    """Yes/No question. Enter = accept `default`."""
    hint = "[Y/n]" if default else "[y/N]"
    try:
        ans = input(f"{prompt} {hint}: ").strip().lower()
    except EOFError:
        return default
    if not ans:
        return default
    if ans in NEGATIVE_ANSWERS:
        return False
    return ans in ("y", "yes", "д", "да") or not any(ans.startswith(x) for x in NEGATIVE_ANSWERS)


def ask_text(prompt: str, default: str = "") -> str:
    hint = f" [{default}]" if default else ""
    try:
        ans = input(f"{prompt}{hint}: ").strip()
    except EOFError:
        return default
    return ans or default


def ask_number(prompt: str, default: int, count: int) -> int:
    """Numbered menu choice; Enter = default (1-based)."""
    try:
        ans = input(f"{prompt} [1-{count}, Enter={default}]: ").strip()
    except EOFError:
        return default
    if not ans:
        return default
    try:
        n = int(ans)
    except ValueError:
        return default
    return n if 1 <= n <= count else default


def ask_int(prompt: str, default: int) -> int:
    """Integer question; Enter = default, garbage input = default."""
    try:
        ans = input(f"{prompt} [{default}]: ").strip()
    except EOFError:
        return default
    if not ans:
        return default
    try:
        return int(ans)
    except ValueError:
        return default


def ask_custom_preset(cur: dict[str, Any]) -> dict[str, Any]:
    """Configure the `[6] custom` preset manually (Enter = keep the shown default).

    Asks: context_size, kv_cache, reasoning_effort, reasoning_budget, minutes,
    ctx_left (0 = auto/safe). Returns a normalized custom preset dict ready for
    lclaude.json (`preset: "custom"`, `custom_preset: {...}`).
    """
    print("\nСвой пресет — ручная настройка (Enter = оставить значение в скобках):")
    context = ask_int("Контекст, токенов", int(cur.get("context") or 65536))
    kv = ask_text("KV-кэш (k8v4 / k4v8 и т.п.)", str(cur.get("kv_cache") or "k8v4"))
    effort = ask_text("Ризонинг (low / medium / high)", str(cur.get("reasoning_effort") or "low"))
    budget = ask_int("Бюджет ризонинга, токенов", int(cur.get("reasoning_budget") or 2500))
    minutes = ask_int("Время на цикл, минут", int(cur.get("minutes") or 30))
    ctx_left = ask_int("ctx-left, токенов (0 = авто/безопасно)", int(cur.get("ctx_left") or 0))
    merged = {k: cur.get(k) for k in mp.CUSTOM_PRESET_FIELDS}
    merged.update(
        context=context,
        kv_cache=kv,
        reasoning_effort=effort,
        reasoning_budget=budget,
        minutes=minutes,
        ctx_left=ctx_left or None,  # 0 -> auto (safe compute_ctx_left rule)
    )
    return mp.make_custom_preset(None, **merged)


# --------------------------------------------------------------------------
# Existing helpers (unchanged behaviour, kept for backward compatibility)
# --------------------------------------------------------------------------


def detect_existing_mcp_servers(home: Path) -> list[str]:
    names: set[str] = set()
    for path in (home / ".claude.json", home / ".claude" / "settings.json"):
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


# --------------------------------------------------------------------------
# Engine / model / preset selection
# --------------------------------------------------------------------------


def default_basalt_dir(home: Path, engine_id: str) -> Path:
    lad = os.environ.get("LOCALAPPDATA")
    if lad:
        return Path(lad) / "lclaude" / "basalt" / engine_id
    return home / ".claude" / "basalt" / engine_id


def choose_engine(gpu: dict[str, Any] | None, interactive: bool, cli_engine: str | None) -> str:
    rec = cli_engine or mp.recommend_basalt_engine(gpu.get("compute_cap") if gpu else None)
    if rec not in mp.BASALT_ENGINES:
        print(f"[!] Неизвестный движок '{rec}' — использую {mp.DEFAULT_ENGINE}.")
        rec = mp.DEFAULT_ENGINE
    if not interactive:
        return rec
    engine = mp.BASALT_ENGINES[rec]
    if ask_yes_no(f"Использовать движок {engine['name']} ({engine['gpu']})?", True):
        return rec
    ids = list(mp.BASALT_ENGINES)
    print("\nДоступные движки Basalt:")
    for i, eid in enumerate(ids, 1):
        e = mp.BASALT_ENGINES[eid]
        print(f"  [{i}] {e['name']:<20} {e['gpu']}")
    choice = ask_number("Выберите движок", ids.index(rec) + 1 if rec in ids else 1, len(ids))
    return ids[choice - 1]


def choose_preset(
    vram_mb: int | None,
    interactive: bool,
    cli_preset: str | None,
    existing_custom: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Pick a cycle preset. Returns (preset_name, custom_preset dict | None).

    `custom` (menu item [6]) is configured manually via ask_custom_preset();
    its defaults come from the VRAM-recommended preset (or the previously
    saved custom_preset). Non-interactive runs build it without questions.
    """
    rec = cli_preset or mp.recommend_preset(vram_mb)
    if not mp.is_valid_preset(rec):
        print(f"[!] Неизвестный пресет '{rec}' — использую {mp.DEFAULT_PRESET}.")
        rec = mp.DEFAULT_PRESET
    recommended = mp.recommend_preset(vram_mb)

    def _build_custom() -> tuple[str, dict[str, Any]]:
        if isinstance(existing_custom, dict) and existing_custom:
            cur = mp.make_custom_preset(None, **existing_custom)
        else:
            cur = mp.make_custom_preset(recommended)
        if interactive:
            cur = ask_custom_preset(cur)
        return mp.CUSTOM_PRESET_NAME, cur

    if rec == mp.CUSTOM_PRESET_NAME:
        return _build_custom()
    if not interactive:
        return rec, None
    p = mp.PRESETS[rec]
    if ask_yes_no(
        f"Пресет {p.name}: контекст {p.context}, ризонинг {p.reasoning_effort}/{p.reasoning_budget}, "
        f"{p.minutes} мин/цикл. Подходит?",
        True,
    ):
        return rec, None
    names = list(mp.PRESETS)
    print("\nДоступные пресеты:")
    for i, name in enumerate(names, 1):
        pr = mp.PRESETS[name]
        print(f"  [{i}] {pr.name:<17} ctx={pr.context:<7} effort={pr.reasoning_effort}/{pr.reasoning_budget} {pr.description}")
    print(f"  [{len(names) + 1}] custom — Свой пресет (настроить контекст, KV, ризонинг, таймер и ctx-left вручную)")
    choice = ask_number("Выберите пресет", names.index(rec) + 1, len(names) + 1)
    if choice <= len(names):
        return names[choice - 1], None
    return _build_custom()


def choose_model(
    vram_mb: int | None,
    interactive: bool,
    cli_model: str | None,
    skip_download: bool,
) -> dict[str, Any]:
    """Return a model choice dict:
    {"kind": "catalog"|"local"|"url"|"skip", "id", "model_id", "path", "url", "name"}
    """
    rec_id = cli_model or mp.recommend_model(vram_mb)
    if rec_id not in mp.MODEL_CATALOG:
        print(f"[!] Неизвестная модель '{rec_id}' — использую {mp.DEFAULT_MODEL_ID}.")
        rec_id = mp.DEFAULT_MODEL_ID

    if not interactive:
        entry = mp.MODEL_CATALOG[rec_id]
        return {
            "kind": "catalog",
            "id": entry["id"],
            "model_id": entry["model_id"],
            "path": "",
            "url": "",
            "name": entry["model_id"],
        }

    ids = list(mp.MODEL_CATALOG)
    print("\nКаталог моделей (.basalt-паки с Hugging Face):")
    for i, mid in enumerate(ids, 1):
        m = mp.MODEL_CATALOG[mid]
        print(f"  [{i}] {mid:<18} {m['size']:>10}  {m['description']}")
    n_cat = len(ids)
    print(f"  [{n_cat + 1}] Свой локальный файл (.basalt / .gguf)")
    print(f"  [{n_cat + 2}] Своя ссылка или repo_id/filename с Hugging Face")
    print(f"  [{n_cat + 3}] Пропустить (сервер уже настроен)")

    choice = ask_number("Выберите модель", ids.index(rec_id) + 1, n_cat + 3)
    if choice <= n_cat:
        mid = ids[choice - 1]
        entry = mp.MODEL_CATALOG[mid]
        return {
            "kind": "catalog",
            "id": entry["id"],
            "model_id": entry["model_id"],
            "path": "",
            "url": "",
            "name": entry["model_id"],
        }
    if choice == n_cat + 1:
        path = ask_text("Путь к локальному файлу модели", "")
        if not path:
            return {"kind": "skip", "id": "", "model_id": "", "path": "", "url": "", "name": ""}
        return {
            "kind": "local",
            "id": "",
            "model_id": "",
            "path": path,
            "url": "",
            "name": Path(path).name,
        }
    if choice == n_cat + 2:
        ref = ask_text("Ссылка Hugging Face или repo_id/filename", "")
        if not ref:
            return {"kind": "skip", "id": "", "model_id": "", "path": "", "url": "", "name": ""}
        url, err = bs.resolve_model_url(ref)
        if err:
            print(f"[!] {err} — модель пропущена.")
            return {"kind": "skip", "id": "", "model_id": "", "path": "", "url": "", "name": ""}
        return {"kind": "url", "id": "", "model_id": "", "path": "", "url": url, "name": url.rstrip("/").split("/")[-1]}
    return {"kind": "skip", "id": "", "model_id": "", "path": "", "url": "", "name": ""}


def ensure_claude_code_cli(
    interactive: bool,
    skip_download: bool,
    skip_claude_install: bool,
    cli_install: str | None,
) -> str | None:
    """Locate claude.exe; optionally install the Claude Code CLI automatically.

    Returns the path to claude.exe (or None). Installation rules:
      * already installed -> just report it;
      * --skip-claude-install -> never install;
      * --install-claude native|winget -> explicit request, install without asking
        (works in --non-interactive / --skip-download mode too);
      * interactive wizard (and no --skip-download) -> ask [Y/n] + method menu
        [1] official install.ps1 / [2] winget / [3] skip;
      * otherwise (non-interactive, or --skip-download without an explicit
        request) -> do NOT install, print the manual-install instructions.
    """
    claude_exe = bs.find_claude_exe()
    if claude_exe:
        print(f"[OK] Claude Code CLI: {claude_exe}")
        return claude_exe

    if skip_claude_install:
        print("[i] Claude Code CLI не найден — автоустановка пропущена (--skip-claude-install).")
        return None

    if cli_install in ("native", "winget"):
        method: str | None = cli_install
    elif interactive and not skip_download:
        if not ask_yes_no("Claude Code CLI (claude) не найден. Установить его автоматически?", True):
            print(f"[i] Пропущено. {bs.CLAUDE_MANUAL_INSTRUCTIONS}")
            return None
        print("\n  [1] Официальный установщик (PowerShell, без Node.js и прав администратора) [рекомендуется]")
        print(f"  [2] winget install {bs.CLAUDE_WINGET_ID}")
        print("  [3] Пропустить")
        pick = ask_number("Способ установки Claude Code CLI", 1, 3)
        method = {1: "native", 2: "winget"}.get(pick)
    else:
        print("[!] Claude Code CLI не найден — установка не выполнялась "
              "(явный запрос: --install-claude native|winget).")
        print(bs.CLAUDE_MANUAL_INSTRUCTIONS)
        return None

    print(f"[*] Установка Claude Code CLI ({method}) ...")
    res = bs.install_claude_code_cli(method)
    if res.get("ok"):
        claude_exe = res.get("exe")
        print(f"[OK] Claude Code CLI: {claude_exe}")
        return claude_exe
    print(f"[!] Не удалось установить Claude Code CLI:\n{res.get('error')}\n{res.get('instructions')}")
    return None


def download_model_if_needed(
    model_choice: dict[str, Any],
    models_dir: Path,
    interactive: bool,
    skip_download: bool,
) -> dict[str, Any]:
    """Download a catalog/url model pack when possible. Mutates model_choice['path']."""
    if model_choice["kind"] == "local":
        return model_choice
    if model_choice["kind"] == "skip":
        return model_choice
    if skip_download:
        if interactive:
            print("[i] Пропущена загрузка модели (--skip-download): укажите путь позже в конфиге.")
        return model_choice
    if model_choice["kind"] == "catalog" and interactive:
        if not ask_yes_no("Скачать выбранный .basalt-пак сейчас?", True):
            return model_choice
    ref = model_choice["id"] or model_choice["url"]
    res = bs.download_model_pack(ref, models_dir)
    if res.get("ok"):
        model_choice["path"] = res["path"]
        print(f"[OK] Модель скачана: {res['path']}")
    else:
        print(f"[!] Не удалось скачать модель: {res.get('error')}")
    return model_choice


# --------------------------------------------------------------------------
# Main wizard
# --------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Установщик lclaude + lclaude --cycle (мастер Да/Нет)")
    parser.add_argument("--non-interactive", action="store_true", help="без вопросов: только дефолты и флаги")
    parser.add_argument("--defaults", action="store_true", help="то же, что --non-interactive (старый флаг)")
    parser.add_argument("--yes", action="store_true", help="в интерактиве отвечать Y на все вопросы")
    parser.add_argument("--install-dir", default=None, help="альтернативный корень установки (замена %USERPROFILE%)")
    parser.add_argument("--target-home", default=None, help="(legacy) альтернативная домашняя папка")
    parser.add_argument("--no-path", action="store_true", help="не менять User PATH в реестре")
    parser.add_argument("--preset", default=None,
                        help="имя пресета: low_vram / coding_fast / coding_balanced / deep_debug / max_context / custom (свой)")
    parser.add_argument("--model", default=None, help="id модели из каталога (см. --list в model_presets.py)")
    parser.add_argument("--engine", default=None, help="движок Basalt: basalt-ada / basalt-blackwell / basalt-ampere")
    parser.add_argument("--basalt-exe", default=None, help="путь к существующему basalt.exe")
    parser.add_argument("--skip-download", action="store_true", help="не скачивать движок и модели")
    parser.add_argument("--skip-claude-install", action="store_true",
                        help="не устанавливать Claude Code CLI автоматически")
    parser.add_argument("--install-claude", default=None, choices=["native", "winget"],
                        help="явно установить Claude Code CLI (native = install.ps1, либо winget)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)

    interactive = not (args.non_interactive or args.defaults or args.yes)
    if args.yes:
        interactive = False

    root = Path(args.install_dir or args.target_home or Path.home()).resolve()
    bin_dir = root / ".local" / "bin"
    claude_dir = root / ".claude"
    models_dir = claude_dir / "models"

    print("============================================================")
    print(" Установщик lclaude + lclaude --cycle (Windows)             ")
    print("============================================================")
    print()

    # ---- existing config (soft load, never fails) ----
    cfg_path = claude_dir / "lclaude.json"
    existing = mp.load_config(cfg_path)

    # ---- GPU detection ----
    gpu = mp.detect_gpu()
    vram = gpu.get("vram_mb") if gpu else None
    if gpu:
        print(f"[OK] GPU: {gpu.get('name')} — {vram} MB VRAM, compute_cap {gpu.get('compute_cap')}")
    else:
        print("[!] NVIDIA GPU не обнаружен (nvidia-smi недоступен) — безопасные дефолты.")
    print(f"[OK] Python: {sys.executable} ({sys.version.split()[0]})")

    # ---- Claude Code CLI (optional auto-install) ----
    ensure_claude_code_cli(
        interactive=interactive,
        skip_download=args.skip_download,
        skip_claude_install=args.skip_claude_install,
        cli_install=args.install_claude,
    )
    print()

    # ---- engine ----
    engine_id = choose_engine(gpu, interactive, args.engine)
    engine = mp.BASALT_ENGINES[engine_id]
    print(f"[OK] Движок Basalt: {engine['name']} ({engine['repo']})")

    # ---- preset ----
    cli_preset = args.preset or existing.get("preset")
    if not cli_preset and vram is None:
        # GPU unknown (no nvidia-smi): use the transparent default preset
        # instead of the conservative low-VRAM guess.
        cli_preset = mp.DEFAULT_PRESET
    existing_custom = existing.get("custom_preset")
    if not isinstance(existing_custom, dict):
        existing_custom = None
    preset_name, custom_preset = choose_preset(vram, interactive, cli_preset, existing_custom)
    if preset_name == mp.CUSTOM_PRESET_NAME and custom_preset:
        print(f"[OK] Пресет: custom (контекст {custom_preset['context']}, {custom_preset['minutes']} мин/цикл)")
    else:
        preset = mp.PRESETS.get(preset_name) or mp.PRESETS[mp.DEFAULT_PRESET]
        preset_name = preset.name
        print(f"[OK] Пресет: {preset_name} (контекст {preset.context}, {preset.minutes} мин/цикл)")

    # ---- model choice + download ----
    model_choice = choose_model(vram, interactive, args.model, args.skip_download)
    model_choice = download_model_if_needed(model_choice, models_dir, interactive, args.skip_download)

    # ---- basalt.exe ----
    basalt_exe = bs.find_basalt_exe(args.basalt_exe or existing.get("basalt_exe"))
    if not basalt_exe and not args.skip_download:
        if interactive:
            if ask_yes_no(f"basalt.exe не найден. Скачать и распаковать {engine['name']} автоматически?", True):
                dest = default_basalt_dir(root, engine_id)
                print(f"[*] Загрузка {engine['releases_api']} ...")
                res = bs.download_basalt_release(engine_id, dest)
                if res.get("ok"):
                    basalt_exe = res["exe"]
                    print(f"[OK] basalt.exe: {basalt_exe}")
                else:
                    print(f"[!] Не удалось скачать движок:\n{res.get('error')}")
            else:
                path = ask_text("Путь к существующему basalt.exe (Enter = пропустить)", "")
                if path:
                    basalt_exe = bs.find_basalt_exe(path) or (path if Path(path).is_file() else None)
        elif args.basalt_exe:
            basalt_exe = bs.find_basalt_exe(args.basalt_exe)
    if basalt_exe:
        print(f"[OK] basalt.exe: {basalt_exe}")
    else:
        print("[!] basalt.exe не найден — start_basalt.bat не генерируется.")

    # ---- start_basalt.bat ----
    server_bat = str(existing.get("server_bat") or "")
    model_path = model_choice.get("path") or str(existing.get("model_path") or "")
    if basalt_exe and model_path:
        if interactive:
            want_bat = ask_yes_no("Сгенерировать start_basalt.bat с активным пресетом?", True)
        else:
            want_bat = True
        if want_bat:
            bat_path = write_bat_for(basalt_exe, model_path, preset_name, engine_id, root, custom_preset)
            server_bat = str(bat_path)
            print(f"[OK] Создан {bat_path}")

    # ---- server settings ----
    def_url = str(existing.get("base_url") or "http://127.0.0.1:8080")
    def_model = str(existing.get("model") or (model_choice.get("name") or "qwen4-35b-a3b"))
    def_token = str(existing.get("auth_token") or "basalt")
    def_mono = bool(existing.get("monochrome", True))

    if interactive:
        base_url = ask_text("Base URL локального сервера", def_url).rstrip("/")
        model_name = ask_text("Имя модели / alias на сервере", def_model)
        auth_token = ask_text("Токен авторизации", def_token)
        monochrome = ask_yes_no("Монохромный интерфейс (NO_COLOR=1)?", def_mono)
    else:
        base_url = def_url.rstrip("/")
        model_name = def_model
        auth_token = def_token
        monochrome = def_mono

    # ---- effective settings & config ----
    cli_overrides = {"preset": preset_name, "engine": engine_id}
    if model_choice.get("id"):
        cli_overrides["model_id"] = model_choice["id"]
    if model_name:
        cli_overrides["model"] = model_name
    resolve_cfg = dict(existing)
    if preset_name == mp.CUSTOM_PRESET_NAME and custom_preset:
        # freshly configured custom preset wins over any stale one in config
        resolve_cfg["custom_preset"] = custom_preset
    eff = mp.resolve_effective_settings(resolve_cfg, preset_override=preset_name, cli_overrides=cli_overrides)
    if model_path:
        eff["model_path"] = model_path
    if server_bat:
        eff["server_bat"] = server_bat
    if basalt_exe:
        eff["basalt_exe"] = str(basalt_exe)

    cfg: dict[str, Any] = {
        "version": 2,
        "base_url": eff["base_url"],
        "auth_token": eff["auth_token"],
        "model": eff["model"],
        "model_id": eff.get("model_id") or "",
        "model_path": model_path,
        "preset": eff["preset"],
        "engine": eff["engine"],
        "basalt_exe": str(basalt_exe) if basalt_exe else str(existing.get("basalt_exe") or ""),
        "server_bat": server_bat,
        "python_exe": sys.executable,
        "monochrome": monochrome,
        "context": eff["context"],
        "kv_cache": eff["kv_cache"],
        "reasoning_effort": eff["reasoning_effort"],
        "reasoning_budget": eff["reasoning_budget"],
        "minutes": eff["minutes"],
        "warn_before": eff["warn_before"],
        "ctx_left": eff["ctx_left"],
        "no_commit": bool(existing.get("no_commit", False)),
    }
    if model_choice["kind"] in ("local", "url"):
        cfg["custom_model"] = {"name": model_choice.get("name") or "", "path": model_path}
        if model_choice.get("url"):
            cfg["custom_model"]["hf_url"] = model_choice["url"]
    if preset_name == mp.CUSTOM_PRESET_NAME:
        # [6] custom: keep the user-tuned parameters so lclaude / lclaude --cycle
        # and start_basalt.bat pick them up on every run
        cfg["custom_preset"] = eff.get("custom_preset") or custom_preset

    # ---- write files ----
    bin_dir.mkdir(parents=True, exist_ok=True)
    claude_dir.mkdir(parents=True, exist_ok=True)

    mp.save_config(cfg_path, cfg)

    mcp_names = detect_existing_mcp_servers(root)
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
        "model": model_name,
        "skipDangerousModePermissionPrompt": True,
        "enableAllProjectMcpServers": False,
        "disabledMcpServers": mcp_names,
        "permissions": {"defaultMode": "acceptEdits", "allow": allow_tools},
    }
    local_mcp_settings = {
        "env": dict(common_env),
        "model": model_name,
        "skipDangerousModePermissionPrompt": True,
        "enableAllProjectMcpServers": True,
        "permissions": {"defaultMode": "acceptEdits", "allow": allow_tools},
    }
    (claude_dir / "lclaude-local.settings.json").write_text(
        json.dumps(local_settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (claude_dir / "lclaude-local-mcp.settings.json").write_text(
        json.dumps(local_mcp_settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    # runtime files (hooks + presets modules + commands)
    shutil.copy2(SRC_DIR / "cycle_hook.py", claude_dir / "cycle_hook.py")
    shutil.copy2(SRC_DIR / "cycle_system_prompt.md", claude_dir / "cycle_system_prompt.md")
    shutil.copy2(SRC_DIR / "model_presets.py", claude_dir / "model_presets.py")
    shutil.copy2(SRC_DIR / "basalt_setup.py", claude_dir / "basalt_setup.py")
    shutil.copy2(SRC_DIR / "model_presets.py", bin_dir / "model_presets.py")
    shutil.copy2(SRC_DIR / "basalt_setup.py", bin_dir / "basalt_setup.py")
    write_utf8_bom(SRC_DIR / "lclaude.ps1", bin_dir / "lclaude.ps1")
    write_utf8_bom(SRC_DIR / "lclaude_cycle.ps1", bin_dir / "lclaude_cycle.ps1")
    write_crlf_ascii(SRC_DIR / "lclaude.cmd", bin_dir / "lclaude.cmd")

    path_added = False if (args.no_path or not interactive) else ensure_user_path(bin_dir)

    print()
    print("============================================================")
    print(" Установка lclaude завершена!                               ")
    print("============================================================")
    print(f" Команды установлены в: {bin_dir}")
    print(f" Профили и хуки в:      {claude_dir}")
    print(f" Пресет / движок:       {preset_name} / {engine_id}")
    print(f" Сервер / модель:       {base_url} / {model_name}")
    print(f" Контекст / ctx-left:   {eff['context']} / {eff['ctx_left']}")
    print(f" Монохром (NO_COLOR):   {'ВКЛ' if monochrome else 'ВЫКЛ'}")
    if server_bat:
        print(f" start_basalt.bat:      {server_bat}")
    if mcp_names:
        print(f" Отключённые MCP в [2]: {', '.join(mcp_names)}")
    if path_added:
        print(f" Добавлено в PATH:      {bin_dir} (откройте новое окно терминала)")
    print()
    print(" Команды (в любом новом окне терминала):")
    print("   lclaude          — выбор профиля ([1] обычный / [2] локальный / [3] конструктор)")
    print("   lclaude -l       — сразу локальный профиль (6 инструментов, acceptEdits, MCP выкл.)")
    print("   lclaude --cycle  — автономный многоцикловый режим в текущей папке")
    print("============================================================")
    return 0


def write_bat_for(
    basalt_exe: str,
    model_path: str,
    preset_name: str,
    engine_id: str,
    root: Path,
    custom_preset: dict[str, Any] | None = None,
) -> Path:
    """Generate start_basalt.bat for the active preset (built-in or [6] custom)."""
    if preset_name == mp.CUSTOM_PRESET_NAME and isinstance(custom_preset, dict):
        context = custom_preset.get("context")
        kv_cache = custom_preset.get("kv_cache")
        effort = custom_preset.get("reasoning_effort")
        budget = custom_preset.get("reasoning_budget")
    else:
        preset = mp.PRESETS.get(preset_name) or mp.PRESETS[mp.DEFAULT_PRESET]
        context = preset.context
        kv_cache = preset.kv_cache
        effort = preset.reasoning_effort
        budget = preset.reasoning_budget
    settings = {
        "context": context,
        "kv_cache": kv_cache,
        "reasoning_effort": effort,
        "reasoning_budget": budget,
    }
    return bs.write_start_basalt_bat(root / ".claude" / "start_basalt.bat", basalt_exe=basalt_exe, model_path=model_path, settings=settings)


if __name__ == "__main__":
    raise SystemExit(main())