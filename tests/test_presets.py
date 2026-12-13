#!/usr/bin/env python3
"""Unit tests for src/model_presets.py (Stage 1). Stdlib only, no network access."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import model_presets as mp  # noqa: E402


def fake_proc(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["nvidia-smi"], returncode=returncode, stdout=stdout, stderr="")


class TestEngineCatalog(unittest.TestCase):
    def test_catalog_has_three_engines_with_verified_urls(self):
        self.assertEqual(
            set(mp.BASALT_ENGINES), {"basalt-ada", "basalt-blackwell", "basalt-ampere"}
        )
        self.assertEqual(
            mp.BASALT_ENGINES["basalt-ada"]["repo"], "https://github.com/KurrynDev13/Basalt-Ada"
        )
        self.assertEqual(
            mp.BASALT_ENGINES["basalt-ada"]["releases_api"],
            "https://api.github.com/repos/KurrynDev13/Basalt-Ada/releases/latest",
        )
        self.assertEqual(
            mp.BASALT_ENGINES["basalt-blackwell"]["repo"], "https://github.com/jesdga95/basalt"
        )
        self.assertEqual(
            mp.BASALT_ENGINES["basalt-ampere"]["releases_api"],
            "https://api.github.com/repos/dunkman/Basalt-Ampere/releases/latest",
        )

    def test_recommend_engine_ada(self):
        self.assertEqual(mp.recommend_basalt_engine("8.9"), "basalt-ada")

    def test_recommend_engine_blackwell(self):
        self.assertEqual(mp.recommend_basalt_engine("12.0"), "basalt-blackwell")
        self.assertEqual(mp.recommend_basalt_engine("10.0"), "basalt-blackwell")
        self.assertEqual(mp.recommend_basalt_engine("10.5"), "basalt-blackwell")

    def test_recommend_engine_ampere(self):
        self.assertEqual(mp.recommend_basalt_engine("8.0"), "basalt-ampere")
        self.assertEqual(mp.recommend_basalt_engine("8.6"), "basalt-ampere")

    def test_recommend_engine_fallback_defaults_to_ada(self):
        self.assertEqual(mp.recommend_basalt_engine(None), "basalt-ada")
        self.assertEqual(mp.recommend_basalt_engine(""), "basalt-ada")
        self.assertEqual(mp.recommend_basalt_engine("garbage"), "basalt-ada")
        self.assertEqual(mp.recommend_basalt_engine("7.5"), "basalt-ada")

    def test_get_engine(self):
        self.assertIsNotNone(mp.get_engine("basalt-ada"))
        self.assertIsNone(mp.get_engine("basalt-unknown"))
        self.assertIsNone(mp.get_engine(None))


class TestModelCatalog(unittest.TestCase):
    def test_catalog_contains_all_nine_models(self):
        self.assertEqual(len(mp.MODEL_CATALOG), 9)
        for mid, entry in mp.MODEL_CATALOG.items():
            self.assertEqual(entry["id"], mid)
            self.assertTrue(entry["hf_repo"].count("/") == 1)
            self.assertTrue(entry["filename"].endswith(".basalt"))

    def test_qwen4_stq_entries(self):
        e = mp.get_model("qwen4-stq-8gb")
        self.assertEqual(e["model_id"], "qwen4-35b-a3b")
        self.assertEqual(e["hf_repo"], "florian862-art/Qwen4-35B-A3B-STQ-Basalt")
        self.assertEqual(e["filename"], "Qwen4-35B-A3B-STQ-2.500bpw-8GB.basalt")
        e = mp.get_model("qwen4-stq-12gb")
        self.assertEqual(e["filename"], "Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt")
        e = mp.get_model("qwen4-stq-16gb")
        self.assertEqual(e["filename"], "Qwen4-35B-A3B-STQ-3.000bpw-16GB.basalt")

    def test_qwen38_flash_next_entries(self):
        e = mp.get_model("qwen38-fn-iq2xs")
        self.assertEqual(e["model_id"], "qwen3.8-flash-next")
        self.assertEqual(e["hf_repo"], "jesdga/Qwen3.8-Flash-Next-Basalt")
        self.assertEqual(e["filename"], "Qwen3.8-FN-UD-IQ2_XS.basalt")
        self.assertEqual(mp.get_model("qwen38-fn-iq3xxs")["filename"], "Qwen3.8-FN-UD-IQ3_XXS.basalt")
        self.assertEqual(mp.get_model("qwen38-fn-iq4xs")["filename"], "Qwen3.8-FN-UD-IQ4_XS.basalt")
        self.assertEqual(mp.get_model("qwen38-fn-nvfp4")["filename"], "Qwen3.8-FN-NVFP4-DQ6_K.basalt")

    def test_nvfp4_and_swift_entries(self):
        self.assertEqual(
            mp.get_model("qwen4-nvfp4")["filename"], "Qwen4-35B-A3B-NVFP4.basalt"
        )
        self.assertEqual(
            mp.get_model("swift-qwen4-nvfp4")["hf_repo"], "ukisai/Swift-Qwen4-35B-A3B-Basalt"
        )

    def test_build_hf_download_url(self):
        url = mp.build_hf_download_url("jesdga/Qwen4-35B-A3B-Basalt", "Qwen4-35B-A3B-NVFP4.basalt")
        self.assertEqual(url, "https://huggingface.co/jesdga/Qwen4-35B-A3B-Basalt/resolve/main/Qwen4-35B-A3B-NVFP4.basalt")
        # tolerates stray slashes/spaces
        self.assertEqual(
            mp.build_hf_download_url(" / repo/name/ ", " file.basalt "),
            "https://huggingface.co/repo/name/resolve/main/file.basalt",
        )

    def test_get_model_unknown(self):
        self.assertIsNone(mp.get_model("nope"))
        self.assertIsNone(mp.get_model(None))


class TestPresets(unittest.TestCase):
    def test_preset_values_are_exact(self):
        expect = {
            "low_vram": (32768, "low", 2000, 25, 6),
            "coding_fast": (65536, "low", 2500, 30, 8),
            "coding_balanced": (100000, "low", 3500, 35, 8),
            "deep_debug": (65536, "medium", 8000, 45, 8),
            "max_context": (165000, "low", 2500, 30, 8),
        }
        self.assertEqual(set(mp.PRESETS), set(expect))
        for name, (ctx, effort, budget, minutes, warn) in expect.items():
            p = mp.PRESETS[name]
            self.assertEqual(p.context, ctx)
            self.assertEqual(p.kv_cache, "k8v4")
            self.assertEqual(p.reasoning_effort, effort)
            self.assertEqual(p.reasoning_budget, budget)
            self.assertEqual(p.minutes, minutes)
            self.assertEqual(p.warn_before, warn)

    def test_recommend_preset_by_vram(self):
        self.assertEqual(mp.recommend_preset(None), "low_vram")
        self.assertEqual(mp.recommend_preset(8192), "low_vram")
        self.assertEqual(mp.recommend_preset(12288), "coding_fast")
        self.assertEqual(mp.recommend_preset(16384), "coding_balanced")
        self.assertEqual(mp.recommend_preset(24576), "max_context")
        self.assertEqual(mp.recommend_preset("bad"), "low_vram")

    def test_recommend_model_by_vram(self):
        self.assertEqual(mp.recommend_model(None), "qwen4-stq-8gb")
        self.assertEqual(mp.recommend_model(6144), "qwen4-stq-8gb")
        self.assertEqual(mp.recommend_model(12288), "qwen4-stq-12gb")
        self.assertEqual(mp.recommend_model(16384), "qwen4-stq-16gb")
        self.assertEqual(mp.recommend_model(20480), "qwen4-nvfp4")
        self.assertEqual(mp.recommend_model(24576), "swift-qwen4-nvfp4")
        for mid in (
            mp.recommend_model(6144),
            mp.recommend_model(12288),
            mp.recommend_model(16384),
            mp.recommend_model(20480),
            mp.recommend_model(24576),
        ):
            self.assertIn(mid, mp.MODEL_CATALOG)


class TestCtxLeft(unittest.TestCase):
    def test_formula_25_percent_clamped(self):
        self.assertEqual(mp.compute_ctx_left(32768), 8192)   # 25%
        self.assertEqual(mp.compute_ctx_left(45000), 11250)  # 25%
        self.assertEqual(mp.compute_ctx_left(65536), 16384)  # 25%
        self.assertEqual(mp.compute_ctx_left(96000), 24000)  # clamped to 24000
        self.assertEqual(mp.compute_ctx_left(165000), 24000)
        self.assertEqual(mp.compute_ctx_left(262144), 24000)

    def test_small_context_lower_bound_gives_way_to_45_percent(self):
        # 25% of 16384 = 4096 -> clamped up to 8000, but 8000 >= 45% -> strict cap
        left = mp.compute_ctx_left(16384)
        self.assertLess(left, 0.45 * 16384)
        self.assertEqual(left, int(16384 * 0.45) - 1)

    def test_always_strictly_below_45_percent(self):
        for ctx in (1000, 4096, 8192, 16384, 20000, 32768, 50000, 65536, 100000, 165000, 262144, 1000000):
            left = mp.compute_ctx_left(ctx)
            self.assertGreaterEqual(left, 0, ctx)
            self.assertLess(left, 0.45 * ctx, ctx)

    def test_override_wins_but_is_capped(self):
        self.assertEqual(mp.compute_ctx_left(65536, 12000), 12000)
        self.assertEqual(mp.compute_ctx_left(65536, 50000), int(65536 * 0.45) - 1)
        self.assertEqual(mp.compute_ctx_left(16384, 20000), int(16384 * 0.45) - 1)
        # non-positive / broken override is ignored -> default formula
        self.assertEqual(mp.compute_ctx_left(32768, 0), 8192)
        self.assertEqual(mp.compute_ctx_left(32768, -5), 8192)
        self.assertEqual(mp.compute_ctx_left(32768, "bad"), 8192)

    def test_edge_contexts(self):
        self.assertEqual(mp.compute_ctx_left(0), 0)
        self.assertEqual(mp.compute_ctx_left(-1), 0)


class TestGpuDetection(unittest.TestCase):
    def test_parse_nvidia_smi_output(self):
        out = "NVIDIA GeForce RTX 4090, 24576, 8.9\n"
        gpus = mp.parse_nvidia_smi_output(out)
        self.assertEqual(len(gpus), 1)
        self.assertEqual(gpus[0]["name"], "NVIDIA GeForce RTX 4090")
        self.assertEqual(gpus[0]["vram_mb"], 24576)
        self.assertEqual(gpus[0]["compute_cap"], "8.9")

    def test_parse_multiple_and_malformed_lines(self):
        out = (
            "NVIDIA RTX 3080, 10240, 8.6\n"
            "\n"
            "garbage line without commas\n"
            "NVIDIA RTX 5090, 32768, 12.0\n"
        )
        gpus = mp.parse_nvidia_smi_output(out)
        self.assertEqual(len(gpus), 2)
        self.assertEqual(gpus[0]["vram_mb"], 10240)
        self.assertEqual(gpus[1]["compute_cap"], "12.0")
        self.assertEqual(mp.parse_nvidia_smi_output(""), [])
        self.assertEqual(mp.parse_nvidia_smi_output(None), [])

    def test_detect_gpu_mocked_success(self):
        with mock.patch.object(mp.subprocess, "run", return_value=fake_proc("NVIDIA GeForce RTX 4090, 24576, 8.9\n")) as run:
            gpu = mp.detect_gpu()
        self.assertIsNotNone(gpu)
        self.assertEqual(gpu["vram_mb"], 24576)
        self.assertEqual(gpu["compute_cap"], "8.9")
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[0], "nvidia-smi")
        self.assertIn("--query-gpu=name,memory.total,compute_cap", cmd)
        self.assertIn("--format=csv,noheader,nounits", cmd)

    def test_detect_gpu_missing_utility_returns_none(self):
        with mock.patch.object(mp.subprocess, "run", side_effect=FileNotFoundError):
            self.assertIsNone(mp.detect_gpu())

    def test_detect_gpu_timeout_returns_none(self):
        with mock.patch.object(mp.subprocess, "run", side_effect=subprocess.TimeoutExpired("nvidia-smi", 5)):
            self.assertIsNone(mp.detect_gpu())

    def test_detect_gpu_error_exit_returns_none(self):
        with mock.patch.object(mp.subprocess, "run", return_value=fake_proc("", returncode=1)):
            self.assertIsNone(mp.detect_gpu())

    def test_detect_gpu_empty_output_returns_none(self):
        with mock.patch.object(mp.subprocess, "run", return_value=fake_proc("\n")):
            self.assertIsNone(mp.detect_gpu())

    def test_detect_gpu_end_to_end_recommendations(self):
        smi = "NVIDIA GeForce RTX 5090, 32768, 12.0\n"
        with mock.patch.object(mp.subprocess, "run", return_value=fake_proc(smi)):
            gpu = mp.detect_gpu()
        self.assertEqual(mp.recommend_basalt_engine(gpu["compute_cap"]), "basalt-blackwell")
        self.assertEqual(mp.recommend_preset(gpu["vram_mb"]), "max_context")


class TestConfig(unittest.TestCase):
    def test_load_config_missing_file(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(mp.load_config(Path(td) / "nope.json"), {})

    def test_load_config_broken_json(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "lclaude.json"
            p.write_text("{ broken json !!!", encoding="utf-8")
            self.assertEqual(mp.load_config(p), {})

    def test_load_config_non_dict_json(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "lclaude.json"
            p.write_text("[1, 2, 3]", encoding="utf-8")
            self.assertEqual(mp.load_config(p), {})

    def test_load_config_valid(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "lclaude.json"
            p.write_text(json.dumps({"preset": "deep_debug", "model": "x"}), encoding="utf-8")
            cfg = mp.load_config(p)
            self.assertEqual(cfg["preset"], "deep_debug")

    def test_save_config_roundtrip_utf8(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sub" / "lclaude.json"
            cfg = {"model": "модель-ёжик", "minutes": 25}
            mp.save_config(p, cfg)
            self.assertTrue(p.is_file())
            self.assertFalse(Path(str(p) + ".part").exists())
            self.assertEqual(mp.load_config(p), cfg)
            raw = p.read_bytes()
            self.assertNotIn(b"\\u", raw)  # ensure_ascii=False (кириллица не экранирована)

    def test_v1_config_soft_migration(self):
        # config of lclaude v1.0.0 (no preset/context fields) must resolve to safe defaults
        v1 = {
            "base_url": "http://127.0.0.1:9999",
            "auth_token": "tok",
            "model": "old-model",
            "python_exe": "C:/Python/python.exe",
            "server_bat": "",
            "monochrome": True,
        }
        eff = mp.resolve_effective_settings(v1)
        self.assertEqual(eff["base_url"], "http://127.0.0.1:9999")
        self.assertEqual(eff["auth_token"], "tok")
        self.assertEqual(eff["model"], "old-model")
        self.assertEqual(eff["preset"], mp.DEFAULT_PRESET)
        self.assertEqual(eff["context"], mp.PRESETS[mp.DEFAULT_PRESET].context)
        self.assertLess(eff["ctx_left"], 0.45 * eff["context"])


class TestResolveEffectiveSettings(unittest.TestCase):
    def test_defaults_without_config(self):
        eff = mp.resolve_effective_settings(None)
        self.assertEqual(eff["preset"], mp.DEFAULT_PRESET)
        self.assertEqual(eff["engine"], "basalt-ada")
        self.assertEqual(eff["base_url"], "http://127.0.0.1:8080")
        self.assertEqual(eff["ctx_left"], mp.compute_ctx_left(eff["context"]))

    def test_preset_override_beats_config(self):
        cfg = {"preset": "low_vram", "context": 32768}
        eff = mp.resolve_effective_settings(cfg, preset_override="deep_debug")
        self.assertEqual(eff["preset"], "deep_debug")
        self.assertEqual(eff["context"], 65536)
        self.assertEqual(eff["reasoning_effort"], "medium")

    def test_unknown_preset_falls_back_to_default(self):
        eff = mp.resolve_effective_settings({"preset": "no_such_preset"})
        self.assertEqual(eff["preset"], mp.DEFAULT_PRESET)

    def test_config_beats_preset(self):
        cfg = {"preset": "coding_fast", "minutes": 11, "warn_before": 3}
        eff = mp.resolve_effective_settings(cfg)
        self.assertEqual(eff["minutes"], 11)
        self.assertEqual(eff["warn_before"], 3)
        self.assertEqual(eff["context"], 65536)  # from preset

    def test_cli_overrides_beat_everything(self):
        cfg = {"preset": "low_vram", "minutes": 10, "base_url": "http://cfg:1"}
        eff = mp.resolve_effective_settings(
            cfg, preset_override="max_context",
            cli_overrides={"minutes": 99, "base_url": "http://cli:2/", "ctx_left": None},
        )
        self.assertEqual(eff["minutes"], 99)
        self.assertEqual(eff["base_url"], "http://cli:2")  # trailing slash stripped
        self.assertEqual(eff["ctx_left"], mp.compute_ctx_left(eff["context"]))  # None override ignored

    def test_explicit_ctx_left_is_used_and_capped(self):
        eff = mp.resolve_effective_settings({}, cli_overrides={"ctx_left": 50000, "context": 32768})
        self.assertLess(eff["ctx_left"], 0.45 * 32768)
        eff2 = mp.resolve_effective_settings({}, cli_overrides={"ctx_left": 9000, "context": 32768})
        self.assertEqual(eff2["ctx_left"], 9000)

    def test_custom_model_fields(self):
        cfg = {
            "custom_model": {
                "name": "my-llama",
                "path": "D:/models/thing.gguf",
                "hf_url": "https://example.invalid/x.bin",
                "base_url": "http://10.0.0.5:8081",
                "ctx": 48000,
                "effort": "medium",
                "budget": 4000,
            }
        }
        eff = mp.resolve_effective_settings(cfg)
        self.assertEqual(eff["model"], "my-llama")
        self.assertEqual(eff["model_path"], "D:/models/thing.gguf")
        self.assertEqual(eff["custom_hf_url"], "https://example.invalid/x.bin")
        self.assertEqual(eff["base_url"], "http://10.0.0.5:8081")
        self.assertEqual(eff["context"], 48000)
        self.assertEqual(eff["reasoning_effort"], "medium")
        self.assertEqual(eff["reasoning_budget"], 4000)

    def test_custom_model_path_only_uses_filename(self):
        eff = mp.resolve_effective_settings({"custom_model": {"path": "C:/m/Модель ёжик.basalt"}})
        self.assertEqual(eff["model"], "Модель ёжик.basalt")
        self.assertLess(eff["ctx_left"], 0.45 * eff["context"])

    def test_cli_beats_custom_model(self):
        cfg = {"custom_model": {"name": "from-cfg", "budget": 1111}}
        eff = mp.resolve_effective_settings(cfg, cli_overrides={"model": "from-cli", "reasoning_budget": 2222})
        self.assertEqual(eff["model"], "from-cli")
        self.assertEqual(eff["reasoning_budget"], 2222)

    def test_broken_cfg_values_do_not_crash(self):
        cfg = {"context": "не число", "minutes": None, "base_url": 123, "engine": "bad-engine"}
        eff = mp.resolve_effective_settings(cfg)
        self.assertEqual(eff["context"], mp.PRESETS[mp.DEFAULT_PRESET].context)
        self.assertGreaterEqual(eff["minutes"], 1)
        self.assertEqual(eff["engine"], "basalt-ada")


class TestCli(unittest.TestCase):
    def _run_main(self, argv) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = mp.main(argv)
        return rc, buf.getvalue()

    def test_cli_list_json(self):
        rc, out = self._run_main(["--list", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual({p["preset"] for p in data}, set(mp.PRESETS))

    def test_cli_list_text(self):
        rc, out = self._run_main(["--list"])
        self.assertEqual(rc, 0)
        for name in mp.PRESETS:
            self.assertIn(name, out)

    def test_cli_list_models_json(self):
        rc, out = self._run_main(["--list-models", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(len(data), 9)
        ids = {m["id"] for m in data}
        self.assertIn("qwen38-fn-iq4xs", ids)

    def test_cli_resolve_json_with_temp_config(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "lclaude.json"
            cfg_path.write_text(json.dumps({"preset": "low_vram", "base_url": "http://1.2.3.4:8080"}), encoding="utf-8")
            rc, out = self._run_main(["--resolve", "--config", str(cfg_path), "--json"])
            self.assertEqual(rc, 0)
            eff = json.loads(out)
            self.assertEqual(eff["preset"], "low_vram")
            self.assertEqual(eff["context"], 32768)
            self.assertEqual(eff["base_url"], "http://1.2.3.4:8080")

    def test_cli_resolve_preset_flag_json(self):
        with tempfile.TemporaryDirectory() as td:
            rc, out = self._run_main(["--resolve", "--config", str(Path(td) / "none.json"), "--preset", "max_context", "--json"])
            self.assertEqual(rc, 0)
            eff = json.loads(out)
            self.assertEqual(eff["preset"], "max_context")
            self.assertEqual(eff["context"], 165000)
            self.assertEqual(eff["ctx_left"], 24000)

    def test_cli_detect_gpu_json_mocked(self):
        with mock.patch.object(mp, "detect_gpu", return_value={"name": "RTX 4080", "vram_mb": 16384, "compute_cap": "8.9"}):
            rc, out = self._run_main(["--detect-gpu", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["recommended_engine"], "basalt-ada")
        self.assertEqual(data["recommended_preset"], "coding_balanced")

    def test_cli_requires_action(self):
        with self.assertRaises(SystemExit):
            with redirect_stdout(io.StringIO()):
                mp.main([])

    def test_cli_subprocess_smoke(self):
        # Real interpreter invocation of the CLI (no network, no system config touched)
        proc = subprocess.run(
            [sys.executable, "-I", str(SRC_DIR / "model_presets.py"), "--list-models", "--json"],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data), 9)


if __name__ == "__main__":
    unittest.main()