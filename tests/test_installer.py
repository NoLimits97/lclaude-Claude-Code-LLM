#!/usr/bin/env python3
"""Unit tests for src/basalt_setup.py and the install.py wizard (Stage 2).

Fully mocked: no real network, no real registry, no real downloads.
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

PKG_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = PKG_DIR / "src"
for p in (str(SRC_DIR), str(PKG_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import basalt_setup as bs  # noqa: E402
import install as inst  # noqa: E402
import model_presets as mp  # noqa: E402


# --------------------------------------------------------------------------
# Fake HTTP plumbing
# --------------------------------------------------------------------------


class FakeResp:
    def __init__(self, data: bytes = b"", status: int = 200, headers: dict | None = None):
        self._stream = io.BytesIO(data)
        self.status = status
        self.headers = headers if headers is not None else {}

    def read(self, size: int = -1):
        return self._stream.read(size)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def make_zip_bytes(entries: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


RELEASE_JSON = {
    "tag_name": "v1.2.3",
    "assets": [
        {"name": "Basalt-linux-x64.zip", "browser_download_url": "https://github.test/dl/linux.zip"},
        {"name": "Basalt-arm64-win.zip", "browser_download_url": "https://github.test/dl/arm.zip"},
        {"name": "Basalt-win-x64.zip", "browser_download_url": "https://github.test/dl/win-x64.zip"},
    ],
}


def routing_http_open(routes: dict[str, object]):
    """Fake urlopen dispatching on request.full_url. routes: url -> bytes | FakeResp | Exception."""

    def fake_open(request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        for key, val in routes.items():
            if url.startswith(key):
                if isinstance(val, Exception):
                    raise val
                if isinstance(val, (bytes, bytearray)):
                    return FakeResp(bytes(val), headers={"Content-Length": str(len(val))})
                return val
        raise AssertionError(f"unexpected URL in tests: {url}")

    return fake_open


# --------------------------------------------------------------------------
# Asset selection
# --------------------------------------------------------------------------


class TestAssetSelection(unittest.TestCase):
    def test_windows_x64_zip_detection(self):
        self.assertTrue(bs.is_windows_x64_zip("Basalt-win-x64.zip"))
        self.assertTrue(bs.is_windows_x64_zip("basalt-windows-10.0.zip"))
        self.assertFalse(bs.is_windows_x64_zip("Basalt-linux-x64.tar.gz"))
        self.assertFalse(bs.is_windows_x64_zip("Basalt-arm64-win.zip"))
        self.assertFalse(bs.is_windows_x64_zip("Basalt-macOS.dmg"))
        self.assertFalse(bs.is_windows_x64_zip("readme.txt"))

    def test_select_release_asset_prefers_x64(self):
        asset = bs.select_release_asset(RELEASE_JSON)
        self.assertIsNotNone(asset)
        self.assertEqual(asset["name"], "Basalt-win-x64.zip")

    def test_select_release_asset_none_when_no_windows_zip(self):
        release = {"assets": [{"name": "basalt-linux.tar.gz", "browser_download_url": "u"}]}
        self.assertIsNone(bs.select_release_asset(release))
        self.assertIsNone(bs.select_release_asset({}))
        self.assertIsNone(bs.select_release_asset(None))

    def test_engine_releases_page_urls(self):
        self.assertEqual(
            bs.engine_releases_page("basalt-ada"),
            "https://github.com/KurrynDev13/Basalt-Ada/releases/latest",
        )
        self.assertEqual(
            bs.engine_releases_page(None),
            "https://github.com/KurrynDev13/Basalt-Ada/releases/latest",  # default engine
        )


# --------------------------------------------------------------------------
# find_basalt_exe
# --------------------------------------------------------------------------


class TestFindBasaltExe(unittest.TestCase):
    def test_explicit_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "basalt.exe"
            exe.write_bytes(b"MZ")
            self.assertEqual(bs.find_basalt_exe(str(exe)), str(exe.resolve()))

    def test_search_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "basalt.exe"
            exe.write_bytes(b"MZ")
            with mock.patch.object(bs.shutil, "which", side_effect=lambda name: str(exe) if name == "basalt.exe" else None):
                self.assertEqual(bs.find_basalt_exe(), str(exe.resolve()))

    def test_typical_local_appdata_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "LocalAppData" / "lclaude" / "basalt" / "basalt-ada" / "bin"
            base.mkdir(parents=True)
            exe = base / "basalt.exe"
            exe.write_bytes(b"MZ")
            with mock.patch.dict("os.environ", {"LOCALAPPDATA": str(Path(tmp) / "LocalAppData")}, clear=False):
                with mock.patch.object(bs.shutil, "which", return_value=None):
                    with mock.patch.object(bs, "typical_basalt_dirs", return_value=[base]):
                        found = bs.find_basalt_exe()
            self.assertEqual(found, str(exe.resolve()))

    def test_not_found_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "empty"
            empty.mkdir()
            with mock.patch.dict("os.environ", {"LOCALAPPDATA": str(empty)}, clear=False):
                with mock.patch.object(bs.shutil, "which", return_value=None):
                    with mock.patch.object(bs, "typical_basalt_dirs", return_value=[empty]):
                        self.assertIsNone(bs.find_basalt_exe(str(empty / "nope.exe")))


# --------------------------------------------------------------------------
# Engine release download
# --------------------------------------------------------------------------


class TestDownloadEngine(unittest.TestCase):
    def test_success_downloads_unzips_and_finds_exe(self):
        zip_bytes = make_zip_bytes({"bin/basalt.exe": "MZfake", "README.md": "hi"})
        routes = {
            "https://api.github.com": FakeResp(json.dumps(RELEASE_JSON).encode()),
            "https://github.test/dl/win-x64.zip": zip_bytes,
        }
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_basalt_release("basalt-ada", tmp)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["engine"], "basalt-ada")
            exe = Path(res["exe"])
            self.assertTrue(exe.is_file())
            self.assertEqual(exe.name, "basalt.exe")
            # no .part leftovers
            self.assertEqual(list(Path(tmp).rglob("*.part")), [])

    def test_unknown_engine_falls_back_to_default(self):
        routes = {
            "https://api.github.com": FakeResp(json.dumps(RELEASE_JSON).encode()),
            "https://github.test/dl/win-x64.zip": make_zip_bytes({"bin/basalt.exe": "MZ"}),
        }
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_basalt_release("basalt-nope", tmp)
            self.assertEqual(res["engine"], "basalt-ada")
            self.assertTrue(res["ok"], res)

    def test_no_windows_asset_returns_structured_error_with_page(self):
        release = {"assets": [{"name": "basalt-linux.tar.gz", "browser_download_url": "u"}]}
        routes = {"https://api.github.com": FakeResp(json.dumps(release).encode())}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_basalt_release("basalt-blackwell", tmp)
            self.assertFalse(res["ok"])
            self.assertIn("https://github.com/jesdga95/basalt/releases/latest", res["error"])
            self.assertIsNone(res["exe"])

    def test_http_403_does_not_raise(self):
        err = urllib.error.HTTPError("https://api.github.com", 403, "rate limited", {}, None)
        routes = {"https://api.github.com": err}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_basalt_release("basalt-ada", tmp)
            self.assertFalse(res["ok"])
            self.assertIn("403", res["error"])
            self.assertIn("releases/latest", res["error"])

    def test_network_error_does_not_raise(self):
        err = urllib.error.URLError("dns failure")
        routes = {"https://api.github.com": err}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_basalt_release("basalt-ada", tmp)
            self.assertFalse(res["ok"])
            self.assertIn("releases/latest", res["error"])

    def test_zip_slip_is_blocked(self):
        zip_bytes = make_zip_bytes({"../evil.exe": "MZ", "basalt.exe": "MZ"})
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "bad.zip"
            src.write_bytes(zip_bytes)
            dest = Path(tmp) / "out"
            dest.mkdir()
            exe, err = bs._safe_extract_zip(src, dest)
            self.assertIsNone(exe)
            self.assertIsNotNone(err)
            self.assertFalse((Path(tmp) / "evil.exe").exists())

    def test_corrupt_zip_returns_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "broken.zip"
            src.write_bytes(b"not a zip at all")
            dest = Path(tmp) / "out"
            dest.mkdir()
            exe, err = bs._safe_extract_zip(src, dest)
            self.assertIsNone(exe)
            self.assertIn("ZIP", err)


# --------------------------------------------------------------------------
# Model download
# --------------------------------------------------------------------------


class TestModelDownload(unittest.TestCase):
    def test_resolve_model_url_catalog(self):
        url, err = bs.resolve_model_url("qwen38-fn-iq2xs")
        self.assertIsNone(err)
        self.assertEqual(
            url,
            "https://huggingface.co/jesdga/Qwen3.8-Flash-Next-Basalt/resolve/main/Qwen3.8-FN-UD-IQ2_XS.basalt",
        )

    def test_resolve_model_url_repo_and_full_url(self):
        url, err = bs.resolve_model_url("someone/My-Model.basalt")
        self.assertIsNone(err)
        self.assertEqual(url, "https://huggingface.co/someone/My-Model.basalt/resolve/main/My-Model.basalt")
        url2, err2 = bs.resolve_model_url("https://example.test/x/y.basalt")
        self.assertIsNone(err2)
        self.assertEqual(url2, "https://example.test/x/y.basalt")

    def test_resolve_model_url_garbage(self):
        url, err = bs.resolve_model_url("   ")
        self.assertIsNone(url)
        self.assertIsNotNone(err)
        url, err = bs.resolve_model_url("no-such-model-id")
        self.assertIsNone(url)
        self.assertIsNotNone(err)

    def test_download_model_pack_success(self):
        payload = b"MODELBYTES" * 1000
        routes = {"https://huggingface.co": payload}
        progress_calls = []
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_model_pack(
                    "qwen4-stq-8gb", tmp, progress=lambda d, t: progress_calls.append((d, t))
                )
            self.assertTrue(res["ok"], res)
            path = Path(res["path"])
            self.assertTrue(path.is_file())
            self.assertEqual(path.read_bytes(), payload)
            self.assertEqual(path.name, "Qwen4-35B-A3B-STQ-2.500bpw-8GB.basalt")
            self.assertEqual(list(Path(tmp).glob("*.part")), [])
            self.assertTrue(progress_calls)

    def test_download_model_resume_from_part(self):
        routes = {
            "https://huggingface.co": FakeResp(b"BB", status=206, headers={"Content-Length": "2"}),
        }
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "model.basalt"
            dest.with_name(dest.name + ".part").write_bytes(b"AAAA")
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_model_pack("https://huggingface.co/x/y/model.basalt", tmp)
            self.assertTrue(res["ok"], res)
            self.assertEqual(dest.read_bytes(), b"AAAABB")

    def test_download_model_http_error_keeps_no_corrupt_file(self):
        err = urllib.error.HTTPError("https://huggingface.co", 404, "not found", {}, None)
        routes = {"https://huggingface.co": err}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                res = bs.download_model_pack("qwen4-nvfp4", tmp)
            self.assertFalse(res["ok"])
            self.assertIn("404", res["error"])
            self.assertEqual(list(Path(tmp).rglob("*")), [])

    def test_low_disk_space_warning(self):
        routes = {"https://huggingface.co": b"x" * 100}
        usage = mock.Mock(free=1, total=10, used=9)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "http_open", side_effect=routing_http_open(routes)):
                with mock.patch.object(bs.shutil, "disk_usage", return_value=usage):
                    with redirect_stdout(io.StringIO()) as out:
                        res = bs.download_model_pack("qwen4-stq-8gb", tmp)
            self.assertTrue(res["ok"])
            self.assertIn("ВНИМАНИЕ", out.getvalue())


# --------------------------------------------------------------------------
# start_basalt.bat generator
# --------------------------------------------------------------------------


class TestStartBat(unittest.TestCase):
    def test_generates_quoted_command_with_preset_flags(self):
        settings = {"context": 100000, "kv_cache": "k8v4", "reasoning_effort": "low", "reasoning_budget": 3500}
        content = bs.generate_start_basalt_bat(
            r"C:\Program Files\Basalt\bin\basalt.exe",
            r"D:\models\My Model.basalt",
            settings,
            port=8080,
        )
        self.assertIn(r'"C:\Program Files\Basalt\bin\basalt.exe" serve "D:\models\My Model.basalt"', content)
        self.assertIn("--port 8080", content)
        self.assertIn("--max-context 100000", content)
        self.assertIn("--kv k8v4", content)
        self.assertIn("--reasoning-effort low", content)
        self.assertIn("--reasoning-budget-tokens 3500", content)
        self.assertTrue(content.startswith("@echo off"))

    def test_write_bat_crlf_and_no_part_left(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "start_basalt.bat"
            path = bs.write_start_basalt_bat(dest, basalt_exe=str(Path(tmp) / "basalt.exe"), model_path=str(Path(tmp) / "m.basalt"), settings={"context": 32768})
            raw = path.read_bytes()
            self.assertIn(b"\r\n", raw)
            self.assertEqual(list(Path(tmp).glob("*.part")), [])


# --------------------------------------------------------------------------
# Wizard helpers
# --------------------------------------------------------------------------


class TestPromptHelpers(unittest.TestCase):
    def test_ask_yes_no_enter_is_default(self):
        with mock.patch("builtins.input", return_value=""):
            self.assertTrue(inst.ask_yes_no("q", True))
            self.assertFalse(inst.ask_yes_no("q", False))

    def test_ask_yes_no_variants(self):
        for ans, expected in (("y", True), ("Y", True), ("n", False), ("Н", False), ("нет", False), ("да", True)):
            with mock.patch("builtins.input", return_value=ans):
                self.assertEqual(inst.ask_yes_no("q", not expected), expected, ans)

    def test_ask_yes_no_eof_uses_default(self):
        with mock.patch("builtins.input", side_effect=EOFError):
            self.assertTrue(inst.ask_yes_no("q", True))

    def test_ask_text_and_number(self):
        with mock.patch("builtins.input", return_value="  hello  "):
            self.assertEqual(inst.ask_text("p", "def"), "hello")
        with mock.patch("builtins.input", return_value=""):
            self.assertEqual(inst.ask_text("p", "def"), "def")
            self.assertEqual(inst.ask_number("p", 3, 5), 3)
        with mock.patch("builtins.input", return_value="99"):
            self.assertEqual(inst.ask_number("p", 2, 5), 2)


# --------------------------------------------------------------------------
# install.py end-to-end (fully mocked)
# --------------------------------------------------------------------------


def run_install(argv: list[str], inputs: list[str] | None = None, gpu=None, **mocks):
    """Run install.main with stdout captured and everything risky mocked."""
    patchers = [
        mock.patch.object(mp, "detect_gpu", return_value=gpu),
        mock.patch.object(bs, "find_basalt_exe", side_effect=mocks.pop("find_basalt_exe", lambda *a, **k: None)),
    ]
    for name, val in mocks.items():
        patchers.append(mock.patch.object(bs, name, **val))
    if inputs is not None:
        patchers.append(mock.patch("builtins.input", side_effect=list(inputs)))
    for p in patchers:
        p.start()
    try:
        with redirect_stdout(io.StringIO()) as out:
            rc = inst.main(argv)
        return rc, out.getvalue()
    finally:
        for p in patchers:
            p.stop()


class TestInstallWizard(unittest.TestCase):
    def _base_argv(self, root: Path) -> list[str]:
        return ["--non-interactive", "--skip-download", "--no-path", "--install-dir", str(root)]

    def test_non_interactive_creates_all_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "тест lclaude"
            rc, out = run_install(self._base_argv(root))
            self.assertEqual(rc, 0)
            bin_dir = root / ".local" / "bin"
            claude = root / ".claude"
            for f in ("lclaude.cmd", "lclaude.ps1", "lclaude_cycle.ps1", "model_presets.py", "basalt_setup.py"):
                self.assertTrue((bin_dir / f).is_file(), f)
            for f in ("lclaude.json", "lclaude-local.settings.json", "lclaude-local-mcp.settings.json",
                      "cycle_hook.py", "cycle_system_prompt.md", "model_presets.py", "basalt_setup.py"):
                self.assertTrue((claude / f).is_file(), f)
            cfg = json.loads((claude / "lclaude.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["version"], 2)
            self.assertEqual(cfg["preset"], mp.DEFAULT_PRESET)
            self.assertEqual(cfg["engine"], "basalt-ada")
            self.assertEqual(cfg["context"], mp.PRESETS[mp.DEFAULT_PRESET].context)
            self.assertEqual(cfg["base_url"], "http://127.0.0.1:8080")
            self.assertTrue(cfg["ctx_left"] > 0)

    def test_never_touches_settings_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            (root / ".claude").mkdir(parents=True)
            marker = '{"marker": "do not touch"}'
            (root / ".claude" / "settings.json").write_text(marker, encoding="utf-8")
            rc, _ = run_install(self._base_argv(root))
            self.assertEqual(rc, 0)
            self.assertEqual((root / ".claude" / "settings.json").read_text(encoding="utf-8"), marker)

    def test_idempotent_rerun_preserves_custom_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            argv = self._base_argv(root)
            self.assertEqual(run_install(argv)[0], 0)
            cfg_path = root / ".claude" / "lclaude.json"
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["no_commit"] = True
            cfg["base_url"] = "http://127.0.0.1:9999"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            rc, _ = run_install(argv)
            self.assertEqual(rc, 0)
            cfg2 = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertTrue(cfg2["no_commit"])
            self.assertEqual(cfg2["base_url"], "http://127.0.0.1:9999")
            self.assertEqual(cfg2["version"], 2)

    def test_broken_existing_config_is_replaced_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            (root / ".claude").mkdir(parents=True)
            (root / ".claude" / "lclaude.json").write_text("{ broken json", encoding="utf-8")
            rc, _ = run_install(self._base_argv(root))
            self.assertEqual(rc, 0)
            cfg = json.loads((root / ".claude" / "lclaude.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["version"], 2)

    def test_interactive_wizard_accepts_defaults(self):
        gpu = {"name": "NVIDIA GeForce RTX 4090", "vram_mb": 24576, "compute_cap": "8.9"}
        model_res = {"ok": True, "path": "C:/models/swift.basalt", "url": "u", "error": None}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            exe = Path(tmp) / "basalt.exe"
            exe.write_bytes(b"MZ")
            argv = ["--no-path", "--install-dir", str(root)]
            rc, out = run_install(
                argv,
                inputs=[""] * 12,  # Enter everywhere -> defaults (download_model_pack is mocked)
                gpu=gpu,
                find_basalt_exe=lambda *a, **k: str(exe.resolve()),
                download_model_pack={"return_value": dict(model_res)},
            )
            self.assertEqual(rc, 0)
            cfg = json.loads((root / ".claude" / "lclaude.json").read_text(encoding="utf-8"))
            # GPU 24 GiB -> max_context preset, swift pack recommended
            self.assertEqual(cfg["preset"], "max_context")
            self.assertEqual(cfg["engine"], "basalt-ada")
            self.assertEqual(cfg["model_id"], "swift-qwen4-nvfp4")
            bat = root / ".claude" / "start_basalt.bat"
            self.assertTrue(bat.is_file())
            self.assertIn("serve", bat.read_text(encoding="utf-8"))
            self.assertEqual(cfg["model_path"], model_res["path"])

    def test_interactive_engine_download_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            exe = Path(tmp) / "dl" / "basalt.exe"
            argv = ["--no-path", "--install-dir", str(root)]
            res = {"ok": True, "engine": "basalt-ada", "exe": str(exe), "zip": None, "error": None, "page": "p"}
            rc, out = run_install(
                argv,
                inputs=[""] * 12,
                gpu=None,
                find_basalt_exe=lambda *a, **k: None,
                download_basalt_release={"return_value": res},
                download_model_pack={"return_value": {"ok": False, "path": None, "url": None, "error": "нет сети"}},
            )
            self.assertEqual(rc, 0)
            cfg = json.loads((root / ".claude" / "lclaude.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["basalt_exe"], str(exe))
            # model download failed -> no bat, but install completes
            self.assertFalse((root / ".claude" / "start_basalt.bat").exists())
            self.assertIn("Не удалось скачать модель", out)

    def test_cli_flags_override_recommendations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            argv = self._base_argv(root) + ["--preset", "deep_debug", "--engine", "basalt-ampere"]
            rc, _ = run_install(argv, gpu={"name": "RTX 4090", "vram_mb": 24576, "compute_cap": "8.9"})
            self.assertEqual(rc, 0)
            cfg = json.loads((root / ".claude" / "lclaude.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["preset"], "deep_debug")
            self.assertEqual(cfg["engine"], "basalt-ampere")
            self.assertEqual(cfg["reasoning_effort"], "medium")


if __name__ == "__main__":
    unittest.main()