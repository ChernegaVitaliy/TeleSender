#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the internal/external/legacy plugin directory layout."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Workaround: dotenv import hangs in this environment; provide a harmless stub.
if "dotenv" not in sys.modules:
    _dotenv = types.ModuleType("dotenv")
    _dotenv.load_dotenv = lambda *a, **k: False
    _dotenv.dotenv_values = lambda *a, **k: {}
    _dotenv.find_dotenv = lambda *a, **k: ""
    _dotenv.set_key = lambda *a, **k: (None, None, None)
    sys.modules["dotenv"] = _dotenv

os.environ.setdefault("WEB_AUTH_ENABLED", "true")
os.environ.setdefault("WEB_HOST", "127.0.0.1")


PLUGIN_SOURCE = (
    "from core import Plugin\n\n"
    "class DemoPlugin(Plugin):\n"
    "    async def main(self):\n"
    "        pass\n"
)


def _make_plugin(directory: Path, name: str, version: str = "1.0.0") -> Path:
    """Creates a minimal valid plugin folder and returns it."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "manifest.json").write_text(
        json.dumps(
            {
                "id": f"{name.lower()}.demo",
                "name": name,
                "author": "Tests",
                "version": version,
            }
        ),
        encoding="utf-8",
    )
    (directory / "plugin.py").write_text(PLUGIN_SOURCE, encoding="utf-8")
    return directory


class TestPluginLayout(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir="/tmp/opencode")
        self.root = Path(self._tmp.name) / "plugins"
        self.internal = self.root / "internal"
        self.external = self.root / "external"
        self.internal.mkdir(parents=True)
        self.external.mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def _loader(self, **kwargs):
        from core.loader import PluginLoader

        return PluginLoader(plugins_dir=str(self.root), **kwargs)

    def test_default_subdirs_created(self):
        loader = self._loader()
        self.assertEqual(Path(loader.internal_dir), self.internal)
        self.assertEqual(Path(loader.external_dir), self.external)
        self.assertTrue(self.internal.is_dir())
        self.assertTrue(self.external.is_dir())

    def test_find_plugins_discovers_all_roots(self):
        _make_plugin(self.internal / "BuiltinMod", "BuiltinMod")
        _make_plugin(self.external / "UserMod", "UserMod")
        _make_plugin(self.root / "LegacyMod", "LegacyMod")

        loader = self._loader()
        self.assertEqual(
            loader.find_plugins(), ["BuiltinMod", "LegacyMod", "UserMod"]
        )

    def test_external_shadows_internal(self):
        _make_plugin(self.internal / "Shared", "Shared", version="1.0.0")
        _make_plugin(self.external / "Shared", "Shared", version="2.0.0")

        loader = self._loader()
        self.assertEqual(loader.find_plugins(), ["Shared"])
        self.assertEqual(loader.get_plugin_origin("Shared"), "external")
        self.assertEqual(
            loader.get_plugin_path("Shared").resolve(),
            (self.external / "Shared").resolve(),
        )
        self.assertFalse(loader.is_internal("Shared"))

    def test_origin_and_is_internal(self):
        _make_plugin(self.internal / "BuiltinMod", "BuiltinMod")
        _make_plugin(self.external / "UserMod", "UserMod")
        _make_plugin(self.root / "LegacyMod", "LegacyMod")

        loader = self._loader()
        origins = {
            name: loader.get_plugin_origin(name)
            for name in ("BuiltinMod", "UserMod", "LegacyMod", "Missing")
        }
        self.assertEqual(
            origins,
            {
                "BuiltinMod": "internal",
                "UserMod": "external",
                "LegacyMod": "legacy",
                "Missing": None,
            },
        )
        self.assertTrue(loader.is_internal("BuiltinMod"))
        self.assertFalse(loader.is_internal("UserMod"))
        self.assertFalse(loader.is_internal("Missing"))

    def test_writable_dir_is_external(self):
        loader = self._loader()
        self.assertEqual(Path(loader.writable_dir), self.external)

    def test_custom_external_dir(self):
        custom = Path(self._tmp.name) / "custom_external"
        loader = self._loader(external_dir=str(custom))
        self.assertEqual(Path(loader.writable_dir), custom)
        self.assertTrue(custom.is_dir())
        _make_plugin(custom / "CustomMod", "CustomMod")
        self.assertEqual(loader.get_plugin_origin("CustomMod"), "external")

    def test_path_traversal_rejected(self):
        loader = self._loader()
        for bad in ("../evil", "..", "a/b", "a\\b", ".hidden", ""):
            self.assertIsNone(loader.get_plugin_path(bad), bad)
            self.assertIsNone(loader.get_plugin_origin(bad), bad)

    def test_symlink_escape_rejected(self):
        outside = Path(self._tmp.name) / "outside"
        _make_plugin(outside / "Evil", "Evil")
        link = self.external / "Evil"
        try:
            link.symlink_to(outside / "Evil", target_is_directory=True)
        except Exception:
            self.skipTest("symlink not supported")
        loader = self._loader()
        self.assertIsNone(loader.get_plugin_path("Evil"))
        self.assertNotIn("Evil", loader.find_plugins())

    def test_update_rejects_internal_plugin(self):
        _make_plugin(self.internal / "BuiltinMod", "BuiltinMod")
        service = self._service_with_loader()
        result = asyncio.run(service.update_plugin("BuiltinMod"))
        self.assertEqual(result.get("status"), "error")
        self.assertIn("Built-in", result.get("error", ""))

    def test_update_allows_external_plugin_missing_git(self):
        _make_plugin(self.external / "UserMod", "UserMod")
        service = self._service_with_loader()
        result = asyncio.run(service.update_plugin("UserMod"))
        # External plugin exists but has no .git folder -> not an update error
        # about being built-in; it should reach the git validation stage.
        self.assertEqual(result.get("status"), "error")
        self.assertNotIn("Built-in", result.get("error", ""))

    def _service_with_loader(self):
        from src.services.plugin_service import PluginService

        service = PluginService.__new__(PluginService)
        # Reuse a real loader wired to the temp layout, skip full __init__.
        service.loader = self._loader()
        service.logger = __import__("logging").getLogger("test")
        import asyncio as _asyncio

        service._update_lock = _asyncio.Lock()
        return service

    def test_config_derives_dirs_from_plugins_dir(self):
        code = (
            "import os\n"
            "from src.config.config import Config\n"
            "c = Config()\n"
            "print(c.plugins_root)\n"
            "print(c.plugins_internal_dir)\n"
            "print(c.plugins_external_dir)\n"
            "print(c.plugins_dir)\n"
        )
        env = os.environ.copy()
        env["PLUGINS_DIR"] = "custom_root"
        env.pop("PLUGINS_INTERNAL_DIR", None)
        env.pop("PLUGINS_EXTERNAL_DIR", None)
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.strip().splitlines()
        self.assertEqual(
            lines[:4],
            [
                "custom_root",
                os.path.join("custom_root", "internal"),
                os.path.join("custom_root", "external"),
                os.path.join("custom_root", "external"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
