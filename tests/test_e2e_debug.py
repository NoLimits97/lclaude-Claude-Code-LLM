#!/usr/bin/env python3
"""Stage 5 end-to-end / boundary regression tests.

Covers the full review checklist from SPEC.md (Stage 5):
  * a complete `install.py --non-interactive --skip-download` run into a
    temporary directory whose name contains spaces AND cyrillic characters;
  * idempotent re-run over an already-installed lclaude (user fields survive);
  * v1.0.0-style and broken configs (backward compatibility, soft fallback);
  * start_basalt.bat generation with spaces/cyrillic in paths;
  * simulated network failures (URLError, HTTP 403/404, corrupt ZIP) for the
    Basalt engine and the Qwen3.8-Flash-Next model pack — the installer never
    raises, never leaves `.part` litter, and always explains the fallback;
  * extreme context values for `compute_ctx_left` and the strict
    CLI > config > preset > defaults priority;
  * `model_presets.py --resolve` / `lclaude.ps1 --config --show` on broken and
    legacy configs;
  * uninstall.bat hygiene (removes the new src files, never touches
    settings.json, removes big downloads only after confirmation).

Fully mocked: no real network, no real registry writes, no user profile.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = PKG_DIR / "src"
for p in (str(SRC_DIR), str(PKG_DIR), str(PKG_DIR / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

import basalt_setup as bs  # noqa: E402
import model_presets as mp  # noqa: E402
from test_cli_integration import (  # noqa: E402
    LCLAUDE_PS1,
    run_presets_cli,
    run_powershell_file,
)
from test_installer import (  # noqa: E402
    RELEASE_JSON,
    FakeResp,
    make_zip_bytes,
    routing_http_open,
    run_install,
)
from unittest import mock  # noqa: E402


# --------------------------------------------------------------------------
# 1. Full install into a cyrillic + space path (end-to-end)
# --------------------------------------------------------------------------


class TestFullInstallE2E(unittest.TestCase):
    def _base_argv(self, root: Path) -> list[str]:
        return ["--non-interactive", "--skip-download", "--no-path", "--install-dir", str(root)]

    def test_full_install_cyrillic_space_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "тест lclaude"
            rc, out = run_install(self._base_argv(root))
            self.assertEqual(rc, 0, out)

            bin_dir = root / ".local" / "bin"
            claude = root / ".claude"
            for f in ("lclaude.cmd", "lclaude.ps1", "lclaude_cycle.ps1",
                      "model_presets.py", "basalt_setup.py"):
                self.assertTrue((bin_dir / f).is_file(), f"missing {f}")
            for f in ("lclaude.json", "lclaude-local.settings.json",
                      "lclaude-local-mcp.settings.json", "cycle_hook.py",
                      "cycle_system_prompt.md", "model_presets.py", "basalt_setup.py"):
                self.assertTrue((claude / f).is_file(), f"missing {f}")

            # PowerShell scripts must be copied with a UTF-8 BOM (Windows PS 5.1)
            for f in ("lclaude.ps1", "lclaude_cycle.ps1"):
                self.assertTrue((bin_dir / f).read_bytes().startswith(b"\xef\xbb\xbf"), f)

            cfg = json.loads((claude / "lclaude.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["version"], 2)
            self.assertEqual(cfg["preset"], mp.DEFAULT_PRESET)
            self.assertEqual(cfg["engine"], "basalt-ada")
            self.assertEqual(cfg["context"], mp.PRESETS[mp.DEFAULT_PRESET].context)
            self.assertGreater(cfg["ctx_left"], 0)
            self.assertLess(cfg["ctx_left"], cfg["context"])
            self.assertEqual(cfg["base_url"], "http://127.0.0.1:8080")
            self.assertTrue(cfg["python_exe"])

            # no .part litter anywhere (config is written atomically via rename)
            self.assertEqual(list(claude.rglob("*.part")), [])
            self.assertEqual(list(bin_dir.rglob("*.part")), [])

    def test_install_never_touches_settings_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            (root / ".claude").mkdir(parents=True)
            marker = '{"marker": "do not touch"}'
            settings = root / ".claude" / "settings.json"
            settings.write_text(marker, encoding="utf-8")
            rc, _ = run_install(self._base_argv(root))
            self.assertEqual(rc, 0)
            self.assertEqual(settings.read_text(encoding="utf-8"), marker)

    def test_idempotent_rerun_preserves_user_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            argv = self._base_argv(root)
            self.assertEqual(run_install(argv)[0], 0)
            cfg_path = root / ".claude" / "lclaude.json"
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["no_commit"] = True
            cfg["base_url"] = "http://127.0.0.1:9999"
            cfg["auth_token"] = "secret-token"
            cfg["python_exe"] = "C:/custom/python.exe"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            rc, _ = run_install(argv)  # second run over the same install
            self.assertEqual(rc, 0)
            cfg2 = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertTrue(cfg2["no_commit"])
            self.assertEqual(cfg2["base_url"], "http://127.0.0.1:9999")
            self.assertEqual(cfg2["auth_token"], "secret-token")
            # python_exe is intentionally refreshed to the interpreter running
            # install.py on every run (sys.executable), not preserved verbatim
            self.assertEqual(cfg2["python_exe"], sys.executable)
            self.assertEqual(cfg2["version"], 2)
            # local settings follow the custom base url too
            local = json.loads(
                (root / ".claude" / "lclaude-local.settings.json").read_text(encoding="utf-8")
            )
            self.assertEqual(local["env"]["ANTHROPIC_BASE_URL"], "http://127.0.0.1:9999")

    def test_legacy_v1_config_is_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            (root / ".claude").mkdir(parents=True)
            (root / ".claude" / "lclaude.json").write_text(
                json.dumps({"model": "old-model", "base_url": "http://127.0.0.1:9000"}),
                encoding="utf-8",
            )
            rc, _ = run_install(self._base_argv(root))
            self.assertEqual(rc, 0)
            cfg = json.loads((root / ".claude" / "lclaude.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["version"], 2)
            self.assertEqual(cfg["base_url"], "http://127.0.0.1:9000")  # user value kept
            self.assertEqual(cfg["model"], "old-model")
            self.assertEqual(cfg["preset"], mp.DEFAULT_PRESET)
            self.assertGreater(cfg["ctx_left"], 0)

    def test_broken_json_config_falls_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            (root / ".claude").mkdir(parents=True)
            (root / ".claude" / "lclaude.json").write_text("{ broken json !!", encoding="utf-8")
            rc, _ = run_install(self._base_argv(root))
            self.assertEqual(rc, 0)
            cfg = json.loads((root / ".claude" / "lclaude.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["version"], 2)
            self.assertEqual(cfg["preset"], mp.DEFAULT_PRESET)
            self.assertEqual(cfg["base_url"], "http://127.0.0.1:8080")


# --------------------------------------------------------------------------
# 2. start_basalt.bat with spaces + cyrillic in the install path
# --------------------------------------------------------------------------


class TestStartBatE2E(unittest.TestCase):
    def test_start_bat_generated_for_cyrillic_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "тест lclaude"
            exe_dir = Path(tmp) / "Basalt 4090 тест" / "bin"
            exe_dir.mkdir(parents=True)
            exe = exe_dir / "basalt.exe"
            exe.write_bytes(b"MZ")
            models_dir = Path(tmp) / "модели"
            models_dir.mkdir()
            model_file = models_dir / "Моя модель 35B.basalt"
            model_file.write_bytes(b"\x00fake")

            (root / ".claude").mkdir(parents=True)
            (root / ".claude" / "lclaude.json").write_text(
                json.dumps({"model_path": str(model_file)}), encoding="utf-8"
            )

            argv = ["--non-interactive", "--skip-download", "--no-path", "--install-dir", str(root)]
            rc, out = run_install(argv, find_basalt_exe=lambda *a, **k: str(exe))
            self.assertEqual(rc, 0, out)

            bat = root / ".claude" / "start_basalt.bat"
            self.assertTrue(bat.is_file(), out)
            raw = bat.read_bytes()
            self.assertIn(b"\r\n", raw)  # CRLF for cmd.exe
            text = bat.read_text(encoding="utf-8")
            self.assertIn(f'"{exe}" serve "{model_file}"', text)
            # preset flags of the default preset are wired into the bat
            p = mp.PRESETS[mp.DEFAULT_PRESET]
            self.assertIn(f"--max-context {p.context}", text)
            self.assertIn(f"--kv {p.kv_cache}", text)
            self.assertIn(f"--reasoning-effort {p.reasoning_effort}", text)
            self.assertIn(f"--reasoning-budget-tokens {p.reasoning_budget}", text)
            self.assertIn("chcp 65001", text)  # UTF-8 code page for cyrillic paths

            cfg = json.loads((root / ".claude" / "lclaude.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["model_path"], str(model_file))
            self.assertEqual(cfg["server_bat"], str(bat))
            self.assertEqual(list((root / ".claude").glob("*.part")), [])

    def test_no_bat_without_basalt_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            (root / ".claude").mkdir(parents=True)
            (root / ".claude" / "lclaude.json").write_text(
                json.dumps({"model_path": "C:/models/x.basalt"}), encoding="utf-8"
            )
            argv = ["--non-interactive", "--skip-download", "--no-path", "--install-dir", str(root)]
            rc, out = run_install(argv)  # find_basalt_exe -> None
            self.assertEqual(rc, 0, out)
            self.assertFalse((root / ".claude" / "start_basalt.bat").exists())
            self.assertIn("start_basalt.bat не генерируется", out)


# --------------------------------------------------------------------------
# 3. Simulated network failures: engine download (no crash, no .part litter)
# --------------------------------------------------------------------------


class TestEngineDownloadFailureE2E(unittest.TestCase):
    def test_url_error_gives_manual_fallback_and_no_part(self):
        err = urllib.error.URLError("no internet")
        routes = {"https://api.github.com": err}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_basalt_release("basalt-ada", tmp)
            self.assertFalse(res["ok"])
            self.assertIn("releases/latest", res["error"])
            self.assertIn("https://github.com/KurrynDev13/Basalt-Ada/releases/latest", res["error"])
            self.assertIn("Ручная установка", res["error"])
            self.assertIsNone(res["exe"])
            self.assertEqual(list(Path(tmp).rglob("*.part")), [])

    def test_http_403_on_zip_gives_manual_fallback_and_no_part(self):
        err = urllib.error.HTTPError("https://github.test/dl/win-x64.zip", 403, "forbidden", {}, None)
        routes = {
            "https://api.github.com": FakeResp(json.dumps(RELEASE_JSON).encode()),
            "https://github.test/dl/win-x64.zip": err,
        }
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_basalt_release("basalt-blackwell", tmp)
            self.assertFalse(res["ok"])
            self.assertIn("403", res["error"])
            self.assertIn("releases/latest", res["error"])
            self.assertIsNone(res["exe"])
            self.assertEqual(list(Path(tmp).rglob("*.part")), [])

    def test_corrupt_zip_reports_error_without_part_litter(self):
        routes = {
            "https://api.github.com": FakeResp(json.dumps(RELEASE_JSON).encode()),
            "https://github.test/dl/win-x64.zip": b"this is not a zip file at all",
        }
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_basalt_release("basalt-ampere", tmp)
            self.assertFalse(res["ok"])
            self.assertIn("ZIP", res["error"])
            self.assertIsNone(res["exe"])
            # the corrupt download was renamed out of .part before extraction
            self.assertEqual(list(Path(tmp).rglob("*.part")), [])

    def test_qwen38_model_pack_404_and_urlerror(self):
        # 404: HTTPError removes the .part file -> directory stays clean
        err404 = urllib.error.HTTPError("https://huggingface.co", 404, "not found", {}, None)
        with tempfile.TemporaryDirectory() as tmp:
            routes = {"https://huggingface.co": err404}
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_model_pack("qwen38-fn-iq4xs", tmp)
            self.assertFalse(res["ok"])
            self.assertIn("404", res["error"])
            self.assertEqual(list(Path(tmp).rglob("*")), [])

        # URLError on a fresh directory: no litter either
        errurl = urllib.error.URLError("timeout")
        with tempfile.TemporaryDirectory() as tmp:
            routes = {"https://huggingface.co": errurl}
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_model_pack("qwen38-fn-nvfp4", tmp)
            self.assertFalse(res["ok"])
            self.assertIn("Сетевая ошибка", res["error"])
            self.assertEqual(list(Path(tmp).rglob("*.part")), [])

    def test_urlerror_keeps_existing_part_for_resume(self):
        # A pre-existing .part (from an earlier interrupted run) must survive
        # a network failure so the next run can resume instead of restarting.
        errurl = urllib.error.URLError("dns failure")
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "Qwen4-35B-A3B-STQ-2.500bpw-8GB.basalt"
            part = dest.with_name(dest.name + ".part")
            part.write_bytes(b"PARTIALLY-DOWNLOADED")
            routes = {"https://huggingface.co": errurl}
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_model_pack("qwen4-stq-8gb", tmp)
            self.assertFalse(res["ok"])
            self.assertTrue(part.is_file())
            self.assertEqual(part.read_bytes(), b"PARTIALLY-DOWNLOADED")
            self.assertFalse(dest.exists())  # no truncated final file


# --------------------------------------------------------------------------
# 4. Boundary values: compute_ctx_left and settings priority
# --------------------------------------------------------------------------


class TestBoundaryValues(unittest.TestCase):
    def test_compute_ctx_left_extreme_contexts(self):
        cases = {
            16384: 7371,    # hard cap int(0.45*16384)-1 = 7371 wins over the 8000 floor
            32768: 8192,    # 25% within [8000, 24000], under the 45% cap
            45000: 11250,   # 25%, cap int(0.45*45000)-1 = 20249 not reached
            65536: 16384,   # 25%
            165000: 24000,  # 25% clamped by the 24000 ceiling
            262144: 24000,  # 25% clamped by the 24000 ceiling
        }
        for ctx, expected in cases.items():
            self.assertEqual(mp.compute_ctx_left(ctx), expected, f"ctx={ctx}")
            self.assertLess(mp.compute_ctx_left(ctx), int(ctx * 0.45))

    def test_compute_ctx_left_override_and_invalid(self):
        # explicit override wins but is still capped at the strict 45% bound
        self.assertEqual(mp.compute_ctx_left(16384, 20000), 7371)
        self.assertEqual(mp.compute_ctx_left(262144, 20000), 20000)
        # zero / negative / garbage contexts -> 0 (callers must handle it)
        for bad in (0, -1, -100000):
            self.assertEqual(mp.compute_ctx_left(bad), 0)
        self.assertEqual(mp.compute_ctx_left(None), 0)

    def test_resolve_priority_cli_over_config_over_preset(self):
        # config beats preset defaults; explicit CLI flags beat everything
        cfg = {"preset": "deep_debug", "minutes": 100, "warn_before": 200}
        eff = mp.resolve_effective_settings(cfg)
        self.assertEqual(eff["preset"], "deep_debug")
        self.assertEqual(eff["minutes"], 100)
        self.assertEqual(eff["warn_before"], 99)  # clamped to minutes - 1

        eff2 = mp.resolve_effective_settings(cfg, cli_overrides={"minutes": 5})
        self.assertEqual(eff2["minutes"], 5)
        self.assertEqual(eff2["warn_before"], 4)  # re-clamped after the CLI override

        # unknown preset falls back to the transparent default
        eff3 = mp.resolve_effective_settings({"preset": "no_such"})
        self.assertEqual(eff3["preset"], mp.DEFAULT_PRESET)


# --------------------------------------------------------------------------
# 5. Legacy / broken configs through the real CLIs
# --------------------------------------------------------------------------


class TestLegacyConfigCliE2E(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="lclaude_e2e_")
        self.tmp = Path(self._tmp.name)
        self.cfg = self.tmp / "lclaude.json"
        self.addCleanup(self._tmp.cleanup)

    def test_presets_cli_resolve_on_v1_and_broken_configs(self):
        # v1.0-style config: no "version", user minutes must survive
        self.cfg.write_text(
            json.dumps({"model": "old", "base_url": "http://127.0.0.1:9000", "minutes": 7}),
            encoding="utf-8",
        )
        res = run_presets_cli("--resolve", "--json", "--config", str(self.cfg))
        self.assertEqual(res.returncode, 0, res.stderr)
        eff = json.loads(res.stdout)
        self.assertEqual(eff["preset"], "coding_balanced")
        self.assertEqual(eff["minutes"], 7)
        self.assertEqual(eff["warn_before"], 6)  # clamped to minutes - 1

        # broken JSON: soft fallback to the default preset, rc 0
        self.cfg.write_text("{broken!!", encoding="utf-8")
        res = run_presets_cli("--resolve", "--json", "--config", str(self.cfg))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["preset"], "coding_balanced")

    def test_lclaude_ps1_config_show_survives_broken_config(self):
        self.cfg.write_text("{broken json !!", encoding="utf-8")
        res = run_powershell_file(LCLAUDE_PS1, ["--config", "--show"], {"LCLAUDE_CONFIG": str(self.cfg)})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("coding_balanced", res.stdout)


# --------------------------------------------------------------------------
# 6. uninstall.bat hygiene (static review of the script text)
# --------------------------------------------------------------------------


class TestUninstallScriptE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (PKG_DIR / "uninstall.bat").read_text(encoding="utf-8")

    def test_uninstall_removes_all_new_files(self):
        for target in (
            r"%USERPROFILE%\.local\bin\model_presets.py",
            r"%USERPROFILE%\.local\bin\basalt_setup.py",
            r"%USERPROFILE%\.claude\model_presets.py",
            r"%USERPROFILE%\.claude\basalt_setup.py",
            r"%USERPROFILE%\.claude\lclaude.json",
            r"%USERPROFILE%\.claude\lclaude-local.settings.json",
            r"%USERPROFILE%\.claude\cycle_hook.py",
            r"%USERPROFILE%\.local\bin\lclaude.cmd",
        ):
            self.assertRegex(
                self.text,
                re.compile(rf'del /q "{re.escape(target)}"'),
                f"uninstall.bat does not remove {target}",
            )

    def test_uninstall_keeps_user_settings_json(self):
        # the original ~/.claude/settings.json must never be deleted
        self.assertNotIn('.claude\\settings.json" 2>nul', self.text)
        self.assertIn("will NOT be touched", self.text)

    def test_uninstall_guards_big_files_behind_confirmation(self):
        # models/basalt are removed only after an explicit "y" answer
        self.assertIn("set /p REMOVE_BIG=", self.text)
        self.assertIn('if /i not "%REMOVE_BIG%"=="y" goto :done', self.text)
        guard_idx = self.text.index('if /i not "%REMOVE_BIG%"=="y" goto :done')
        rd_idx = self.text.index('rd /s /q "%LOCALAPPDATA%\\lclaude\\basalt"')
        self.assertLess(guard_idx, rd_idx)  # guard precedes any rd /s /q
        self.assertEqual(self.text.count("rd /s /q"), 3)


if __name__ == "__main__":
    unittest.main()