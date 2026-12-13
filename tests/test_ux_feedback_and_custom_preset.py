#!/usr/bin/env python3
"""Stage 7 tests: live progress bars (speed + ETA), exact Qwen4 quant descriptions
and the `[6] custom` preset. Fully mocked: no real network, no real downloads."""

from __future__ import annotations

import io
import json
import re
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

PKG_DIR = Path(__file__).resolve().parents[1]
for p in (str(PKG_DIR), str(PKG_DIR / "src"), str(PKG_DIR / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

import basalt_setup as bs  # noqa: E402
import model_presets as mp  # noqa: E402
from test_installer import (  # noqa: E402
    RELEASE_JSON,
    FakeResp,
    make_zip_bytes,
    routing_http_open,
    run_install,
)


# --------------------------------------------------------------------------
# Progress line / ETA / speed formatting
# --------------------------------------------------------------------------


class TestProgressFormatting(unittest.TestCase):
    def test_format_eta_minutes_and_hours(self):
        self.assertEqual(bs.format_eta(48 * 60 + 12), "48:12")
        self.assertEqual(bs.format_eta(62 * 60 + 3), "1:02:03")
        self.assertEqual(bs.format_eta(59.7), "00:59")

    def test_format_eta_unknown(self):
        self.assertEqual(bs.format_eta(None), "--:--")
        self.assertEqual(bs.format_eta(-1), "--:--")
        self.assertEqual(bs.format_eta(float("nan")), "--:--")

    def test_format_speed(self):
        self.assertEqual(bs.format_speed(16.2 * 1024 * 1024), "16.2 MB/s")
        self.assertEqual(bs.format_speed(None), "-- MB/s")
        self.assertEqual(bs.format_speed(0), "-- MB/s")
        self.assertEqual(bs.format_speed(float("nan")), "-- MB/s")

    def test_format_progress_line_known_total(self):
        total = 1000
        done = 423
        line = bs.format_progress_line(done, total, speed=None, eta=None)
        self.assertRegex(line, re.escape("[") + r"[█░]{20}" + re.escape("]"))
        self.assertIn("42.3%", line)
        self.assertIn("ETA --:--", line)
        self.assertIn("-- MB/s", line)
        # GiB column is present (small values -> 0.0 GiB)
        self.assertIn("GiB", line)

    def test_format_progress_line_label_and_full(self):
        line = bs.format_progress_line(100, 100, speed=1024 * 1024, eta=5, label="Модель")
        self.assertTrue(line.startswith("Модель: ["))
        self.assertIn("100.0%", line)
        self.assertIn("ETA 00:05", line)
        self.assertIn("1.0 MB/s", line)

    def test_format_progress_line_unknown_total(self):
        line = bs.format_progress_line(2048, 0)
        self.assertIn("?", line)
        self.assertIn("2.0 KiB", line)


# --------------------------------------------------------------------------
# ProgressPrinter (throttling, stage lines, finish)
# --------------------------------------------------------------------------


class TestProgressPrinter(unittest.TestCase):
    def test_fast_ticks_are_throttled_but_stage_and_finish_shown(self):
        buf = io.StringIO()
        p = bs.ProgressPrinter(label="T", stream=buf)  # default min_interval 0.25
        p.tick(100, 1000)
        renders_after_first = p.renders
        p.tick(200, 1000)
        p.tick(300, 1000)
        self.assertLessEqual(p.renders, renders_after_first + 1)  # >= 4/s throttle holds
        p.tick(0, 0)  # finish signal
        text = buf.getvalue()
        self.assertIn("[2/3] Скачивание...", text)
        self.assertTrue(text.endswith("\n"))
        # after finish further ticks are ignored
        before = p.renders
        p.tick(400, 1000)
        self.assertEqual(p.renders, before)

    def test_min_interval_zero_renders_every_tick(self):
        buf = io.StringIO()
        p = bs.ProgressPrinter(label="T", stream=buf, min_interval=0)
        for d in (100, 200, 300):
            p.tick(d, 1000)
        self.assertEqual(p.renders, 3)
        p.tick(1000, 1000)  # completes -> render + finish
        self.assertGreaterEqual(p.renders, 4)
        self.assertIn("100.0%", buf.getvalue())

    def test_render_line_matches_format_spec(self):
        buf = io.StringIO()
        p = bs.ProgressPrinter(label="Модель", stream=buf, min_interval=0)
        p.tick(33843957760 // 2, 33843957760)
        p.tick(0, 0)
        text = buf.getvalue()
        # [███░░░] 50.0% | x.x / 31.5 GiB | ... | ETA ...
        self.assertRegex(text, r"\[[█░]{20}\] 50\.0% \| \d+\.\d / \d+\.\d GiB \|")
        self.assertIn("ETA", text)


# --------------------------------------------------------------------------
# download_with_progress: unified stage plan + live bar
# --------------------------------------------------------------------------


class TestDownloadWithProgress(unittest.TestCase):
    def test_success_writes_file_and_all_stage_lines(self):
        payload = b"MODELBYTES" * 5000
        routes = {"https://example.test/file.bin": payload}
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "file.bin"
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_with_progress(
                    "https://example.test/file.bin", dest, label="Тест", stream=buf
                )
            self.assertTrue(res["ok"], res)
            self.assertEqual(dest.read_bytes(), payload)
            self.assertEqual(res["path"], str(dest))
            text = buf.getvalue()
            self.assertIn("[1/3] Подключение к серверу...", text)
            self.assertIn("[2/3] Скачивание...", text)
            self.assertIn("[3/3] Проверка файла... OK", text)
            self.assertIn("Тест: [", text)
            self.assertEqual(list(Path(tmp).rglob("*.part")), [])

    def test_http_403_is_structured_without_part_leftover(self):
        err = urllib.error.HTTPError("https://example.test/x.bin", 403, "forbidden", {}, None)
        routes = {"https://example.test/x.bin": err}
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "x.bin"
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_with_progress("https://example.test/x.bin", dest, stream=buf)
            self.assertFalse(res["ok"])
            self.assertIn("403", res["error"])
            self.assertIsNone(res["path"])
            self.assertIn("[1/3]", buf.getvalue())
            self.assertEqual(list(Path(tmp).rglob("*.part")), [])
            self.assertFalse(dest.exists())


# --------------------------------------------------------------------------
# Engine release download: per-file extraction progress
# --------------------------------------------------------------------------


class TestEngineDownloadProgress(unittest.TestCase):
    def test_release_stream_shows_stages_and_extraction_progress(self):
        zip_bytes = make_zip_bytes({"bin/basalt.exe": "MZfake", "README.md": "hi"})
        routes = {
            "https://api.github.com": FakeResp(json.dumps(RELEASE_JSON).encode()),
            "https://github.test/dl/win-x64.zip": zip_bytes,
        }
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_basalt_release("basalt-ada", tmp, stream=buf)
            self.assertTrue(res["ok"], res)
            self.assertTrue(Path(res["exe"]).is_file())
            text = buf.getvalue()
            self.assertIn("[1/3] Подключение к серверу GitHub...", text)
            self.assertIn("[2/3] Скачивание...", text)
            self.assertIn("[3/3] Распаковка архива...", text)
            self.assertIn("Распаковка: 1 / 2 файлов", text)
            self.assertEqual(list(Path(tmp).rglob("*.part")), [])


# --------------------------------------------------------------------------
# Model pack download: live bar with label
# --------------------------------------------------------------------------


class TestModelDownloadProgress(unittest.TestCase):
    def test_model_pack_bar_goes_to_stream(self):
        payload = b"X" * 4096
        routes = {"https://huggingface.co": payload}
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_model_pack("qwen4-stq-8gb", tmp, stream=buf)
            self.assertTrue(res["ok"], res)
            text = buf.getvalue()
            self.assertIn("Модель: [", text)
            self.assertIn("[3/3] Проверка файла... OK", text)
            self.assertEqual(Path(res["path"]).read_bytes(), payload)


# --------------------------------------------------------------------------
# Exact Qwen4 quant descriptions in MODEL_CATALOG
# --------------------------------------------------------------------------


class TestQwen4QuantDescriptions(unittest.TestCase):
    def test_stq_quant_descriptions(self):
        self.assertIn("STQ 2.500bpw + DFlash2 & MTP", mp.MODEL_CATALOG["qwen4-stq-8gb"]["description"])
        self.assertIn("STQ 2.750bpw + DFlash2 & MTP", mp.MODEL_CATALOG["qwen4-stq-12gb"]["description"])
        self.assertIn("STQ 3.000bpw + DFlash2 & MTP", mp.MODEL_CATALOG["qwen4-stq-16gb"]["description"])

    def test_nvfp4_and_swift_descriptions(self):
        self.assertIn("NVFP4 калиброванный + DFlash2 & MTP", mp.MODEL_CATALOG["qwen4-nvfp4"]["description"])
        self.assertIn("~2x короче thinking", mp.MODEL_CATALOG["swift-qwen4-nvfp4"]["description"])
        self.assertIn("DFlash2 & MTP", mp.MODEL_CATALOG["swift-qwen4-nvfp4"]["description"])

    def test_filenames_match_quant_descriptions(self):
        self.assertIn("2.500bpw", mp.MODEL_CATALOG["qwen4-stq-8gb"]["filename"])
        self.assertIn("2.750bpw", mp.MODEL_CATALOG["qwen4-stq-12gb"]["filename"])
        self.assertIn("3.000bpw", mp.MODEL_CATALOG["qwen4-stq-16gb"]["filename"])


# --------------------------------------------------------------------------
# make_custom_preset
# --------------------------------------------------------------------------


class TestMakeCustomPreset(unittest.TestCase):
    def test_defaults_come_from_base(self):
        cp = mp.make_custom_preset("low_vram")
        self.assertEqual(cp["context"], 32768)
        self.assertEqual(cp["kv_cache"], "k8v4")
        self.assertEqual(cp["reasoning_effort"], "low")
        self.assertEqual(cp["reasoning_budget"], 2000)
        self.assertEqual(cp["minutes"], 25)
        self.assertEqual(cp["warn_before"], 6)
        self.assertEqual(cp["ctx_left"], mp.compute_ctx_left(32768))

    def test_unknown_base_falls_back_to_default_preset(self):
        cp = mp.make_custom_preset("no-such-preset")
        base = mp.PRESETS[mp.DEFAULT_PRESET]
        self.assertEqual(cp["context"], base.context)
        self.assertEqual(cp["minutes"], base.minutes)

    def test_broken_values_fall_back(self):
        cp = mp.make_custom_preset(None, context="много", reasoning_effort="ultra",
                                  reasoning_budget="abc", minutes=-5, kv_cache="")
        base = mp.PRESETS[mp.DEFAULT_PRESET]
        self.assertEqual(cp["context"], base.context)
        self.assertEqual(cp["reasoning_effort"], base.reasoning_effort)
        self.assertEqual(cp["reasoning_budget"], base.reasoning_budget)
        self.assertEqual(cp["kv_cache"], base.kv_cache)
        self.assertGreaterEqual(cp["minutes"], 1)
        self.assertLessEqual(cp["warn_before"], max(0, cp["minutes"] - 1))

    def test_explicit_ctx_left_is_capped_at_45_percent(self):
        cp = mp.make_custom_preset(None, context=65536, ctx_left=999999)
        self.assertEqual(cp["ctx_left"], int(65536 * 0.45) - 1)
        cp2 = mp.make_custom_preset(None, context=65536, ctx_left=12000)
        self.assertEqual(cp2["ctx_left"], 12000)

    def test_ctx_left_zero_means_auto(self):
        cp = mp.make_custom_preset(None, context=32768, ctx_left=0)
        self.assertEqual(cp["ctx_left"], mp.compute_ctx_left(32768))


# --------------------------------------------------------------------------
# resolve_effective_settings with the custom pseudo-preset
# --------------------------------------------------------------------------


class TestResolveCustomPreset(unittest.TestCase):
    def test_config_custom_preset_applies(self):
        cfg = {
            "preset": "custom",
            "custom_preset": {
                "context": 45000,
                "kv_cache": "k4v8",
                "reasoning_effort": "high",
                "reasoning_budget": 5000,
                "minutes": 20,
                "ctx_left": 10000,
            },
        }
        eff = mp.resolve_effective_settings(cfg)
        self.assertEqual(eff["preset"], "custom")
        self.assertEqual(eff["context"], 45000)
        self.assertEqual(eff["kv_cache"], "k4v8")
        self.assertEqual(eff["reasoning_effort"], "high")
        self.assertEqual(eff["reasoning_budget"], 5000)
        self.assertEqual(eff["minutes"], 20)
        self.assertEqual(eff["ctx_left"], 10000)
        self.assertIsInstance(eff.get("custom_preset"), dict)
        self.assertEqual(eff["custom_preset"]["context"], 45000)

    def test_preset_override_custom_not_clobbered_by_stale_config(self):
        cfg = {"preset": "coding_fast", "context": 123, "minutes": 3}
        eff = mp.resolve_effective_settings(cfg, preset_override="custom")
        self.assertEqual(eff["preset"], "custom")
        # stale scalar config fields must NOT win over the custom base
        self.assertEqual(eff["context"], mp.PRESETS[mp.DEFAULT_PRESET].context)
        self.assertEqual(eff["minutes"], mp.PRESETS[mp.DEFAULT_PRESET].minutes)

    def test_cli_flags_beat_custom_preset(self):
        cfg = {"preset": "custom", "custom_preset": {"minutes": 20, "context": 45000}}
        eff = mp.resolve_effective_settings(cfg, cli_overrides={"minutes": 42, "ctx_left": 5000})
        self.assertEqual(eff["minutes"], 42)
        self.assertEqual(eff["ctx_left"], 5000)

    def test_non_custom_preset_has_no_custom_preset_key(self):
        eff = mp.resolve_effective_settings({"preset": "low_vram"})
        self.assertEqual(eff["preset"], "low_vram")
        self.assertNotIn("custom_preset", eff)

    def test_presets_table_lists_custom_entry(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = mp.main(["--list"])
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        self.assertIn("[6]", text)
        self.assertIn("custom", text)

    def test_is_valid_preset_accepts_custom(self):
        self.assertTrue(mp.is_valid_preset("custom"))
        self.assertTrue(mp.is_valid_preset("low_vram"))
        self.assertFalse(mp.is_valid_preset("nope"))
        self.assertFalse(mp.is_valid_preset(None))


# --------------------------------------------------------------------------
# install.py: --preset custom end-to-end (fully mocked)
# --------------------------------------------------------------------------


def base_argv(root: Path) -> list[str]:
    return ["--non-interactive", "--skip-download", "--no-path", "--install-dir", str(root)]


class TestInstallCustomPreset(unittest.TestCase):
    def test_non_interactive_preset_custom_writes_custom_preset(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            rc, out = run_install(base_argv(root) + ["--preset", "custom"], gpu=None)
            self.assertEqual(rc, 0)
            cfg = json.loads((root / ".claude" / "lclaude.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["preset"], "custom")
            cp = cfg["custom_preset"]
            self.assertIsInstance(cp, dict)
            # GPU unknown -> conservative low_vram base as defaults
            self.assertEqual(cp["context"], 32768)
            self.assertEqual(cp["minutes"], 25)
            self.assertEqual(cfg["context"], 32768)
            self.assertEqual(cfg["minutes"], 25)
            self.assertTrue(cp["ctx_left"] > 0)
            self.assertIn("Пресет: custom", out)

    def test_bat_uses_custom_context_on_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            exe = Path(tmp) / "basalt.exe"
            exe.write_bytes(b"MZ")
            model = Path(tmp) / "models" / "Qwen4-35B-A3B-STQ-2.500bpw-8GB.basalt"
            model.parent.mkdir(parents=True)
            model.write_bytes(b"fake")
            argv = base_argv(root) + ["--preset", "custom"]
            self.assertEqual(run_install(argv, gpu=None)[0], 0)
            # user tuned the custom preset and set a model path -> rerun
            cfg_path = root / ".claude" / "lclaude.json"
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["custom_preset"]["context"] = 50000
            cfg["custom_preset"]["reasoning_effort"] = "medium"
            cfg["model_path"] = str(model)
            cfg_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
            rc, _ = run_install(argv, gpu=None, find_basalt_exe=lambda *a, **k: str(exe.resolve()))
            self.assertEqual(rc, 0)
            cfg2 = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(cfg2["preset"], "custom")
            self.assertEqual(cfg2["context"], 50000)
            self.assertEqual(cfg2["reasoning_effort"], "medium")
            self.assertEqual(cfg2["custom_preset"]["context"], 50000)
            bat = root / ".claude" / "start_basalt.bat"
            self.assertTrue(bat.is_file())
            text = bat.read_text(encoding="utf-8")
            self.assertIn("--max-context 50000", text)
            self.assertIn("--reasoning-effort medium", text)
            self.assertIn("--fit-max-tokens", text)

    def test_interactive_menu_choice_6_builds_custom(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            exe = Path(tmp) / "basalt.exe"
            exe.write_bytes(b"MZ")
            fake_model = str(Path(tmp) / "Qwen4-35B-A3B-STQ-2.500bpw-8GB.basalt")
            model_res = {"ok": True, "path": fake_model, "url": "u", "error": None}
            inputs = (
                ["n", "1",   # engine: decline suggestion, pick basalt-ada
                 "n", "6"]   # preset: decline recommended, pick [6] custom
                + [""] * 6   # custom questions: Enter = defaults
                + [""] * 7   # model=Enter, download=Enter, bat=Enter, server settings
            )
            argv = ["--no-path", "--install-dir", str(root)]
            rc, out = run_install(
                argv,
                inputs=inputs,
                gpu=None,
                find_basalt_exe=lambda *a, **k: str(exe.resolve()),
                find_claude_exe={"return_value": str(Path(tmp) / "claude.exe")},
                download_model_pack={"return_value": dict(model_res)},
            )
            self.assertEqual(rc, 0)
            cfg = json.loads((root / ".claude" / "lclaude.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["preset"], "custom")
            cp = cfg["custom_preset"]
            self.assertEqual(cp["context"], 32768)  # low_vram base (no GPU)
            self.assertEqual(cp["minutes"], 25)
            self.assertEqual(cp["reasoning_effort"], "low")
            self.assertEqual(cfg["context"], 32768)
            self.assertEqual(cfg["model_path"], fake_model)
            bat = root / ".claude" / "start_basalt.bat"
            self.assertTrue(bat.is_file())
            self.assertIn("--max-context 32768", bat.read_text(encoding="utf-8"))

    def test_legacy_custom_broken_values_do_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            (root / ".claude").mkdir(parents=True)
            cfg = {
                "preset": "custom",
                "custom_preset": {"context": "lots", "minutes": None, "ctx_left": "???"},
            }
            (root / ".claude" / "lclaude.json").write_text(
                json.dumps(cfg, ensure_ascii=False), encoding="utf-8"
            )
            rc, _ = run_install(base_argv(root) + ["--preset", "custom"], gpu=None)
            self.assertEqual(rc, 0)
            cfg2 = json.loads((root / ".claude" / "lclaude.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg2["preset"], "custom")
            base = mp.PRESETS[mp.DEFAULT_PRESET]
            self.assertEqual(cfg2["context"], base.context)
            self.assertGreaterEqual(cfg2["minutes"], 1)
            self.assertTrue(cfg2["ctx_left"] > 0)


if __name__ == "__main__":
    unittest.main()