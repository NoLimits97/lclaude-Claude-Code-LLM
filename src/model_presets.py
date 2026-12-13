#!/usr/bin/env python3
"""
Presets, GPU detection and model/engine catalogs for lclaude (Windows, stdlib only).

This module is the single source of truth for:
  * Basalt engine catalog (Ada / Blackwell / Ampere) with verified GitHub URLs;
  * Hugging Face model catalog (.basalt packs) with verified URLs;
  * transparent cycle presets (context / kv-cache / reasoning / timer parameters);
  * safe automatic selection of engine / preset / model by VRAM;
  * effective settings resolution with strict priority:
        explicit CLI flags > preset > saved config > safe defaults;
  * a small CLI (`--list`, `--list-models`, `--resolve`, `--detect-gpu`, `--json`)
    so PowerShell scripts never duplicate this logic.

Never touches %USERPROFILE%\\.claude\\settings.json.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------
# Basalt engine catalog (ONLY verified URLs from SPEC.md — do not invent any)
# --------------------------------------------------------------------------

BASALT_ENGINES: dict[str, dict[str, Any]] = {
    "basalt-ada": {
        "id": "basalt-ada",
        "name": "Basalt-Ada",
        "gpu": "NVIDIA RTX 40-series (Ada Lovelace, sm_89)",
        "compute_cap": "8.9",
        "repo": "https://github.com/KurrynDev13/Basalt-Ada",
        "releases_api": "https://api.github.com/repos/KurrynDev13/Basalt-Ada/releases/latest",
        "default": True,
    },
    "basalt-blackwell": {
        "id": "basalt-blackwell",
        "name": "Basalt (Blackwell)",
        "gpu": "NVIDIA RTX 50-series (Blackwell, sm_120)",
        "compute_cap": ">= 10.0",
        "repo": "https://github.com/jesdga95/basalt",
        "releases_api": "https://api.github.com/repos/jesdga95/basalt/releases/latest",
        "default": False,
    },
    "basalt-ampere": {
        "id": "basalt-ampere",
        "name": "Basalt-Ampere",
        "gpu": "NVIDIA RTX 30-series (Ampere, sm_86)",
        "compute_cap": "8.0 / 8.6",
        "repo": "https://github.com/dunkman/Basalt-Ampere",
        "releases_api": "https://api.github.com/repos/dunkman/Basalt-Ampere/releases/latest",
        "default": False,
    },
}

DEFAULT_ENGINE = "basalt-ada"

# --------------------------------------------------------------------------
# Hugging Face model catalog (ONLY verified URLs/files from SPEC.md)
# --------------------------------------------------------------------------

MODEL_CATALOG: dict[str, dict[str, Any]] = {
    "qwen4-stq-8gb": {
        "id": "qwen4-stq-8gb",
        "model_id": "qwen4-35b-a3b",
        "hf_repo": "florian862-art/Qwen4-35B-A3B-STQ-Basalt",
        "filename": "Qwen4-35B-A3B-STQ-2.500bpw-8GB.basalt",
        "size": "~24.7 GiB",
        "vram_mb": 8192,
        "ram_note": "8 GB VRAM + 32 GB RAM",
        "description": "Qwen4-35B-A3B STQ 2.500bpw + DFlash2 & MTP (8 GB VRAM + 32 GB RAM)",
    },
    "qwen4-stq-12gb": {
        "id": "qwen4-stq-12gb",
        "model_id": "qwen4-35b-a3b",
        "hf_repo": "florian862-art/Qwen4-35B-A3B-STQ-Basalt",
        "filename": "Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt",
        "size": "~25.6 GiB",
        "vram_mb": 12288,
        "ram_note": "12 GB VRAM + 32 GB RAM",
        "description": "Qwen4-35B-A3B STQ 2.750bpw + DFlash2 & MTP (12 GB VRAM + 32 GB RAM)",
    },
    "qwen4-stq-16gb": {
        "id": "qwen4-stq-16gb",
        "model_id": "qwen4-35b-a3b",
        "hf_repo": "florian862-art/Qwen4-35B-A3B-STQ-Basalt",
        "filename": "Qwen4-35B-A3B-STQ-3.000bpw-16GB.basalt",
        "size": "~26.6 GiB",
        "vram_mb": 16384,
        "ram_note": "16 GB VRAM + 32 GB RAM",
        "description": "Qwen4-35B-A3B STQ 3.000bpw + DFlash2 & MTP (16 GB VRAM + 32 GB RAM)",
    },
    "qwen4-nvfp4": {
        "id": "qwen4-nvfp4",
        "model_id": "qwen4-35b-a3b",
        "hf_repo": "jesdga/Qwen4-35B-A3B-Basalt",
        "filename": "Qwen4-35B-A3B-NVFP4.basalt",
        "size": "~32.0 GiB",
        "vram_mb": 16384,
        "ram_note": "16-32 GB VRAM",
        "description": "Qwen4-35B-A3B NVFP4 калиброванный + DFlash2 & MTP (16–32 GB VRAM)",
    },
    "swift-qwen4-nvfp4": {
        "id": "swift-qwen4-nvfp4",
        "model_id": "swift-qwen4-35b-a3b",
        "hf_repo": "ukisai/Swift-Qwen4-35B-A3B-Basalt",
        "filename": "Swift-Qwen4-35B-A3B-NVFP4.basalt",
        "size": "~32.0 GiB",
        "vram_mb": 16384,
        "ram_note": "16-32 GB VRAM",
        "description": "Swift-Qwen4-35B-A3B NVFP4 + DFlash2 & MTP (~2x короче thinking, 16–32 GB VRAM)",
    },
    "qwen38-fn-iq2xs": {
        "id": "qwen38-fn-iq2xs",
        "model_id": "qwen3.8-flash-next",
        "hf_repo": "jesdga/Qwen3.8-Flash-Next-Basalt",
        "filename": "Qwen3.8-FN-UD-IQ2_XS.basalt",
        "size": "~79.9 GB",
        "vram_mb": 16384,
        "ram_note": "16-24 GB VRAM + 64-96+ GB RAM",
        "description": "Qwen3.8-Flash-Next (180B MoE) UD-IQ2_XS + MTP — самый доступный вход",
    },
    "qwen38-fn-iq3xxs": {
        "id": "qwen38-fn-iq3xxs",
        "model_id": "qwen3.8-flash-next",
        "hf_repo": "jesdga/Qwen3.8-Flash-Next-Basalt",
        "filename": "Qwen3.8-FN-UD-IQ3_XXS.basalt",
        "size": "~85+ GB",
        "vram_mb": 24576,
        "ram_note": "24 GB VRAM + 96+ GB RAM",
        "description": "Qwen3.8-Flash-Next UD-IQ3_XXS + MTP — золотая середина для кодинга",
    },
    "qwen38-fn-iq4xs": {
        "id": "qwen38-fn-iq4xs",
        "model_id": "qwen3.8-flash-next",
        "hf_repo": "jesdga/Qwen3.8-Flash-Next-Basalt",
        "filename": "Qwen3.8-FN-UD-IQ4_XS.basalt",
        "size": "~97.6 GB",
        "vram_mb": 24576,
        "ram_note": "24+ GB VRAM + 128 GB RAM",
        "description": "Qwen3.8-Flash-Next UD-IQ4_XS + MTP — высокое качество",
    },
    "qwen38-fn-nvfp4": {
        "id": "qwen38-fn-nvfp4",
        "model_id": "qwen3.8-flash-next",
        "hf_repo": "jesdga/Qwen3.8-Flash-Next-Basalt",
        "filename": "Qwen3.8-FN-NVFP4-DQ6_K.basalt",
        "size": "~132 GB",
        "vram_mb": 24576,
        "ram_note": "128+ GB RAM",
        "description": "Qwen3.8-Flash-Next эталонный NVFP4 + Q6_K dense (топовые сборки)",
    },
}

DEFAULT_MODEL_ID = "qwen4-stq-8gb"


def build_hf_download_url(hf_repo: str, filename: str) -> str:
    """Build a direct download URL for a Hugging Face file (verified format)."""
    repo = "".join(str(hf_repo).split()).strip("/")
    name = "".join(str(filename).split()).strip("/")
    return f"https://huggingface.co/{repo}/resolve/main/{name}"


def get_model(model_id: str | None) -> dict[str, Any] | None:
    """Return catalog entry for a model id, or None if unknown."""
    if not model_id:
        return None
    entry = MODEL_CATALOG.get(str(model_id).strip())
    return dict(entry) if isinstance(entry, dict) else None


def get_engine(engine_id: str | None) -> dict[str, Any] | None:
    """Return catalog entry for a Basalt engine id, or None if unknown."""
    if not engine_id:
        return None
    entry = BASALT_ENGINES.get(str(engine_id).strip())
    return dict(entry) if isinstance(entry, dict) else None


# --------------------------------------------------------------------------
# Cycle presets (explicit, transparent, no hidden magic)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Preset:
    name: str
    description: str
    context: int
    kv_cache: str
    reasoning_effort: str
    reasoning_budget: int
    minutes: int
    warn_before: int


PRESETS: dict[str, Preset] = {
    "low_vram": Preset(
        name="low_vram",
        description="Малая VRAM / RAM: короткий контекст, быстрый сворачивайт (25 мин)",
        context=32768,
        kv_cache="k8v4",
        reasoning_effort="low",
        reasoning_budget=2000,
        minutes=25,
        warn_before=6,
    ),
    "coding_fast": Preset(
        name="coding_fast",
        description="Быстрый кодинг: 64k контекста, low-ризонинг, 30 мин на цикл",
        context=65536,
        kv_cache="k8v4",
        reasoning_effort="low",
        reasoning_budget=2500,
        minutes=30,
        warn_before=8,
    ),
    "coding_balanced": Preset(
        name="coding_balanced",
        description="Сбалансированный кодинг: 100k контекста, 35 мин на цикл",
        context=100000,
        kv_cache="k8v4",
        reasoning_effort="low",
        reasoning_budget=3500,
        minutes=35,
        warn_before=8,
    ),
    "deep_debug": Preset(
        name="deep_debug",
        description="Глубокая отладка: medium-ризонинг, большой бюджет, 45 мин на цикл",
        context=65536,
        kv_cache="k8v4",
        reasoning_effort="medium",
        reasoning_budget=8000,
        minutes=45,
        warn_before=8,
    ),
    "max_context": Preset(
        name="max_context",
        description="Максимальный контекст 165k (нужна большая RAM), low-ризонинг",
        context=165000,
        kv_cache="k8v4",
        reasoning_effort="low",
        reasoning_budget=2500,
        minutes=30,
        warn_before=8,
    ),
}

DEFAULT_PRESET = "coding_balanced"

# Pseudo-preset "[6] custom": parameters are configured by the user and stored
# in lclaude.json as {"preset": "custom", "custom_preset": {...}}.
CUSTOM_PRESET_NAME = "custom"
CUSTOM_PRESET_FIELDS = (
    "context",
    "kv_cache",
    "reasoning_effort",
    "reasoning_budget",
    "minutes",
    "warn_before",
    "ctx_left",
)


def get_preset(name: str | None) -> Preset | None:
    if not name:
        return None
    return PRESETS.get(str(name).strip())


def is_valid_preset(name: str | None) -> bool:
    """True for the built-in preset names AND the special "custom" preset."""
    if not name:
        return False
    n = str(name).strip()
    return n in PRESETS or n == CUSTOM_PRESET_NAME


def preset_dict(name: str | None) -> dict[str, Any]:
    """Serializable dict for a preset (unknown/None -> DEFAULT_PRESET)."""
    p = get_preset(name) or PRESETS[DEFAULT_PRESET]
    return {
        "preset": p.name,
        "description": p.description,
        "context": p.context,
        "kv_cache": p.kv_cache,
        "reasoning_effort": p.reasoning_effort,
        "reasoning_budget": p.reasoning_budget,
        "minutes": p.minutes,
        "warn_before": p.warn_before,
    }


def make_custom_preset(base: str | None = None, **overrides: Any) -> dict[str, Any]:
    """Build a normalized, serializable "custom" preset dict.

    Starts from a built-in base preset (default: DEFAULT_PRESET) and applies the
    user overrides (context / kv_cache / reasoning_effort / reasoning_budget /
    minutes / warn_before / ctx_left). Invalid values silently fall back to the
    base preset; ctx_left = None/0 means "auto" (safe compute_ctx_left rule).
    """
    p = get_preset(base) or PRESETS[DEFAULT_PRESET]
    cp: dict[str, Any] = {
        "context": int(p.context),
        "kv_cache": str(p.kv_cache),
        "reasoning_effort": str(p.reasoning_effort),
        "reasoning_budget": int(p.reasoning_budget),
        "minutes": int(p.minutes),
        "warn_before": int(p.warn_before),
        "ctx_left": None,  # auto-computed from context below
    }
    for key, val in overrides.items():
        if key not in CUSTOM_PRESET_FIELDS or val is None:
            continue
        if key != "ctx_left" and str(val).strip() == "":
            continue
        cp[key] = val
    # --- normalize types (broken input -> base preset value) ---
    try:
        cp["context"] = max(1024, int(cp["context"]))
    except (TypeError, ValueError):
        cp["context"] = int(p.context)
    kv = str(cp["kv_cache"]).strip()
    cp["kv_cache"] = kv if kv else str(p.kv_cache)
    effort = str(cp["reasoning_effort"]).strip().lower()
    cp["reasoning_effort"] = effort if effort in ("low", "medium", "high") else str(p.reasoning_effort)
    for int_key in ("reasoning_budget", "minutes", "warn_before"):
        try:
            cp[int_key] = max(0, int(cp[int_key]))
        except (TypeError, ValueError):
            cp[int_key] = int(getattr(p, int_key))
    cp["minutes"] = max(1, cp["minutes"])
    cp["warn_before"] = min(cp["warn_before"], max(0, cp["minutes"] - 1))
    # ctx-left: explicit positive value wins (safe 45% cap), otherwise auto
    try:
        ov = int(cp["ctx_left"]) if cp["ctx_left"] not in (None, "") else None
    except (TypeError, ValueError):
        ov = None
    cp["ctx_left"] = compute_ctx_left(cp["context"], ov)
    return cp


# --------------------------------------------------------------------------
# Safe selection by VRAM
# --------------------------------------------------------------------------


def recommend_preset(vram_mb: int | None) -> str:
    """Pick a preset by VRAM. None (unknown GPU) -> the most conservative preset."""
    if vram_mb is None:
        return "low_vram"
    try:
        vram = int(vram_mb)
    except (TypeError, ValueError):
        return "low_vram"
    if vram < 10240:
        return "low_vram"
    if vram < 16384:
        return "coding_fast"
    if vram < 24576:
        return "coding_balanced"
    return "max_context"


def recommend_model(vram_mb: int | None) -> str:
    """Pick a safe default model pack id by VRAM (smaller packs first)."""
    if vram_mb is None:
        return DEFAULT_MODEL_ID
    try:
        vram = int(vram_mb)
    except (TypeError, ValueError):
        return DEFAULT_MODEL_ID
    if vram < 10240:
        return "qwen4-stq-8gb"
    if vram < 14336:
        return "qwen4-stq-12gb"
    if vram < 18432:
        return "qwen4-stq-16gb"
    if vram < 24576:
        return "qwen4-nvfp4"
    return "swift-qwen4-nvfp4"


def recommend_basalt_engine(compute_cap: str | None) -> str:
    """Pick a Basalt engine id by GPU compute capability (fallback: basalt-ada)."""
    cc = _parse_compute_cap(compute_cap)
    if cc is None:
        return DEFAULT_ENGINE
    if cc >= 10.0:
        return "basalt-blackwell"
    if cc in (8.0, 8.6):
        return "basalt-ampere"
    return DEFAULT_ENGINE  # 8.9 (Ada) and everything unknown -> Basalt-Ada


def _parse_compute_cap(value: Any) -> float | None:
    if value is None:
        return None
    try:
        cc = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if cc <= 0:
        return None
    return cc


# --------------------------------------------------------------------------
# GPU detection (nvidia-smi) with safe fallback
# --------------------------------------------------------------------------

NVIDIA_SMI_QUERY = "--query-gpu=name,memory.total,compute_cap"
NVIDIA_SMI_FORMAT = "--format=csv,noheader,nounits"


def parse_nvidia_smi_output(text: str) -> list[dict[str, Any]]:
    """Parse `nvidia-smi --query-gpu=name,memory.total,compute_cap --format=csv,noheader,nounits`.

    Returns a list of {"name": str, "vram_mb": int, "compute_cap": str}; malformed
    lines are skipped. Never raises.
    """
    gpus: list[dict[str, Any]] = []
    if not text:
        return gpus
    for raw_line in text.splitlines():
        line = raw_line.strip().lstrip("﻿")
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        cap = parts[-1]
        mem = parts[-2]
        name = ", ".join(parts[:-2]) or "Unknown GPU"
        try:
            vram_mb = int(float(mem))
        except (TypeError, ValueError):
            continue
        gpus.append({"name": name, "vram_mb": vram_mb, "compute_cap": cap})
    return gpus


def detect_gpu(timeout: float = 5.0) -> dict[str, Any] | None:
    """Detect the first NVIDIA GPU. Returns {"name", "vram_mb", "compute_cap"} or None.

    Safe fallback (None) when nvidia-smi is missing, times out or fails —
    the installer must keep working on machines without NVIDIA GPUs.
    """
    cmd = ["nvidia-smi", NVIDIA_SMI_QUERY, NVIDIA_SMI_FORMAT]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if getattr(proc, "returncode", 1) != 0:
        return None
    gpus = parse_nvidia_smi_output(getattr(proc, "stdout", "") or "")
    return gpus[0] if gpus else None


# --------------------------------------------------------------------------
# ctx-left computation (safe by construction)
# --------------------------------------------------------------------------


def compute_ctx_left(context_size: int, override: int | None = None) -> int:
    """Safe wrap-up threshold for `--cycle` (tokens of remaining context).

    Rule: ~25% of context_size, clamped to [8000, 24000], but ALWAYS strictly
    below 45% of context_size (so tiny contexts still leave real room to work
    and to write memory.md). An explicit positive `override` wins over the
    25%/clamp rule but is still capped at the strict 45% bound.
    """
    ctx = int(context_size or 0)
    if ctx <= 0:
        return 0
    hard_cap = int(ctx * 0.45) - 1  # strictly < 45% of context
    if hard_cap < 1:
        return 0
    if override is not None:
        try:
            ov = int(override)
        except (TypeError, ValueError):
            ov = 0
        if ov > 0:
            return min(ov, hard_cap)
    left = int(round(ctx * 0.25))
    left = min(max(left, 8000), 24000)
    return min(left, hard_cap)


# --------------------------------------------------------------------------
# Config load / save (soft migration, never raises)
# --------------------------------------------------------------------------

CONFIG_KEYS = (
    "version",
    "preset",
    "engine",
    "model_id",
    "model",
    "model_path",
    "base_url",
    "auth_token",
    "server_bat",
    "python_exe",
    "monochrome",
    "context",
    "kv_cache",
    "reasoning_effort",
    "reasoning_budget",
    "minutes",
    "warn_before",
    "ctx_left",
    "no_commit",
    "custom_model",
    "custom_preset",
)


def default_config_path() -> Path:
    """Path of the universal lclaude config (NOT ~/.claude/settings.json)."""
    return Path.home() / ".claude" / "lclaude.json"


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Load lclaude config. Missing file / broken JSON -> {} (soft fallback)."""
    cfg_path = Path(path) if path else default_config_path()
    try:
        raw = cfg_path.read_text(encoding="utf-8-sig")
    except (OSError, ValueError):
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_config(path: str | Path, cfg: dict[str, Any]) -> Path:
    """Save config as UTF-8 JSON with trailing newline (atomic via .part rename)."""
    cfg_path = Path(path)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"
    tmp = cfg_path.with_suffix(cfg_path.suffix + ".part")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(cfg_path)
    return cfg_path


# --------------------------------------------------------------------------
# Effective settings resolution
# --------------------------------------------------------------------------

_SAFE_DEFAULTS: dict[str, Any] = {
    "preset": DEFAULT_PRESET,
    "engine": DEFAULT_ENGINE,
    "model_id": DEFAULT_MODEL_ID,
    "model": MODEL_CATALOG[DEFAULT_MODEL_ID]["model_id"],
    "model_path": "",
    "base_url": "http://127.0.0.1:8080",
    "auth_token": "basalt",
    "server_bat": "",
    "python_exe": "",
    "monochrome": True,
    "no_commit": False,
    "context": PRESETS[DEFAULT_PRESET].context,
    "kv_cache": PRESETS[DEFAULT_PRESET].kv_cache,
    "reasoning_effort": PRESETS[DEFAULT_PRESET].reasoning_effort,
    "reasoning_budget": PRESETS[DEFAULT_PRESET].reasoning_budget,
    "minutes": PRESETS[DEFAULT_PRESET].minutes,
    "warn_before": PRESETS[DEFAULT_PRESET].warn_before,
    "ctx_left": None,  # computed from context when not set explicitly
}


def resolve_effective_settings(
    cfg: dict[str, Any] | None = None,
    preset_override: str | None = None,
    cli_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge safe defaults <- preset <- saved config <- custom_model <- CLI flags.

    `cli_overrides` values that are None (or missing) are ignored, so the caller
    can pass only the flags the user actually set. Unknown preset names fall
    back to DEFAULT_PRESET. Broken cfg entries fall back to preset values.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    eff: dict[str, Any] = dict(_SAFE_DEFAULTS)

    # Layer 1: preset (explicit --preset wins over the one stored in config).
    # "custom" is a valid pseudo-preset: its fields come from cfg["custom_preset"]
    # (layer 2.5 below), with the built-in default preset as the base.
    preset_name = str(preset_override or cfg.get("preset") or DEFAULT_PRESET).strip()
    if preset_name == CUSTOM_PRESET_NAME:
        base = PRESETS[DEFAULT_PRESET]
        preset_name = CUSTOM_PRESET_NAME
    else:
        base = get_preset(preset_name) or PRESETS[DEFAULT_PRESET]
        preset_name = base.name
    eff.update(
        preset=preset_name,
        context=base.context,
        kv_cache=base.kv_cache,
        reasoning_effort=base.reasoning_effort,
        reasoning_budget=base.reasoning_budget,
        minutes=base.minutes,
        warn_before=base.warn_before,
    )

    # Layer 2: saved config (skip None / empty-string values).
    # When an explicit preset override is given, preset-derived fields from the
    # old config must NOT clobber it (the override is a stronger user intent).
    preset_derived = {"preset", "context", "kv_cache", "reasoning_effort", "reasoning_budget", "minutes", "warn_before"}
    for key in CONFIG_KEYS:
        if key == "custom_model":
            continue
        if preset_override and key in preset_derived:
            continue
        if key in cfg and cfg[key] is not None and cfg[key] != "":
            eff[key] = cfg[key]
    if not is_valid_preset(eff.get("preset")):
        eff["preset"] = preset_name
    if eff.get("engine") not in BASALT_ENGINES:
        eff["engine"] = DEFAULT_ENGINE

    # Layer 2.5: the "custom" pseudo-preset — apply cfg["custom_preset"] fields
    # (normalized; invalid entries fall back to the base preset values).
    if eff.get("preset") == CUSTOM_PRESET_NAME:
        raw_cp = cfg.get("custom_preset")
        cp = make_custom_preset(
            DEFAULT_PRESET,
            **(raw_cp if isinstance(raw_cp, dict) else {}),
        )
        eff.update(
            context=cp["context"],
            kv_cache=cp["kv_cache"],
            reasoning_effort=cp["reasoning_effort"],
            reasoning_budget=cp["reasoning_budget"],
            minutes=cp["minutes"],
            warn_before=cp["warn_before"],
            custom_preset=cp,
        )
        # explicit ctx_left from the custom preset wins over auto-computation
        # (a later CLI --ctx-left still overrides it, layer 4)
        raw_left = raw_cp.get("ctx_left") if isinstance(raw_cp, dict) else None
        try:
            left_val = int(raw_left) if raw_left not in (None, "") else None
        except (TypeError, ValueError):
            left_val = None
        if left_val and left_val > 0:
            eff["ctx_left"] = left_val
    else:
        eff.pop("custom_preset", None)

    # Layer 3: custom model (name / local path / optional HF URL / server URL /
    # custom ctx / effort / budget)
    custom = cfg.get("custom_model")
    if isinstance(custom, dict):
        cm_name = str(custom.get("name") or "").strip()
        cm_path = str(custom.get("path") or custom.get("local_path") or "").strip()
        cm_url = str(custom.get("hf_url") or custom.get("url") or "").strip()
        if cm_path and not cm_name:
            cm_name = Path(cm_path).name
        if cm_name:
            eff["model"] = cm_name
        if cm_path:
            eff["model_path"] = cm_path
        if cm_url:
            eff["custom_hf_url"] = cm_url
        for src_key, dst_key in (
            ("context", "context"),
            ("ctx", "context"),
            ("effort", "reasoning_effort"),
            ("budget", "reasoning_budget"),
        ):
            val = custom.get(src_key)
            if val is not None and str(val).strip() != "":
                try:
                    eff[dst_key] = int(val) if dst_key in ("context", "reasoning_budget") else str(val).strip()
                except (TypeError, ValueError):
                    pass
        cm_base = str(custom.get("base_url") or "").strip()
        if cm_base:
            eff["base_url"] = cm_base.rstrip("/")

    # Layer 4: explicit CLI flags (highest priority)
    if cli_overrides:
        for key, val in cli_overrides.items():
            if val is None:
                continue
            if key in CONFIG_KEYS or key in ("ctx_left", "no_commit"):
                eff[key] = val

    # Normalize types
    for int_key in ("context", "reasoning_budget", "minutes", "warn_before"):
        try:
            eff[int_key] = max(0, int(eff[int_key]))
        except (TypeError, ValueError):
            eff[int_key] = _SAFE_DEFAULTS[int_key]
    eff["minutes"] = max(1, eff["minutes"])
    eff["warn_before"] = max(0, min(eff["warn_before"], max(0, eff["minutes"] - 1)))
    eff["base_url"] = str(eff.get("base_url") or "http://127.0.0.1:8080").rstrip("/")

    # ctx-left: explicit value wins, otherwise computed safely from context
    ctx_left_raw = eff.get("ctx_left")
    if ctx_left_raw is None or str(ctx_left_raw).strip() == "":
        eff["ctx_left"] = compute_ctx_left(eff["context"])
    else:
        try:
            eff["ctx_left"] = compute_ctx_left(eff["context"], int(ctx_left_raw))
        except (TypeError, ValueError):
            eff["ctx_left"] = compute_ctx_left(eff["context"])

    eff["model_id"] = str(eff.get("model_id") or "").strip()
    if eff["model_id"] not in MODEL_CATALOG:
        eff["model_id"] = ""
    return eff


def resolve_from_cli(
    config_path: str | Path | None = None,
    preset: str | None = None,
    cli_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Convenience wrapper: load config from disk, then resolve effective settings."""
    cfg = load_config(config_path)
    return resolve_effective_settings(cfg, preset_override=preset, cli_overrides=cli_overrides)


# --------------------------------------------------------------------------
# CLI (used by PowerShell scripts and the installer)
# --------------------------------------------------------------------------


def _print_presets_table() -> None:
    header = f"{'preset':<17}{'ctx':>8}{'kv':>5}{'effort':>8}{'budget':>8}{'ctx_left':>10}{'min':>5}{'warn':>6}"
    print(header)
    print("-" * len(header))
    for name, p in PRESETS.items():
        print(
            f"{p.name:<17}{p.context:>8}{p.kv_cache:>5}{p.reasoning_effort:>8}"
            f"{p.reasoning_budget:>8}{compute_ctx_left(p.context):>10}{p.minutes:>5}{p.warn_before:>6}"
        )
    print()
    for name, p in PRESETS.items():
        print(f"  {name:<17} {p.description}")
    print(f"  [6] {CUSTOM_PRESET_NAME:<17} Свой пресет (настроить контекст, KV, ризонинг, таймер и ctx-left вручную: install.py или lclaude --config)")


def _print_models_table() -> None:
    header = f"{'model_id':<20}{'api model':<22}{'size':>10}  {'hf_repo / filename'}"
    print(header)
    print("-" * len(header))
    for mid, m in MODEL_CATALOG.items():
        print(f"{mid:<20}{m['model_id']:<22}{m['size']:>10}  {m['hf_repo']}/{m['filename']}")


def _print_engines_table() -> None:
    for eid, e in BASALT_ENGINES.items():
        star = "*" if e.get("default") else " "
        print(f"{star} {eid:<18} {e['gpu']:<45} {e['repo']}")
    print("  (* — движок по умолчанию)")


def _print_gpu(gpu: dict[str, Any] | None) -> None:
    if not gpu:
        print("GPU: не обнаружен (nvidia-smi недоступен) — будут использованы безопасные дефолты.")
        return
    engine = recommend_basalt_engine(gpu.get("compute_cap"))
    print(f"GPU:      {gpu.get('name')}")
    print(f"VRAM:     {gpu.get('vram_mb')} MB")
    print(f"compute:  {gpu.get('compute_cap')}")
    print(f"Движок:   {engine} ({BASALT_ENGINES[engine]['repo']})")
    print(f"Пресет:   {recommend_preset(gpu.get('vram_mb'))}")
    print(f"Модель:   {recommend_model(gpu.get('vram_mb'))}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="model_presets.py",
        description="Каталоги движков/моделей и пресеты параметров для lclaude",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="таблица пресетов")
    group.add_argument("--list-models", action="store_true", help="таблица каталога моделей")
    group.add_argument("--list-engines", action="store_true", help="таблица движков Basalt")
    group.add_argument("--resolve", action="store_true", help="эффективные настройки (пресет+конфиг+CLI)")
    group.add_argument("--detect-gpu", action="store_true", help="детекция GPU через nvidia-smi")
    parser.add_argument("--preset", default=None, help="имя пресета для --resolve")
    parser.add_argument("--config", default=None, help="путь к lclaude.json (по умолчанию ~/.claude/lclaude.json)")
    parser.add_argument("--json", action="store_true", help="вывести результат в JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.list:
        if args.json:
            print(json.dumps([preset_dict(n) for n in PRESETS], ensure_ascii=False, indent=2))
        else:
            _print_presets_table()
        return 0

    if args.list_models:
        if args.json:
            print(json.dumps(list(MODEL_CATALOG.values()), ensure_ascii=False, indent=2))
        else:
            _print_models_table()
        return 0

    if args.list_engines:
        if args.json:
            print(json.dumps(list(BASALT_ENGINES.values()), ensure_ascii=False, indent=2))
        else:
            _print_engines_table()
        return 0

    if args.detect_gpu:
        gpu = detect_gpu()
        if args.json:
            result = gpu or {"name": None, "vram_mb": None, "compute_cap": None}
            result = dict(result)
            result["recommended_engine"] = recommend_basalt_engine(gpu.get("compute_cap") if gpu else None)
            vram = gpu.get("vram_mb") if gpu else None
            result["recommended_preset"] = recommend_preset(vram)
            result["recommended_model"] = recommend_model(vram)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            _print_gpu(gpu)
        return 0

    # --resolve
    overrides: dict[str, Any] = {}
    if args.preset and is_valid_preset(args.preset):
        overrides["preset"] = args.preset
    eff = resolve_from_cli(args.config, preset=args.preset, cli_overrides=overrides or None)
    if args.json:
        print(json.dumps(eff, ensure_ascii=False, indent=2))
    else:
        print(f"Пресет:    {eff['preset']}")
        print(f"Контекст:  {eff['context']} (kv={eff['kv_cache']}, ctx_left={eff['ctx_left']})")
        print(f"Ризонинг:  {eff['reasoning_effort']} / {eff['reasoning_budget']} токенов")
        print(f"Таймер:    {eff['minutes']} мин (сворачивание за {eff['warn_before']} мин)")
        print(f"Модель:    {eff['model']} (catalog: {eff['model_id'] or '-'}, path: {eff['model_path'] or '-'})")
        print(f"Движок:    {eff['engine']}")
        print(f"Сервер:    {eff['base_url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())