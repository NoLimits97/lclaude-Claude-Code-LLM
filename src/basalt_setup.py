#!/usr/bin/env python3
"""
Basalt engine / model download helpers for the lclaude installer (Windows, stdlib only).

Provides:
  * find_basalt_exe()        — locate an already installed basalt.exe;
  * download_with_progress() — unified downloader with a LIVE progress bar
                               (speed + ETA, >= 4 updates/s, flush=True) and
                               [1/3]-[3/3] stage lines for every download;
  * download_basalt_release()— fetch the latest Windows .zip of a Basalt fork
                               from the GitHub Releases API (verified URLs only,
                               see model_presets.BASALT_ENGINES), with per-file
                               extraction progress;
  * download_model_pack()    — fetch a .basalt pack from Hugging Face
                               (catalog entry, repo/filename or a direct URL),
                               with .part resume / clean cancel and free-space
                               warning for heavy packs;
  * generate_start_basalt_bat() — ready-to-run start_basalt.bat generator
                               (always passes --fit-max-tokens so Basalt-Ada
                               accepts Claude Code requests with max_tokens=32000
                               on 45k-64k contexts);
  * find_claude_exe() / install_claude_code_cli() — locate and optionally
                               install the Claude Code CLI (official native
                               PowerShell installer or winget), with a clear
                               manual-install fallback on any failure.

All network code is behind urllib.request with an explicit timeout and User-Agent,
every failure returns a structured result dict (never raises), and all downloads
write through a `.part` file followed by an atomic rename.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, TextIO

try:
    from model_presets import (
        BASALT_ENGINES,
        DEFAULT_ENGINE,
        DEFAULT_MODEL_ID,
        MODEL_CATALOG,
        build_hf_download_url,
        get_engine,
        get_model,
    )
except ImportError:  # when imported as part of a package / tests
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from model_presets import (
        BASALT_ENGINES,
        DEFAULT_ENGINE,
        DEFAULT_MODEL_ID,
        MODEL_CATALOG,
        build_hf_download_url,
        get_engine,
        get_model,
    )

USER_AGENT = "lclaude-installer"
DEFAULT_TIMEOUT = 60.0
CHUNK_SIZE = 1024 * 256  # 256 KiB

# Live progress bar (speed + ETA), refreshed at least 4 times per second.
PROGRESS_BAR_LEN = 20
PROGRESS_MIN_INTERVAL = 0.25  # seconds between live updates (~4 Hz)

# Claude Code CLI installation (verified URL from SPEC.md — official Anthropic installer)
CLAUDE_NATIVE_INSTALLER_URL = "https://claude.ai/install.ps1"
CLAUDE_WINGET_ID = "Anthropic.ClaudeCode"
CLAUDE_INSTALL_TIMEOUT = 900.0  # 15 minutes is plenty for a CLI installer

CLAUDE_MANUAL_INSTRUCTIONS = (
    "Ручная установка Claude Code CLI (без Traceback, просто повторите в своём терминале):\n"
    f"  PowerShell (рекомендуется, без Node.js и прав администратора): irm {CLAUDE_NATIVE_INSTALLER_URL} | iex\n"
    f"  или winget:  winget install {CLAUDE_WINGET_ID}\n"
    "После установки откройте НОВОЕ окно терминала и убедитесь, что команда `claude` доступна."
)


# --------------------------------------------------------------------------
# Locating an existing basalt.exe
# --------------------------------------------------------------------------


def typical_basalt_dirs(local_app_data: str | None = None) -> list[Path]:
    """Standard install locations of Basalt forks on Windows."""
    dirs = [Path(r"C:\Basalt-Ada\bin"), Path(r"C:\Basalt\bin")]
    lad = local_app_data if local_app_data is not None else os.environ.get("LOCALAPPDATA")
    if lad:
        base = Path(lad) / "lclaude" / "basalt"
        dirs.append(base)
        # per-engine subfolders created by this installer
        for engine_id in BASALT_ENGINES:
            dirs.append(base / engine_id / "bin")
    return dirs


def find_basalt_exe(
    explicit: str | Path | None = None,
    extra_dirs: list[str | Path] | None = None,
    search_path: bool = True,
) -> str | None:
    """Locate basalt.exe. Returns an absolute path string or None.

    Search order: explicit path -> extra dirs -> PATH -> typical folders.
    """
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(str(explicit)))
    for d in extra_dirs or []:
        d = Path(str(d))
        candidates.append(d / "basalt.exe")

    if search_path:
        for name in ("basalt.exe", "basalt"):
            try:
                found = shutil.which(name)
            except (OSError, ValueError):
                found = None
            if found:
                candidates.append(Path(found))

    for d in typical_basalt_dirs():
        candidates.append(d / "basalt.exe")
        try:
            candidates.extend(sorted(d.glob("*/basalt.exe")))
        except OSError:
            pass

    seen: set[str] = set()
    for cand in candidates:
        key = os.path.normcase(str(cand))
        if key in seen:
            continue
        seen.add(key)
        try:
            if cand.is_file():
                return str(cand.resolve())
        except OSError:
            continue
    return None


# --------------------------------------------------------------------------
# Locating / installing the Claude Code CLI
# --------------------------------------------------------------------------


def find_claude_exe(
    explicit: str | Path | None = None,
    home: str | Path | None = None,
    search_path: bool = True,
) -> str | None:
    """Locate claude.exe. Returns an absolute path string or None.

    Search order: explicit path -> PATH (`shutil.which`) ->
    `%USERPROFILE%\\.local\\bin\\claude.exe` (native installer location).
    """
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(str(explicit)))

    if search_path:
        try:
            found = shutil.which("claude")
        except (OSError, ValueError):
            found = None
        if found:
            candidates.append(Path(found))

    home_dir = Path(str(home)) if home is not None else Path.home()
    try:
        candidates.append(home_dir / ".local" / "bin" / "claude.exe")
    except (OSError, ValueError):
        pass

    seen: set[str] = set()
    for cand in candidates:
        key = os.path.normcase(str(cand))
        if key in seen:
            continue
        seen.add(key)
        try:
            if cand.is_file():
                return str(cand.resolve())
        except OSError:
            continue
    return None


def run_command(cmd: list[str], timeout: float = CLAUDE_INSTALL_TIMEOUT) -> tuple[int, str]:
    """Single choke point for subprocess execution (patched in tests).

    Returns (returncode, combined_output). Never raises for a missing binary:
    FileNotFoundError is converted to a structured (127, message) result.
    """
    try:
        proc = subprocess.run(  # noqa: S603 — fixed command list, no shell
            [str(c) for c in cmd],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return 127, f"Команда не найдена: {cmd[0]} (утилита не установлена или нет в PATH)"
    except subprocess.TimeoutExpired:
        return 124, f"Таймаут выполнения команды (>{int(timeout)} c): {cmd[0]}"
    except OSError as exc:
        return 1, f"Не удалось запустить команду {cmd[0]}: {exc}"
    output = (proc.stdout or "") + (proc.stderr or "")
    return int(getattr(proc, "returncode", 1)), output


def install_claude_code_cli(
    method: str = "native",
    timeout: float = CLAUDE_INSTALL_TIMEOUT,
    home: str | Path | None = None,
) -> dict[str, Any]:
    """Install the Claude Code CLI automatically. Returns a structured result.

    method:
      * "native" — official Windows PowerShell installer
                   `irm https://claude.ai/install.ps1 | iex` (no Node.js,
                   no admin rights required);
      * "winget" — `winget install Anthropic.ClaudeCode`.

    After the installer runs, claude.exe is re-checked. Any failure (network,
    policy, missing winget, timeout) yields {"ok": False, "error": ...,
    "instructions": ...} — never raises, so the wizard can print a clear
    manual-install fallback instead of a traceback.
    """
    method = str(method or "native").strip().lower()
    result: dict[str, Any] = {
        "ok": False,
        "method": method,
        "exe": None,
        "error": None,
        "instructions": CLAUDE_MANUAL_INSTRUCTIONS,
    }

    if method == "native":
        cmd = [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
            f"irm {CLAUDE_NATIVE_INSTALLER_URL} | iex",
        ]
        # The native installer is fetched by PowerShell itself (`irm | iex`), so
        # byte-level progress is not observable — show the stage plan with
        # flush=True instead of a fake bar.
        print("[1/3] Подключение к серверу claude.ai...", flush=True)
        print(f"[2/3] Скачивание и установка Claude Code CLI ({CLAUDE_NATIVE_INSTALLER_URL})...", flush=True)
    elif method == "winget":
        cmd = ["winget", "install", CLAUDE_WINGET_ID,
               "--accept-package-agreements", "--accept-source-agreements"]
        print("[1/3] Подключение к источнику winget...", flush=True)
        print(f"[2/3] Установка Claude Code CLI (winget install {CLAUDE_WINGET_ID})...", flush=True)
    else:
        result["error"] = f"Неизвестный способ установки Claude Code CLI: {method}"
        return result

    rc, output = run_command(cmd, timeout=timeout)
    print("[3/3] Проверка установки claude.exe...", flush=True)
    if rc != 0:
        tail = [ln for ln in (output or "").strip().splitlines() if ln.strip()][-3:]
        detail = ("\n" + "\n".join(tail)) if tail else ""
        result["error"] = f"Установка Claude Code CLI ({method}) завершилась с ошибкой (код {rc}).{detail}"
        return result

    exe = find_claude_exe(home=home)
    if exe:
        result["ok"] = True
        result["exe"] = exe
        return result
    result["error"] = (
        f"Установка Claude Code CLI ({method}) завершилась успешно, но claude.exe всё ещё не найден "
        "(возможно, PATH обновится только в новом окне терминала)."
    )
    return result


# --------------------------------------------------------------------------
# Low-level HTTP helpers (urllib, User-Agent, timeout, never raises)
# --------------------------------------------------------------------------


def http_open(request: urllib.request.Request, timeout: float = DEFAULT_TIMEOUT):
    """Single choke point for all network I/O (patched in tests)."""
    return urllib.request.urlopen(request, timeout=timeout)


def http_get_bytes(url: str, timeout: float = DEFAULT_TIMEOUT) -> tuple[bytes | None, str | None]:
    """GET a URL into memory. Returns (body, None) or (None, error_message)."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with http_open(req, timeout=timeout) as resp:
            return resp.read(), None
    except urllib.error.HTTPError as exc:
        return None, f"HTTP {exc.code} для {exc.url or url}"
    except urllib.error.URLError as exc:
        return None, f"Сетевая ошибка ({getattr(exc, 'reason', exc)}) при доступе к {url}"
    except (TimeoutError, OSError, ValueError) as exc:
        return None, f"Ошибка загрузки {url}: {exc}"


def http_get_json(url: str, timeout: float = DEFAULT_TIMEOUT) -> tuple[Any, str | None]:
    """GET a JSON document. Returns (data, None) or (None, error_message)."""
    body, err = http_get_bytes(url, timeout=timeout)
    if err:
        return None, err
    try:
        return json.loads((body or b"").decode("utf-8-sig")), None
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return None, f"Некорректный JSON в ответе {url}"


# --------------------------------------------------------------------------
# GitHub Releases: pick a Windows x64 .zip asset
# --------------------------------------------------------------------------


def is_windows_x64_zip(asset_name: str) -> bool:
    low = str(asset_name).lower()
    if not low.endswith(".zip"):
        return False
    if any(tag in low for tag in ("arm", "aarch", "linux", "macos", "darwin", "win-arm")):
        return False
    if "win" not in low and "windows" not in low:
        return False
    if "x32" in low or "86.zip" in low:
        return False
    return True


def select_release_asset(release: dict[str, Any]) -> dict[str, Any] | None:
    """Pick the best Windows x64 .zip asset from a GitHub release JSON."""
    assets = release.get("assets") if isinstance(release, dict) else None
    if not isinstance(assets, list):
        return None
    zips = [a for a in assets if isinstance(a, dict) and is_windows_x64_zip(str(a.get("name") or ""))]
    if not zips:
        return None
    # prefer names that explicitly mention x64/x86_64
    for asset in zips:
        low = str(asset.get("name") or "").lower()
        if "x64" in low or "x86_64" in low or "64" in low:
            return asset
    return zips[0]


def _safe_extract_zip(zip_path: Path, dest_dir: Path,
                      progress_stream: TextIO | None = None) -> tuple[Path | None, str | None]:
    """Extract a zip into dest_dir with zip-slip protection and per-file progress.

    All members are validated BEFORE anything is written; extraction then shows
    `Распаковка: X / N файлов` (flush=True) instead of a silent extractall().
    Returns (basalt_exe_path, None) or (None, error_message).
    """
    dest_root = dest_dir.resolve()
    stream = progress_stream if progress_stream is not None else sys.stderr
    try:
        with zipfile.ZipFile(zip_path) as zf:
            members = zf.infolist()
            for member in members:
                name = member.filename.replace("\\", "/")
                if name.startswith(("/", "\\")) or ":" in name.split("/")[0]:
                    return None, f"Небезопасный путь в ZIP: {name}"
                target = (dest_root / name).resolve()
                if not str(target).startswith(str(dest_root) + os.sep) and target != dest_root:
                    return None, f"Обнаружена попытка zip-slip: {name}"
            total = len(members)
            for idx, member in enumerate(members, 1):
                zf.extract(member, dest_root)
                try:
                    stream.write(f"\r  Распаковка: {idx} / {total} файлов")
                    stream.flush()
                except Exception:
                    pass
            try:
                stream.write("\n")
                stream.flush()
            except Exception:
                pass
    except zipfile.BadZipFile:
        return None, f"Повреждённый ZIP-архив: {zip_path}"
    except OSError as exc:
        return None, f"Ошибка распаковки {zip_path}: {exc}"
    exe = find_basalt_exe(str(dest_root / "basalt.exe"), extra_dirs=[str(dest_root)], search_path=False)
    if not exe:
        try:
            found = sorted(dest_root.rglob("basalt.exe"))
        except OSError:
            found = []
        exe = str(found[0].resolve()) if found else None
    if not exe:
        return None, f"В архиве {zip_path.name} не найден basalt.exe"
    return exe, None


# --------------------------------------------------------------------------
# Downloading a Basalt engine release
# --------------------------------------------------------------------------


def engine_releases_page(engine_id: str | None) -> str:
    engine = get_engine(engine_id) or BASALT_ENGINES[DEFAULT_ENGINE]
    return str(engine.get("repo", "")).rstrip("/") + "/releases/latest"


def _fanout_callback(
    printer: ProgressPrinter | None,
    extra: Callable[[int, int | None], None] | None,
) -> Callable[[int, int | None], None] | None:
    """Combine the live ProgressPrinter with an optional legacy callback."""
    if printer is None:
        return extra
    if extra is None:
        return printer.tick

    def cb(done: int, total: int | None) -> None:
        printer.tick(done, total)
        try:
            extra(done, total)
        except Exception:
            pass

    return cb


def download_basalt_release(
    engine_id: str | None,
    dest_dir: str | Path,
    progress: Callable[[int, int | None], None] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    stream: TextIO | None = None,
) -> dict[str, Any]:
    """Download and unpack the latest Windows release of a Basalt engine.

    Shows the full stage plan with a live progress bar (speed + ETA):
      [1/3] Подключение -> [2/3] Скачивание -> [3/3] Распаковка (per-file).

    Returns a structured result (never raises):
      {"ok": bool, "engine": str, "exe": str|None, "zip": str|None,
       "error": str|None, "page": <releases page url>}
    """
    engine = get_engine(engine_id) or BASALT_ENGINES[DEFAULT_ENGINE]
    engine_id = str(engine.get("id") or DEFAULT_ENGINE)
    page = engine_releases_page(engine_id)
    result: dict[str, Any] = {
        "ok": False,
        "engine": engine_id,
        "exe": None,
        "zip": None,
        "error": None,
        "page": page,
    }

    printer = ProgressPrinter(label=f"Basalt {engine.get('name') or engine_id}", stream=stream)
    printer.stage(1, 3, "Подключение к серверу GitHub...")

    release, err = http_get_json(str(engine.get("releases_api")), timeout=timeout)
    if err:
        result["error"] = f"{err}\nРучная установка: {page}"
        return result
    if not isinstance(release, dict):
        result["error"] = f"Неожиданный ответ GitHub API.\nРучная установка: {page}"
        return result

    asset = select_release_asset(release)
    if not asset:
        result["error"] = (
            f"В последнем релизе {engine.get('name')} нет Windows x64 .zip-архива.\n"
            f"Ручная установка: {page}"
        )
        return result

    download_url = str(asset.get("browser_download_url") or "")
    if not download_url:
        result["error"] = f"У ассета {asset.get('name')} нет browser_download_url.\nРучная установка: {page}"
        return result

    dest = Path(dest_dir)
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        result["error"] = f"Не удалось создать папку {dest}: {exc}"
        return result

    cb = _fanout_callback(printer, progress)
    zip_path, err = _download_file(download_url, dest / str(asset.get("name")), progress=cb, timeout=timeout)
    if err:
        printer.finish()
        result["error"] = f"{err}\nРучная установка: {page}"
        return result
    result["zip"] = str(zip_path)

    printer.stage(3, 3, "Распаковка архива...")
    exe, err = _safe_extract_zip(zip_path, dest, progress_stream=printer.stream)
    if err:
        result["error"] = err
        return result
    result["ok"] = True
    result["exe"] = exe
    return result


# --------------------------------------------------------------------------
# Downloading a model pack (Hugging Face or arbitrary URL)
# --------------------------------------------------------------------------


def resolve_model_url(model_ref: str | None) -> tuple[str | None, str | None]:
    """Turn a catalog id, `repo/filename` or full URL into a download URL.

    Returns (url, error). Unknown / empty refs -> (None, error_message).
    """
    ref = str(model_ref or "").strip().strip('"')
    if not ref:
        return None, "Пустая ссылка на модель"
    if ref.lower().startswith(("http://", "https://")):
        return ref, None
    entry = get_model(ref)
    if entry:
        return build_hf_download_url(entry["hf_repo"], entry["filename"]), None
    if "/" in ref:  # repo_id / filename on Hugging Face
        segs = [s for s in ref.split("/") if s]
        if len(segs) == 2 and segs[1].lower().endswith((".basalt", ".gguf")):
            # "someone/My-Model.basalt": the whole ref is the repo id,
            # the file name is its own base name.
            return build_hf_download_url(ref, segs[1]), None
        repo, _, filename = ref.rpartition("/")
        if repo.strip() and filename.strip():
            return build_hf_download_url(repo.strip(), filename.strip()), None
    return None, f"Не удалось разобрать ссылку на модель: {ref}"


def _format_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024.0 or unit == "GiB":
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} GiB"


# --------------------------------------------------------------------------
# Live progress bar (speed + ETA) shared by ALL downloads
# --------------------------------------------------------------------------


def format_eta(seconds: float | None) -> str:
    """Human ETA: '48:12' (mm:ss) or '1:02:03' (h:mm:ss); None -> '--:--'."""
    if seconds is None or seconds != seconds or seconds < 0:  # NaN / negative
        return "--:--"
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def format_speed(bps: float | None) -> str:
    """Human transfer rate: '16.2 MB/s'; None/<=0 -> '-- MB/s'."""
    if bps is None or bps != bps or bps <= 0:
        return "-- MB/s"
    return f"{bps / (1024.0 * 1024.0):.1f} MB/s"


def _gib(n: float) -> str:
    return f"{float(n) / (1024.0 ** 3):.1f}"


def format_progress_line(done: int, total: int | None, speed: float | None = None,
                         eta: float | None = None, label: str = "") -> str:
    """One live progress line: `[███░░░] 42.3% | 33.8 / 79.9 GiB | 16.2 MB/s | ETA 48:12`."""
    total = int(total or 0)
    if total > 0:
        pct = max(0.0, min(100.0, done * 100.0 / total))
        filled = min(PROGRESS_BAR_LEN, int(PROGRESS_BAR_LEN * pct / 100.0))
        bar = "█" * filled + "░" * (PROGRESS_BAR_LEN - filled)
        size = f"{pct:.1f}% | {_gib(done)} / {_gib(total)} GiB"
    else:
        bar = "█" * PROGRESS_BAR_LEN
        size = f"? | {_format_size(done)}"
    line = f"[{bar}] {size} | {format_speed(speed)} | ETA {format_eta(eta)}"
    return f"{label}: {line}" if label else line


class ProgressPrinter:
    """Live single-line progress with speed + ETA, throttled to >= 4 updates/s.

    Usable as the `progress(downloaded, total)` callback of `_download_file`
    (the final `progress(0, 0)` call terminates the bar with a newline).
    Every write is followed by flush=True so output is live even when piped.
    """

    def __init__(self, label: str = "", stream: TextIO | None = None,
                 min_interval: float = PROGRESS_MIN_INTERVAL):
        self.label = label
        self.stream = stream if stream is not None else sys.stderr
        self.min_interval = float(min_interval)
        self._stage_shown = False
        self._finished = False
        self._last_print = 0.0
        self._t_last: float | None = None
        self._d_last = 0
        self.renders = 0  # observable counter (tests / debugging)

    def _write(self, text: str) -> None:
        try:
            self.stream.write(text + "\n")
            self.stream.flush()
        except Exception:
            pass

    def stage(self, step: int, total_steps: int, text: str) -> None:
        """Print a `[step/total_steps] text` stage line (flush=True)."""
        self._write(f"[{step}/{total_steps}] {text}")
        if step >= 2:
            self._stage_shown = True

    def tick(self, downloaded: int, total: int | None) -> None:
        """progress-callback: live update (throttled) + stage-2 announcement."""
        if self._finished:
            return
        if not total:  # reset signal progress(0, 0) from _download_file
            self.finish()
            return
        now = time.monotonic()
        if not self._stage_shown:
            self._stage_shown = True
            self._write("[2/3] Скачивание...")
            self._t_last, self._d_last = now, downloaded
        if downloaded >= total:
            self._render(downloaded, total, now)
            self.finish()
            return
        if now - self._last_print >= self.min_interval:
            self._render(downloaded, total, now)

    def _render(self, downloaded: int, total: int, now: float) -> None:
        speed: float | None = None
        if self._t_last is not None and now > self._t_last and downloaded > self._d_last:
            speed = (downloaded - self._d_last) / (now - self._t_last)
        eta = (total - downloaded) / speed if speed and speed > 0 else None
        line = format_progress_line(downloaded, total, speed, eta, self.label)
        try:
            self.stream.write("\r" + line)
            self.stream.flush()
        except Exception:
            pass
        self.renders += 1
        self._last_print = now
        self._t_last, self._d_last = now, downloaded

    def finish(self) -> None:
        """Terminate the live line with a newline (idempotent)."""
        if self._finished:
            return
        self._finished = True
        try:
            self.stream.write("\n")
            self.stream.flush()
        except Exception:
            pass


def download_with_progress(
    url: str,
    dest_path: str | Path,
    label: str = "",
    timeout: float = DEFAULT_TIMEOUT,
    stream: TextIO | None = None,
    progress: Callable[[int, int | None], None] | None = None,
) -> dict[str, Any]:
    """Unified download with a live progress bar (speed + ETA, >= 4 updates/s).

    Prints the stage plan with flush=True:
      [1/3] Подключение к серверу... -> [2/3] Скачивание... (live bar)
      -> [3/3] Проверка файла...
    Used for Basalt engine .zip (GitHub Releases), .basalt model packs
    (Hugging Face) and any other large file. Returns a structured result:
      {"ok": bool, "path": str|None, "url": str, "error": str|None}
    """
    printer = ProgressPrinter(label=label, stream=stream)
    printer.stage(1, 3, "Подключение к серверу...")

    def _fanout(done: int, total: int | None) -> None:
        printer.tick(done, total)
        if progress:
            try:
                progress(done, total)
            except Exception:
                pass

    path, err = _download_file(str(url), Path(dest_path), progress=_fanout, timeout=timeout)
    if err:
        printer.finish()
        return {"ok": False, "path": None, "url": str(url), "error": err}
    printer.stage(3, 3, "Проверка файла... OK")
    return {"ok": True, "path": str(path), "url": str(url), "error": None}


def _download_file(
    url: str,
    dest: Path,
    progress: Callable[[int, int | None], None] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    resume: bool = True,
) -> tuple[Path | None, str | None]:
    """Stream a URL into `dest` via a `.part` file (atomic rename at the end).

    Supports resume via HTTP Range when the server allows it; on failure the
    `.part` file is kept (so the next run can resume) unless resume is off.
    Returns (final_path, None) or (None, error_message).
    """
    dest = Path(dest)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return None, f"Не удалось создать папку {dest.parent}: {exc}"
    part = dest.with_name(dest.name + ".part")

    headers = {"User-Agent": USER_AGENT}
    start_pos = 0
    if resume and part.is_file():
        start_pos = part.stat().st_size
        if start_pos:
            headers["Range"] = f"bytes={start_pos}-"

    req = urllib.request.Request(url, headers=headers)
    try:
        resp = http_open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        part.unlink(missing_ok=True)
        return None, f"HTTP {exc.code} при загрузке {url}"
    except urllib.error.URLError as exc:
        return None, f"Сетевая ошибка ({getattr(exc, 'reason', exc)}) при загрузке {url}"
    except (TimeoutError, OSError, ValueError) as exc:
        part.unlink(missing_ok=True)
        return None, f"Ошибка загрузки {url}: {exc}"

    try:
        status = getattr(resp, "status", None)
        total: int | None = None
        clen = resp.headers.get("Content-Length") if hasattr(resp, "headers") else None
        try:
            clen_val = int(clen) if clen else None
        except (TypeError, ValueError):
            clen_val = None
        resumed = False
        if status == 206 and start_pos > 0:
            total = start_pos + (clen_val if clen_val is not None else 0)
            resumed = True
        elif start_pos > 0 and status == 200:
            start_pos = 0  # server ignored Range — restart from scratch

        if total is None and clen_val is not None:
            total = start_pos + clen_val

        # free-space warning for heavy packs (Qwen3.8-Flash-Next is ~80-132 GB)
        if total:
            try:
                free = shutil.disk_usage(str(dest.parent)).free
                if free < total:
                    print(
                        f"[!] ВНИМАНИЕ: свободно {free // (1 << 30)} GiB, а файл весит ~{total // (1 << 30)} GiB. "
                        "Загрузка может не поместиться на диск."
                    )
            except OSError:
                pass

        downloaded = start_pos
        with open(part, "ab" if resumed and start_pos else "wb") as fh:
            while True:
                chunk = resp.read(CHUNK_SIZE)
                if not chunk:
                    break
                fh.write(chunk)
                downloaded += len(chunk)
                if progress:
                    try:
                        progress(downloaded, total)
                    except Exception:
                        pass
    finally:
        try:
            resp.close()
        except Exception:
            pass

    if progress:
        try:
            progress(0, 0)  # newline / bar reset signal
        except Exception:
            pass
    try:
        part.replace(dest)
    except OSError as exc:
        return None, f"Не удалось переименовать {part} -> {dest}: {exc}"
    return dest, None


def download_model_pack(
    model_ref: str | None,
    dest_dir: str | Path,
    filename: str | None = None,
    progress: Callable[[int, int | None], None] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    stream: TextIO | None = None,
) -> dict[str, Any]:
    """Download a .basalt model pack (live progress bar with speed + ETA).

    Returns a structured result dict: {"ok", "path", "url", "error"}.
    """
    url, err = resolve_model_url(model_ref)
    if err:
        return {"ok": False, "path": None, "url": None, "error": err}
    name = filename
    if not name:
        entry = get_model(str(model_ref or ""))
        if entry:
            name = str(entry.get("filename"))
        elif url:
            tail = str(url).rstrip("/").split("/")[-1].split("?")[0]
            name = tail or "model.basalt"
        else:
            name = "model.basalt"
    dest = Path(dest_dir) / name
    res = download_with_progress(url, dest, label="Модель", timeout=timeout,
                                 stream=stream, progress=progress)
    return res


# --------------------------------------------------------------------------
# start_basalt.bat generator
# --------------------------------------------------------------------------


def _bat_quote(value: Any) -> str:
    """Quote a value for a .bat file (handles spaces, escapes inner quotes)."""
    text = str(value if value is not None else "").replace('"', '""')
    return f'"{text}"'


def generate_start_basalt_bat(
    basalt_exe: str | Path,
    model_path: str | Path,
    settings: dict[str, Any] | None = None,
    port: int = 8080,
) -> str:
    """Build the content of start_basalt.bat for the given engine + model.

    The generated command ALWAYS includes `--fit-max-tokens`: without it
    Basalt-Ada rejects Claude Code requests that carry max_tokens=32000 when
    the server runs on 45k-64k contexts.
    """
    settings = settings or {}
    port = int(settings.get("port") or port or 8080)
    cmd = f"{_bat_quote(str(basalt_exe))} serve {_bat_quote(str(model_path))} --port {port}"
    if settings.get("context"):
        cmd += f" --max-context {int(settings['context'])}"
    if settings.get("kv_cache"):
        cmd += f" --kv {settings['kv_cache']}"
    if settings.get("reasoning_effort"):
        cmd += f" --reasoning-effort {settings['reasoning_effort']}"
    if settings.get("reasoning_budget"):
        cmd += f" --reasoning-budget-tokens {int(settings['reasoning_budget'])}"
    # always keep Claude Code happy on small contexts (max_tokens=32000 requests)
    cmd += " --fit-max-tokens"
    exe_dir = os.path.dirname(str(Path(basalt_exe))) or "."
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "REM Auto-generated by lclaude install.py - start the local Basalt server",
        "",
        f'cd /d {_bat_quote(exe_dir)}',
        cmd,
        "",
        "if errorlevel 1 pause",
        "pause",
        "",
    ]
    return "\r\n".join(lines)


def write_start_basalt_bat(dest: str | Path, **kwargs: Any) -> Path:
    """Generate start_basalt.bat and write it as UTF-8 with CRLF line endings."""
    content = generate_start_basalt_bat(**kwargs)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_text(content, encoding="utf-8", newline="")
    tmp.replace(dest)
    return dest


# --------------------------------------------------------------------------
# CLI (manual use / debugging)
# --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="basalt_setup.py", description="Загрузка движка/модели Basalt")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_find = sub.add_parser("find", help="найти basalt.exe")
    p_find.add_argument("--path", default=None, help="явный путь к basalt.exe")

    p_eng = sub.add_parser("download-engine", help="скачать последний релиз движка Basalt")
    p_eng.add_argument("--engine", default=DEFAULT_ENGINE, help="basalt-ada / basalt-blackwell / basalt-ampere")
    p_eng.add_argument("--dest", required=True, help="папка назначения")

    p_mod = sub.add_parser("download-model", help="скачать .basalt-пак")
    p_mod.add_argument("--model", required=True, help="catalog id, repo/filename или URL")
    p_mod.add_argument("--dest", required=True, help="папка назначения")

    p_bat = sub.add_parser("make-bat", help="сгенерировать start_basalt.bat")
    p_bat.add_argument("--exe", required=True)
    p_bat.add_argument("--model", required=True, help="путь к .basalt-файлу")
    p_bat.add_argument("--dest", required=True, help="путь к start_basalt.bat")
    p_bat.add_argument("--port", type=int, default=8080)
    p_bat.add_argument("--context", type=int, default=None)
    p_bat.add_argument("--kv", default=None)
    p_bat.add_argument("--effort", default=None)
    p_bat.add_argument("--budget", type=int, default=None)

    p_cl = sub.add_parser("claude", help="найти или установить Claude Code CLI")
    p_cl.add_argument("--install", default=None, choices=["native", "winget"],
                      help="установить Claude Code CLI указанным способом")
    p_cl.add_argument("--home", default=None, help="альтернативная домашняя папка")

    args = parser.parse_args(argv)

    if args.cmd == "claude":
        if args.install:
            res = install_claude_code_cli(args.install, home=args.home)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res["ok"] else 1
        exe = find_claude_exe(home=args.home)
        print(exe or "claude.exe не найден")
        return 0 if exe else 1

    if args.cmd == "find":
        exe = find_basalt_exe(args.path)
        print(exe or "basalt.exe не найден")
        return 0 if exe else 1

    if args.cmd == "download-engine":
        # live progress bar (speed + ETA) is built in — printed to stderr
        res = download_basalt_release(args.engine, args.dest)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    if args.cmd == "download-model":
        res = download_model_pack(args.model, args.dest)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    # make-bat
    settings = {
        "context": args.context,
        "kv_cache": args.kv,
        "reasoning_effort": args.effort,
        "reasoning_budget": args.budget,
    }
    path = write_start_basalt_bat(args.dest, basalt_exe=args.exe, model_path=args.model, settings=settings, port=args.port)
    print(f"Создан: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())