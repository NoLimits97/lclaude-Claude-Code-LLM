#!/usr/bin/env python3
"""Stage 6 tests: Claude Code CLI auto-install, v1.0.0 backward compatibility
and start_basalt.bat --fit-max-tokens guarantees.

Fully mocked / isolated: no real network, no real CLI installs, no user
profile. PowerShell checks use temporary LCLAUDE_CONFIG / USERPROFILE / PATH.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

PKG_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = PKG_DIR / "src"
for p in (str(SRC_DIR), str(PKG_DIR), str(PKG_DIR / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

import basalt_setup as bs  # noqa: E402
import install as inst  # noqa: E402
import model_presets as mp  # noqa: E402
from test_cli_integration import (  # noqa: E402
    LCLAUDE_CYCLE_PS1,
    LCLAUDE_PS1,
    run_powershell_command,
    run_powershell_file,
)
from test_installer import run_install  # noqa: E402

# Exact v1.0.0 config shape written by `git show main:install.py`:
#   cfg = {"base_url", "auth_token", "model", "python_exe", "server_bat", "monochrome"}
V1_CONFIG = {
    "base_url": "http://127.0.0.1:9090",
    "auth_token": "legacy-token",
    "model": "my-legacy-model",
    "python_exe": "C:/OldPython/python.exe",
    "server_bat": "D:/Basalt/start server.bat",
    "monochrome": False,
}

# Minimal Windows env for isolated PowerShell runs (no python, no claude in PATH)
MINIMAL_PATH = r"C:\Windows\System32"


def claude_mocks(found: str | None = None) -> dict:
    """Default mock for bs.find_claude_exe (install stays a separate kwarg)."""
    return {"find_claude_exe": {"return_value": found}}


def install_result(ok: bool = True, method: str = "native", exe: str | None = None) -> dict:
    return {
        "ok": ok,
        "method": method,
        "exe": exe,
        "error": None if ok else "симуляция сбоя сети при установке",
        "instructions": bs.CLAUDE_MANUAL_INSTRUCTIONS,
    }


# Download stubs: interactive wizard tests must never touch the network.
NO_NET_MODEL = {"download_model_pack": {"return_value": {"ok": False, "path": None, "url": None, "error": "тест: загрузка отключена"}}}
NO_NET_ENGINE = {"download_basalt_release": {"return_value": {
    "ok": False, "engine": "basalt-ada", "exe": None, "zip": None,
    "error": "тест: загрузка движка отключена", "page": "https://example.test",
}}}


# --------------------------------------------------------------------------
# 1. Claude Code CLI detection
# --------------------------------------------------------------------------


class TestFindClaudeExe(unittest.TestCase):
    def test_finds_via_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "claude.exe"
            fake.write_bytes(b"MZ")
            with mock.patch.object(bs.shutil, "which", return_value=str(fake)):
                exe = bs.find_claude_exe(home=tmp)
            self.assertIsNotNone(exe)
            self.assertTrue(exe.endswith("claude.exe"))

    def test_falls_back_to_local_bin(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            bin_dir = home / ".local" / "bin"
            bin_dir.mkdir(parents=True)
            (bin_dir / "claude.exe").write_bytes(b"MZ")
            with mock.patch.object(bs.shutil, "which", return_value=None):
                exe = bs.find_claude_exe(home=home)
            self.assertIsNotNone(exe)
            self.assertIn(".local", exe.replace("\\", "/"))

    def test_not_found_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs.shutil, "which", return_value=None):
                self.assertIsNone(bs.find_claude_exe(home=tmp))

    def test_explicit_path_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "claude.exe"
            fake.write_bytes(b"MZ")
            with mock.patch.object(bs.shutil, "which", return_value=None):
                exe = bs.find_claude_exe(explicit=str(fake), home=tmp)
            self.assertEqual(str(fake.resolve()), str(Path(exe).resolve()))


# --------------------------------------------------------------------------
# 2. Claude Code CLI mock-install (native / winget / failures)
# --------------------------------------------------------------------------


class TestInstallClaudeCodeCli(unittest.TestCase):
    def test_native_method_runs_official_installer_and_rechecks(self):
        calls = []

        def fake_run(cmd, timeout=bs.CLAUDE_INSTALL_TIMEOUT):
            calls.append([str(c) for c in cmd])
            return 0, ""

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".local" / "bin").mkdir(parents=True)
            (home / ".local" / "bin" / "claude.exe").write_bytes(b"MZ")
            with mock.patch.object(bs, "run_command", side_effect=fake_run), \
                 mock.patch.object(bs.shutil, "which", return_value=None):
                res = bs.install_claude_code_cli("native", home=home)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["method"], "native")
            self.assertTrue(res["exe"].endswith("claude.exe"))
            # official PowerShell installer from the verified SPEC.md URL
            self.assertIn("powershell", calls[0][0].lower())
            self.assertTrue(any(bs.CLAUDE_NATIVE_INSTALLER_URL in c for c in calls[0]))
            self.assertTrue(any("irm" in c and "iex" in c for c in calls[0]))

    def test_winget_method_uses_verified_package_id(self):
        calls = []

        def fake_run(cmd, timeout=bs.CLAUDE_INSTALL_TIMEOUT):
            calls.append([str(c) for c in cmd])
            return 0, ""

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".local" / "bin").mkdir(parents=True)
            (home / ".local" / "bin" / "claude.exe").write_bytes(b"MZ")
            with mock.patch.object(bs, "run_command", side_effect=fake_run), \
                 mock.patch.object(bs.shutil, "which", return_value=None):
                res = bs.install_claude_code_cli("winget", home=home)
            self.assertTrue(res["ok"], res)
            self.assertEqual(calls[0][:2], ["winget", "install"])
            self.assertIn(bs.CLAUDE_WINGET_ID, calls[0])

    def test_unknown_method_returns_structured_error(self):
        res = bs.install_claude_code_cli("brew")
        self.assertFalse(res["ok"])
        self.assertIn("Неизвестный способ", res["error"])

    def test_network_or_policy_failure_has_manual_instructions_no_raise(self):
        with mock.patch.object(bs, "run_command", return_value=(1, "irm : не удалось подключиться")):
            res = bs.install_claude_code_cli("native")
        self.assertFalse(res["ok"])
        self.assertIn("ошибкой", res["error"])
        self.assertIn(bs.CLAUDE_NATIVE_INSTALLER_URL, res["instructions"])
        self.assertIn(bs.CLAUDE_WINGET_ID, res["instructions"])

    def test_missing_winget_binary_is_structured(self):
        with mock.patch.object(bs, "run_command", return_value=(127, "Команда не найдена: winget")):
            res = bs.install_claude_code_cli("winget")
        self.assertFalse(res["ok"])
        self.assertIn("winget", res["error"])

    def test_success_but_exe_still_missing_explains_new_terminal(self):
        with mock.patch.object(bs, "run_command", return_value=(0, "")), \
             mock.patch.object(bs, "find_claude_exe", return_value=None):
            res = bs.install_claude_code_cli("native")
        self.assertFalse(res["ok"])
        self.assertIn("claude.exe всё ещё не найден", res["error"])

    def test_run_command_timeout_is_structured(self):
        import subprocess as sp

        with mock.patch.object(bs.subprocess, "run", side_effect=sp.TimeoutExpired("cmd", 1)):
            rc, out = bs.run_command(["whatever"], timeout=1)
        self.assertEqual(rc, 124)
        self.assertIn("Таймаут", out)


# --------------------------------------------------------------------------
# 3. Wizard wiring: install only on request, flags, non-interactive safety
# --------------------------------------------------------------------------


class TestWizardClaudeStep(unittest.TestCase):
    def _argv(self, root: Path, *extra: str) -> list[str]:
        return ["--no-path", "--install-dir", str(root), *extra]

    def test_already_installed_skips_all_questions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            rc, out = run_install(
                self._argv(root, "--non-interactive", "--skip-download"),
                find_claude_exe={"return_value": r"C:\Users\x\.local\bin\claude.exe"},
                install_claude_code_cli={"side_effect": AssertionError("must not install")},
            )
            self.assertEqual(rc, 0, out)
            self.assertIn("Claude Code CLI", out)

    def test_interactive_user_declines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            rc, out = run_install(
                self._argv(root),
                inputs=["n"] + [""] * 20,  # first question = install Claude Code CLI? -> n
                gpu=None,
                **claude_mocks(),
                find_basalt_exe=lambda *a, **k: None,
                **NO_NET_MODEL,
                **NO_NET_ENGINE,
            )
            self.assertEqual(rc, 0, out)
            self.assertIn("Пропущено", out)
            self.assertIn(bs.CLAUDE_NATIVE_INSTALLER_URL, out)  # manual instructions shown

    def test_interactive_user_picks_native(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            rc, out = run_install(
                self._argv(root),
                inputs=["y", "1"] + [""] * 20,  # yes -> method [1] native -> rest defaults
                gpu=None,
                **claude_mocks(),
                install_claude_code_cli={"return_value": install_result(True, "native", r"C:\u\.local\bin\claude.exe")},
                find_basalt_exe=lambda *a, **k: None,
                **NO_NET_MODEL,
                **NO_NET_ENGINE,
            )
            self.assertEqual(rc, 0, out)
            self.assertIn("Установка Claude Code CLI (native)", out)

    def test_interactive_user_picks_winget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            rc, out = run_install(
                self._argv(root),
                inputs=["y", "2"] + [""] * 20,
                gpu=None,
                **claude_mocks(),
                install_claude_code_cli={"return_value": install_result(True, "winget", r"C:\u\.local\bin\claude.exe")},
                find_basalt_exe=lambda *a, **k: None,
                **NO_NET_MODEL,
                **NO_NET_ENGINE,
            )
            self.assertEqual(rc, 0, out)
            self.assertIn("(winget)", out)

    def test_install_failure_keeps_install_completed_with_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            rc, out = run_install(
                self._argv(root),
                inputs=["y", "1"] + [""] * 20,
                gpu=None,
                **claude_mocks(),
                install_claude_code_cli={"return_value": install_result(False)},
                find_basalt_exe=lambda *a, **k: None,
                **NO_NET_MODEL,
                **NO_NET_ENGINE,
            )
            self.assertEqual(rc, 0, out)  # install never dies because of claude
            self.assertIn("Не удалось установить Claude Code CLI", out)
            self.assertIn(bs.CLAUDE_WINGET_ID, out)  # manual instructions

    def test_skip_download_non_interactive_does_not_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            rc, out = run_install(
                self._argv(root, "--non-interactive", "--skip-download"),
                gpu=None,
                **claude_mocks(found=None),
                install_claude_code_cli={"side_effect": AssertionError("must not install")},
            )
            self.assertEqual(rc, 0, out)
            self.assertIn("Claude Code CLI не найден", out)

    def test_skip_claude_install_flag_suppresses_questions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            rc, out = run_install(
                self._argv(root, "--skip-claude-install"),
                inputs=[""] * 20,  # any stray prompt would consume these; must not happen
                gpu=None,
                **claude_mocks(),
                install_claude_code_cli={"side_effect": AssertionError("must not install")},
                find_basalt_exe=lambda *a, **k: None,
                **NO_NET_MODEL,
                **NO_NET_ENGINE,
            )
            self.assertEqual(rc, 0, out)
            self.assertIn("--skip-claude-install", out)

    def test_explicit_install_claude_flag_works_non_interactive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            res = {"ok": True, "method": "winget", "exe": r"C:\u\.local\bin\claude.exe",
                   "error": None, "instructions": ""}
            rc, out = run_install(
                self._argv(root, "--non-interactive", "--install-claude", "winget"),
                gpu=None,
                **claude_mocks(),
                install_claude_code_cli={"return_value": res},
                **NO_NET_MODEL,  # no --skip-download: the catalog model download is stubbed
            )
            self.assertEqual(rc, 0, out)
            self.assertIn("Установка Claude Code CLI (winget)", out)


# --------------------------------------------------------------------------
# 4. v1.0.0 config compatibility (exact legacy shape)
# --------------------------------------------------------------------------


class TestLegacyConfigCompat(unittest.TestCase):
    def test_v1_config_resolves_without_losing_user_paths(self):
        eff = mp.resolve_effective_settings(dict(V1_CONFIG))
        self.assertEqual(eff["base_url"], "http://127.0.0.1:9090")
        self.assertEqual(eff["model"], "my-legacy-model")
        self.assertEqual(eff["auth_token"], "legacy-token")
        self.assertEqual(eff["server_bat"], "D:/Basalt/start server.bat")
        self.assertFalse(eff["monochrome"])
        # missing v2 fields are filled from the default preset, no crash
        self.assertEqual(eff["preset"], mp.DEFAULT_PRESET)
        self.assertEqual(eff["engine"], mp.DEFAULT_ENGINE)
        self.assertGreater(eff["ctx_left"], 0)

    def test_missing_config_uses_safe_defaults(self):
        eff = mp.resolve_effective_settings(None)
        self.assertEqual(eff["base_url"], "http://127.0.0.1:8080")
        self.assertEqual(eff["model"], mp.MODEL_CATALOG[mp.DEFAULT_MODEL_ID]["model_id"])
        self.assertTrue(eff["monochrome"])

    def test_load_config_reads_v1_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "lclaude.json"
            p.write_text(json.dumps(V1_CONFIG), encoding="utf-8")
            cfg = mp.load_config(p)
            self.assertEqual(cfg, V1_CONFIG)

    def test_upgrade_v1_install_keeps_user_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "домашняя папка"
            claude_dir = root / ".claude"
            claude_dir.mkdir(parents=True)
            (claude_dir / "lclaude.json").write_text(json.dumps(V1_CONFIG), encoding="utf-8")
            argv = ["--non-interactive", "--skip-download", "--no-path", "--install-dir", str(root)]
            rc, out = run_install(argv, gpu=None, **claude_mocks(found=r"C:\u\.local\bin\claude.exe"))
            self.assertEqual(rc, 0, out)
            cfg = json.loads((claude_dir / "lclaude.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["version"], 2)
            # user values from v1.0.0 survive the upgrade untouched
            self.assertEqual(cfg["base_url"], "http://127.0.0.1:9090")
            self.assertEqual(cfg["model"], "my-legacy-model")
            self.assertEqual(cfg["auth_token"], "legacy-token")
            self.assertEqual(cfg["server_bat"], "D:/Basalt/start server.bat")
            self.assertFalse(cfg["monochrome"])
            # local profile settings follow the legacy server URL too
            local = json.loads(
                (claude_dir / "lclaude-local.settings.json").read_text(encoding="utf-8")
            )
            self.assertEqual(local["env"]["ANTHROPIC_BASE_URL"], "http://127.0.0.1:9090")
            self.assertNotIn("NO_COLOR", local["env"])  # monochrome=False honoured


# --------------------------------------------------------------------------
# 5. start_basalt.bat always carries --fit-max-tokens
# --------------------------------------------------------------------------


class TestFitMaxTokens(unittest.TestCase):
    def test_generator_includes_fit_max_tokens_without_settings(self):
        content = bs.generate_start_basalt_bat(r"C:\B\bin\basalt.exe", r"M\m.basalt")
        self.assertIn("--fit-max-tokens", content)

    def test_generator_includes_fit_max_tokens_with_full_preset(self):
        settings = {"context": 65536, "kv_cache": "k8v4",
                    "reasoning_effort": "low", "reasoning_budget": 2500}
        content = bs.generate_start_basalt_bat(r"C:\B\basalt.exe", r"M\m.basalt", settings)
        self.assertIn("--fit-max-tokens", content)
        self.assertIn("--max-context 65536", content)

    def test_install_generated_bat_has_fit_max_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "тест"
            exe = Path(tmp) / "basalt.exe"
            exe.write_bytes(b"MZ")
            model = Path(tmp) / "My Model.basalt"  # path with spaces -> must stay quoted
            model.write_bytes(b"x")
            argv = ["--non-interactive", "--no-path",
                    "--install-dir", str(root), "--basalt-exe", str(exe)]
            rc, out = run_install(
                argv,
                gpu=None,
                **claude_mocks(found=r"C:\u\claude.exe"),
                find_basalt_exe=lambda *a, **k: str(exe),
                download_model_pack={"return_value": {
                    "ok": True, "path": str(model), "url": "u", "error": None,
                }},
            )
            self.assertEqual(rc, 0, out)
            bat = root / ".claude" / "start_basalt.bat"
            self.assertTrue(bat.is_file(), out)
            text = bat.read_text(encoding="utf-8")
            self.assertIn("--fit-max-tokens", text)
            self.assertIn("serve", text)
            self.assertIn(str(model), text)  # model path with a space survives


# --------------------------------------------------------------------------
# 6. Legacy CLI flags / soft fallback without python (isolated PowerShell)
# --------------------------------------------------------------------------


class TestLegacyCliCompat(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="lclaude_legacy_")
        self.tmp = Path(self._tmp.name)
        self.cfg = self.tmp / "lclaude.json"
        self.addCleanup(self._tmp.cleanup)

    def _v1_env(self) -> dict:
        self.cfg.write_text(json.dumps(V1_CONFIG, ensure_ascii=False), encoding="utf-8")
        return {
            "LCLAUDE_CONFIG": str(self.cfg),
            "USERPROFILE": str(self.tmp),
            "PATH": MINIMAL_PATH,  # no python, no claude inside the child process
        }

    def test_lclaude_ps1_reads_v1_config_without_python(self):
        # python is unavailable -> soft fallback to the raw v1.0.0 config
        res = run_powershell_file(LCLAUDE_PS1, ["--config", "--show"], self._v1_env())
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("эффективные настройки недоступны", res.stdout)
        self.assertIn("http://127.0.0.1:9090", res.stdout)  # legacy base_url kept

    def test_lclaude_ps1_presets_errors_gracefully_without_python(self):
        res = run_powershell_file(LCLAUDE_PS1, ["--presets"], self._v1_env())
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Python", res.stdout + res.stderr)

    def test_lclaude_ps1_parses_all_legacy_flags(self):
        text = LCLAUDE_PS1.read_text(encoding="utf-8")
        for legacy in ('"--cycle"', '"-c"', '"-n"', '"--normal"', '"-l"', '"--local"',
                       '"-lm"', '"--local-mcp"'):
            self.assertIn(legacy, text)
        for fwd in ("--minutes", "--warn-before", "--ctx-left", "--max-cycles",
                    "--pause", "--prompt", "--prompt-file", "--idle-timeout"):
            self.assertIn(fwd, text)

    def test_cycle_script_accepts_all_legacy_params(self):
        script = (
            "$t=$null;$e=$null;"
            f"$ast=[System.Management.Automation.Language.Parser]::ParseFile('{str(LCLAUDE_CYCLE_PS1)}',[ref]$t,[ref]$e);"
            "$names=$ast.ParamBlock.Parameters.Name.VariablePath.UserPath;"
            "$names -join ','"
        )
        res = run_powershell_command(script)
        self.assertEqual(res.returncode, 0, res.stderr)
        params = res.stdout.strip().split(",")
        for legacy in ("Mode", "Minutes", "WarnBefore", "CtxLeft", "IdleTimeoutMin",
                       "MaxCycles", "PauseSeconds", "Prompt", "PromptFile"):
            self.assertIn(legacy, params)

    def test_cycle_script_binds_legacy_flags_and_exits_gracefully(self):
        # isolated USERPROFILE + empty PATH -> claude.exe is not found, so the
        # script must exit cleanly AFTER binding every legacy parameter
        env = {
            "USERPROFILE": str(self.tmp),
            "PATH": MINIMAL_PATH,
            "LCLAUDE_CONFIG": str(self.tmp / "absent.json"),
        }
        res = run_powershell_file(
            LCLAUDE_CYCLE_PS1,
            ["-Mode", "local", "-Minutes", "25", "-WarnBefore", "6", "-CtxLeft", "8000",
             "-MaxCycles", "2", "-PauseSeconds", "1", "-Prompt", "legacy check"],
            env,
        )
        self.assertEqual(res.returncode, 1)  # clean exit, no ParameterBindingException
        blob = res.stdout + res.stderr
        self.assertIn("claude.exe не найден", blob)
        self.assertNotIn("ParameterBindingException", blob)
        self.assertNotIn("MissingArgument", blob)


# --------------------------------------------------------------------------
# 7. uninstall.bat removes both legacy and new files, guards the rest
# --------------------------------------------------------------------------


class TestUninstallLegacyCoverage(unittest.TestCase):
    def setUp(self):
        self.text = (PKG_DIR / "uninstall.bat").read_text(encoding="utf-8", errors="replace").lower()

    def test_removes_legacy_v1_files(self):
        for f in ("lclaude.cmd", "lclaude.ps1", "lclaude_cycle.ps1", "lclaude.json",
                  "lclaude-local.settings.json", "lclaude-local-mcp.settings.json",
                  "cycle_hook.py", "cycle_system_prompt.md"):
            self.assertIn(f, self.text)

    def test_removes_new_files(self):
        for f in ("model_presets.py", "basalt_setup.py", "start_basalt.bat"):
            self.assertIn(f, self.text)

    def test_never_removes_user_settings_json_directly(self):
        # the user's own .claude\settings.json must never be a deletion target
        # (lclaude-local.settings.json is an installed file and IS removed)
        self.assertNotIn(r".claude\settings.json", self.text)

    def test_big_files_gated_by_confirmation(self):
        self.assertIn("remove_big", self.text)
        self.assertIn("models", self.text)


if __name__ == "__main__":
    unittest.main()