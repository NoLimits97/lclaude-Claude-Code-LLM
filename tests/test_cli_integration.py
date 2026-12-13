#!/usr/bin/env python3
"""Stage 3 integration tests: PowerShell AST syntax, model_presets.py CLI,
lclaude.ps1 informational commands on an isolated config, and --no-commit /
--preset wiring in lclaude_cycle.ps1 and lclaude.ps1.

Everything runs against temporary config files (LCLAUDE_CONFIG) and never
touches the real user profile or network.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = PKG_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import model_presets as mp  # noqa: E402

LCLAUDE_PS1 = SRC_DIR / "lclaude.ps1"
LCLAUDE_CYCLE_PS1 = SRC_DIR / "lclaude_cycle.ps1"
PRESETS_PY = SRC_DIR / "model_presets.py"

POWERSHELL = shutil.which("powershell") or "powershell"
PS_TIMEOUT = 90


def run_powershell_file(ps1: Path, extra_args: list[str], env_extra: dict | None = None,
                       timeout: int = PS_TIMEOUT) -> subprocess.CompletedProcess:
    """Run a .ps1 script with powershell.exe, isolated env (NO_COLOR, LCLAUDE_CONFIG set by caller)."""
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    if env_extra:
        env.update(env_extra)
    cmd = [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1), *extra_args]
    return subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, env=env, stdin=subprocess.DEVNULL,
    )


def run_powershell_command(script: str, env_extra: dict | None = None,
                           timeout: int = PS_TIMEOUT) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, env=env, stdin=subprocess.DEVNULL,
    )


def run_presets_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(PRESETS_PY), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )


class TmpConfigMixin:
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="lclaude_cli_")
        self.tmp = Path(self._tmp.name)
        self.cfg = self.tmp / "lclaude.json"
        self.addCleanup(self._tmp.cleanup)

    def write_cfg(self, obj: dict | None):
        if obj is None:
            return
        self.cfg.write_text(json.dumps(obj), encoding="utf-8")

    def cfg_env(self) -> dict:
        return {"LCLAUDE_CONFIG": str(self.cfg)}


# --------------------------------------------------------------------------
# 1. PowerShell AST syntax check for all src/*.ps1 (same as CLAUDE.md check)
# --------------------------------------------------------------------------


class TestPs1Syntax(unittest.TestCase):
    def test_all_ps1_parse_without_errors(self):
        ps1_files = sorted(SRC_DIR.glob("*.ps1"))
        self.assertTrue(ps1_files, "no .ps1 files found in src/")
        src_glob = str(SRC_DIR).replace("'", "") + "\\*.ps1"
        script = (
            "$errs=@(); "
            f"Get-ChildItem '{src_glob}' | ForEach-Object {{ "
            "$t=$null; $e=$null; "
            "[System.Management.Automation.Language.Parser]::ParseFile($_.FullName,[ref]$t,[ref]$e) | Out-Null; "
            "if($e){$errs+=$e} "
            "}; "
            "if($errs){$errs; exit 1} else {'PS1 SYNTAX OK'}"
        )
        res = run_powershell_command(script)
        self.assertEqual(res.returncode, 0, f"PS1 syntax errors:\n{res.stdout}\n{res.stderr}")
        self.assertIn("PS1 SYNTAX OK", res.stdout)


# --------------------------------------------------------------------------
# 2. model_presets.py CLI: --list / --list-models / --resolve priority
# --------------------------------------------------------------------------


class TestPresetsCli(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="lclaude_cli_")
        self.tmp = Path(self._tmp.name)
        self.cfg = self.tmp / "cfg.json"
        self.addCleanup(self._tmp.cleanup)

    def test_list_shows_all_five_presets(self):
        res = run_presets_cli("--list")
        self.assertEqual(res.returncode, 0, res.stderr)
        for name in ("low_vram", "coding_fast", "coding_balanced", "deep_debug", "max_context"):
            self.assertIn(name, res.stdout)

    def test_list_models_shows_catalog(self):
        res = run_presets_cli("--list-models")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("qwen4-35b-a3b", res.stdout)
        self.assertIn("qwen3.8-flash-next", res.stdout)
        self.assertIn("Qwen3.8-FN-UD-IQ3_XXS.basalt", res.stdout)

    def test_resolve_preset_deep_debug(self):
        res = run_presets_cli("--resolve", "--preset", "deep_debug", "--json",
                              "--config", str(self.tmp / "missing.json"))
        self.assertEqual(res.returncode, 0, res.stderr)
        eff = json.loads(res.stdout)
        self.assertEqual(eff["preset"], "deep_debug")
        self.assertEqual(eff["reasoning_effort"], "medium")
        self.assertEqual(eff["reasoning_budget"], 8000)
        self.assertEqual(eff["minutes"], 45)
        self.assertEqual(eff["context"], 65536)
        self.assertLess(eff["ctx_left"], eff["context"])

    def test_resolve_config_minutes_wins_over_preset_default(self):
        self.cfg.write_text(json.dumps({"minutes": 10}), encoding="utf-8")
        res = run_presets_cli("--resolve", "--json", "--config", str(self.cfg))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["minutes"], 10)

    def test_resolve_preset_flag_protects_preset_fields_from_old_config(self):
        self.cfg.write_text(json.dumps({"minutes": 10}), encoding="utf-8")
        res = run_presets_cli("--resolve", "--preset", "low_vram", "--json", "--config", str(self.cfg))
        self.assertEqual(res.returncode, 0, res.stderr)
        eff = json.loads(res.stdout)
        self.assertEqual(eff["preset"], "low_vram")
        # preset wins over the stale config value
        self.assertEqual(eff["minutes"], 25)
        self.assertEqual(eff["context"], 32768)

    def test_resolve_unknown_preset_falls_back_to_default(self):
        res = run_presets_cli("--resolve", "--preset", "no_such_preset", "--json",
                              "--config", str(self.tmp / "missing.json"))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["preset"], "coding_balanced")

    def test_resolve_broken_json_config_uses_defaults(self):
        self.cfg.write_text("{broken json!!", encoding="utf-8")
        res = run_presets_cli("--resolve", "--json", "--config", str(self.cfg))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["preset"], "coding_balanced")

    def test_cli_priority_in_resolve_effective_settings(self):
        # Python-level priority check: cli_overrides > preset > config
        cfg = {"preset": "low_vram", "minutes": 10}
        eff = mp.resolve_effective_settings(cfg, preset_override="deep_debug",
                                            cli_overrides={"minutes": 3})
        self.assertEqual(eff["preset"], "deep_debug")
        self.assertEqual(eff["minutes"], 3)  # explicit CLI wins over preset
        eff2 = mp.resolve_effective_settings({"minutes": 10}, cli_overrides={"minutes": 4})
        self.assertEqual(eff2["minutes"], 4)


# --------------------------------------------------------------------------
# 3. lclaude.ps1 informational commands on an isolated config
# --------------------------------------------------------------------------


class TestLclaudePs1Commands(TmpConfigMixin, unittest.TestCase):
    def test_presets_command(self):
        res = run_powershell_file(LCLAUDE_PS1, ["--presets"], self.cfg_env())
        self.assertEqual(res.returncode, 0, res.stderr)
        for name in ("low_vram", "coding_balanced", "max_context"):
            self.assertIn(name, res.stdout)

    def test_models_command(self):
        res = run_powershell_file(LCLAUDE_PS1, ["--models"], self.cfg_env())
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("qwen3.8-flash-next", res.stdout)
        self.assertIn("qwen4-35b-a3b", res.stdout)

    def test_config_show_on_empty_config(self):
        res = run_powershell_file(LCLAUDE_PS1, ["--config", "--show"], self.cfg_env())
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("coding_balanced", res.stdout)  # default preset
        self.assertIn("Конфигурация", res.stdout)

    def test_config_show_reflects_configured_preset(self):
        self.write_cfg({"preset": "deep_debug"})
        res = run_powershell_file(LCLAUDE_PS1, ["--config", "--show"], self.cfg_env())
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("deep_debug", res.stdout)

    def test_preset_without_value_errors(self):
        res = run_powershell_file(LCLAUDE_PS1, ["--preset"], self.cfg_env())
        self.assertNotEqual(res.returncode, 0)
        self.assertTrue(("пресет" in res.stdout) or ("--preset" in (res.stdout + res.stderr)))


# --------------------------------------------------------------------------
# 4. --no-commit / --preset wiring in lclaude_cycle.ps1 and lclaude.ps1
# --------------------------------------------------------------------------


class TestCycleFlagsWiring(unittest.TestCase):
    def test_cycle_script_params_contain_no_commit_and_preset(self):
        script = (
            "$t=$null;$e=$null;"
            f"$ast=[System.Management.Automation.Language.Parser]::ParseFile('{str(LCLAUDE_CYCLE_PS1)}',[ref]$t,[ref]$e);"
            "$names=$ast.ParamBlock.Parameters.Name.VariablePath.UserPath;"
            "$names -join ','"
        )
        res = run_powershell_command(script)
        self.assertEqual(res.returncode, 0, res.stderr)
        params = res.stdout.strip().split(",")
        self.assertIn("NoCommit", params)
        self.assertIn("Preset", params)
        # backward compatibility with v1.0.0 flags
        for legacy in ("Mode", "Minutes", "WarnBefore", "CtxLeft", "IdleTimeoutMin",
                       "MaxCycles", "PauseSeconds", "Prompt", "PromptFile"):
            self.assertIn(legacy, params)

    def test_cycle_script_guards_commit_when_no_commit(self):
        text = LCLAUDE_CYCLE_PS1.read_text(encoding="utf-8")
        self.assertIn("--no-commit: автокоммит", text)
        # the guard must sit at the very start of Invoke-GitCycleCommit
        idx_fn = text.index("function Invoke-GitCycleCommit")
        idx_guard = text.index("if (-not $AutoCommit)", idx_fn)
        self.assertLess(idx_guard, idx_fn + 400)
        self.assertIn("$env:LCYCLE_WRAP_EFFORT = \"low\"", text)
        self.assertIn("$env:LCYCLE_WRAP_BUDGET = \"2000\"", text)

    def test_cycle_script_uses_presets_bridge(self):
        text = LCLAUDE_CYCLE_PS1.read_text(encoding="utf-8")
        self.assertIn("Invoke-ResolveSettings", text)
        self.assertIn("--resolve", text)
        self.assertIn("$env:LCLAUDE_CONFIG", text)

    def test_lclaude_ps1_forwards_no_commit_and_preset_to_cycle(self):
        text = LCLAUDE_PS1.read_text(encoding="utf-8")
        self.assertIn('$cycleParams["NoCommit"] = $true', text)
        self.assertIn('$cycleParams["Preset"] = $presetName', text)
        # legacy flags still forwarded
        for legacy in ('--minutes', '--warn-before', '--ctx-left', '--max-cycles',
                       '--pause', '--prompt-file'):
            self.assertIn(legacy, text)


if __name__ == "__main__":
    unittest.main()