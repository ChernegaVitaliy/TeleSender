#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the built-in PluginShare plugin (sanitized plugin archives)."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# dotenv import can hang in this environment; provide a harmless stub.
if "dotenv" not in sys.modules:
    _dotenv = types.ModuleType("dotenv")
    _dotenv.load_dotenv = lambda *a, **k: False
    _dotenv.dotenv_values = lambda *a, **k: {}
    _dotenv.find_dotenv = lambda *a, **k: ""
    _dotenv.set_key = lambda *a, **k: (None, None, None)
    sys.modules["dotenv"] = _dotenv

from core.decorators import (  # noqa: E402
    CallbackDecorator,
    CommandDecorator,
    InlineDecorator,
    LoopDecorator,
    WatcherDecorator,
    clear_pending_handlers,
)
from core.localization import PluginLocalization  # noqa: E402

PLUGIN_DIR = ROOT / "plugins" / "internal" / "PluginShare"


def _load_plugin_module():
    """Imports the PluginShare plugin without leaving handlers in the queues."""
    decorators = (
        CommandDecorator,
        WatcherDecorator,
        CallbackDecorator,
        InlineDecorator,
        LoopDecorator,
    )
    saved = {cls: list(cls._pending_handlers) for cls in decorators}
    clear_pending_handlers()
    try:
        spec = importlib.util.spec_from_file_location(
            "telesender_plugin_share_test", PLUGIN_DIR / "plugin.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        clear_pending_handlers()
        for cls, items in saved.items():
            cls._pending_handlers.extend(items)
    return module


SHARE = _load_plugin_module()


class FakeLoader:
    def __init__(self, paths):
        self.paths = dict(paths)

    def get_plugin_path(self, name):
        return self.paths.get(name)


class FakeService:
    def __init__(self, paths):
        self.loader = FakeLoader(paths)
        self.paths = dict(paths)

    def find_plugins(self):
        return sorted(self.paths)


class FakeClient:
    def __init__(self):
        self.sent = []

    async def send_file(self, entity, file, caption=None, parse_mode=None):
        self.sent.append(
            {
                "entity": entity,
                "file": file,
                "caption": caption,
                "parse_mode": parse_mode,
            }
        )


class FakeDoc:
    def __init__(self, size=0):
        self.size = size


class FakeReplyMessage:
    def __init__(self, payload: bytes):
        self.document = FakeDoc(size=len(payload))
        self._payload = payload

    async def download_media(self, file=None):
        return self._payload


class FakeEvent:
    def __init__(self, text, reply_payload: bytes | None = None):
        self.raw_text = text
        self.replies = []
        self.client = FakeClient()
        self._reply_payload = reply_payload

    async def reply(self, text=None, file=None, caption=None, parse_mode=None):
        if file is not None:
            self.replies.append({"file": file, "caption": caption})
        else:
            self.replies.append(text)

    async def get_reply_message(self):
        if self._reply_payload is None:
            return None
        return FakeReplyMessage(self._reply_payload)


def _plugin(bot=None, config=None):
    manifest = json.loads((PLUGIN_DIR / "manifest.json").read_text(encoding="utf-8"))
    if config is None:
        config = json.loads(
            (PLUGIN_DIR / "config.json").read_text(encoding="utf-8")
        )
    return _localized(
        SHARE.PluginSharePlugin(
            db=None, bot=bot, manifest=manifest, config=config
        )
    )


def _localized(plugin):
    localization = PluginLocalization(
        plugin_name="PluginShare",
        lang_dir=str(PLUGIN_DIR / "lang"),
        default_lang="en",
    )
    localization.set_language("en")
    plugin.set_localization(localization)
    return plugin


def _make_plugin_dir(base: Path, name: str = "ShareMe") -> Path:
    plugin_dir = base / name
    plugin_dir.mkdir(parents=True)

    (plugin_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": "shareme.tests",
                "name": name,
                "author": "Tests",
                "version": "2.3.4",
            }
        ),
        encoding="utf-8",
    )
    (plugin_dir / "plugin.py").write_text(
        "from core import Plugin\n\nclass Demo(Plugin):\n    pass\n",
        encoding="utf-8",
    )
    (plugin_dir / "config.json").write_text(
        json.dumps(
            {
                "_version": "2.3.4",
                "enabled": True,
                "greeting": "hello",
                "api_key": "secret-key",
                "nested": {"password": "hunter2", "safe": "ok"},
                "token_list": ["one"],
                "telegram": "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890",
            }
        ),
        encoding="utf-8",
    )
    (plugin_dir / "config.ini").write_text(
        "token = supersecret\nname = demo\n", encoding="utf-8"
    )
    (plugin_dir / "lang").mkdir()
    (plugin_dir / "lang" / "en.json").write_text(
        json.dumps({"password": "Password", "token_label": "Token"}),
        encoding="utf-8",
    )
    (plugin_dir / "safe.txt").write_text("public data", encoding="utf-8")

    # Everything below must never reach the archive.
    (plugin_dir / ".env").write_text("BOT_TOKEN=leak", encoding="utf-8")
    (plugin_dir / "auth.session").write_text("session", encoding="utf-8")
    (plugin_dir / "id_rsa").write_text("private", encoding="utf-8")
    (plugin_dir / "__pycache__").mkdir()
    (plugin_dir / "__pycache__" / "plugin.pyc").write_bytes(b"pyc")
    (plugin_dir / "data").mkdir()
    (plugin_dir / "data" / "cache.json").write_text("{}", encoding="utf-8")
    (plugin_dir / ".git").mkdir()
    (plugin_dir / ".git" / "config").write_text("secret", encoding="utf-8")
    (plugin_dir / "keys").mkdir()
    (plugin_dir / "keys" / "private.pem").write_text("pem", encoding="utf-8")
    return plugin_dir


class TestSanitizers(unittest.TestCase):
    def test_sensitive_keys(self):
        sensitive = [
            "api_key",
            "API_KEY",
            "bot_token",
            "password",
            "client_secret",
            "webhook_url",
            "session_string",
            "auth",
        ]
        safe = ["enabled", "greeting", "prefix", "max_backup_mb"]
        for key in sensitive:
            self.assertTrue(SHARE.is_sensitive_key(key), key)
        for key in safe:
            self.assertFalse(SHARE.is_sensitive_key(key), key)

    def test_sanitize_json_recurses_and_keeps_types(self):
        clean, redacted = SHARE.sanitize_json(
            {
                "enabled": True,
                "api_key": "abc",
                "nested": {"password": "pw", "safe": "ok"},
                "token_list": ["a"],
                "count_secret": 5,
            }
        )
        self.assertEqual(redacted, 4)
        self.assertTrue(clean["enabled"])
        self.assertEqual(clean["api_key"], "")
        self.assertEqual(clean["nested"], {"password": "", "safe": "ok"})
        self.assertEqual(clean["token_list"], [])
        self.assertEqual(clean["count_secret"], 0)

    def test_sanitize_json_redacts_secret_looking_values(self):
        clean, redacted = SHARE.sanitize_json(
            {"telegram": "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890"}
        )
        self.assertEqual(clean["telegram"], "")
        self.assertEqual(redacted, 1)

    def test_sanitize_text_config(self):
        text, redacted = SHARE.sanitize_text_config(
            'TOKEN = "abc"\nname = "demo"\npassword: hunter2\n'
        )
        self.assertIn('TOKEN = ""', text)
        self.assertIn('password: ""', text)
        self.assertIn('name = "demo"', text)
        self.assertEqual(redacted, 2)

    def test_sanitize_text_config_drops_nested_secret_blocks(self):
        text, _ = SHARE.sanitize_text_config(
            "credentials:\n  username: u\n  password: p\n"
            "password: |\n  hunter2\nname: demo\n"
        )
        self.assertNotIn("username", text)
        self.assertNotIn("hunter2", text)
        self.assertIn('credentials: ""', text)
        self.assertIn('password: ""', text)
        self.assertIn("name: demo", text)


class TestBuildShare(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir="/tmp/opencode")
        self.base = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_archive_excludes_secrets_and_sanitizes_configs(self):
        plugin_dir = _make_plugin_dir(self.base)
        outside = self.base / "outside-secret.txt"
        outside.write_text("LEAK", encoding="utf-8")
        try:
            os.symlink(outside, plugin_dir / "leak.txt")
            symlinked = True
        except OSError:
            symlinked = False

        plugin = _plugin()
        payload, info = plugin._build_share("ShareMe", plugin_dir)

        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = set(archive.namelist())

        self.assertEqual(
            names,
            {
                "ShareMe/manifest.json",
                "ShareMe/plugin.py",
                "ShareMe/config.json",
                "ShareMe/config.ini",
                "ShareMe/lang/en.json",
                "ShareMe/safe.txt",
            },
        )
        self.assertFalse(any("leak" in name for name in names))

        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            config = json.loads(archive.read("ShareMe/config.json"))
            config_ini = archive.read("ShareMe/config.ini").decode("utf-8")
            lang = json.loads(archive.read("ShareMe/lang/en.json"))

        self.assertTrue(config["enabled"])
        self.assertEqual(config["greeting"], "hello")
        self.assertEqual(config["api_key"], "")
        self.assertEqual(config["nested"], {"password": "", "safe": "ok"})
        self.assertEqual(config["token_list"], [])
        self.assertEqual(config["telegram"], "")
        self.assertIn('token = ""', config_ini)
        self.assertIn("name = demo", config_ini)

        # Translation files must keep their UI strings untouched.
        self.assertEqual(lang["password"], "Password")
        self.assertEqual(lang["token_label"], "Token")

        # api_key, nested.password, token_list, telegram, config.ini token
        self.assertEqual(info["redacted"], 5)
        self.assertEqual(info["files"], 6)
        if symlinked:
            self.assertEqual(info["skipped"], 1)

    def test_too_large_archive_raises(self):
        plugin_dir = _make_plugin_dir(self.base)
        (plugin_dir / "big.bin").write_bytes(b"x" * (1024 * 1024 + 64))
        plugin = _plugin(config={"_version": "1.0.0", "max_share_mb": 1})

        with self.assertRaises(ValueError):
            plugin._build_share("ShareMe", plugin_dir)

    def test_max_mb_is_clamped(self):
        self.assertEqual(_plugin(config={"max_share_mb": 0})._max_mb(), 1)
        self.assertEqual(_plugin(config={"max_share_mb": 9999})._max_mb(), 100)

    def test_build_share_output_can_be_installed_layout(self):
        plugin_dir = _make_plugin_dir(self.base)
        plugin = _plugin()
        payload, _ = plugin._build_share("ShareMe", plugin_dir)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            infos = SHARE._safe_zip_members(archive, plugin._max_bytes())
            root_prefix, name = SHARE._detect_plugin_root(infos)
            self.assertEqual(name, "ShareMe")
            self.assertEqual(root_prefix, "ShareMe/")


class TestZipInstall(unittest.TestCase):
    def test_rejects_zip_slip(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("../evil.py", "x")
        plugin = _plugin()
        with self.assertRaises(ValueError):
            with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as archive:
                SHARE._safe_zip_members(archive, plugin._max_bytes())

    def test_detects_plugin_root(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("Demo/plugin.py", "x")
            z.writestr("Demo/manifest.json", "{}")
        with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as archive:
            root, name = SHARE._detect_plugin_root(archive.infolist())
        self.assertEqual((root, name), ("Demo/", "Demo"))


class FakeInstallLoader:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.loaded = []
        self.unloaded = []

    @property
    def writable_dir(self):
        return str(self.root)

    def is_internal(self, name):
        return False

    def get_loaded_plugins(self):
        return []

    async def unload_plugin(self, name):
        self.unloaded.append(name)
        return True

    async def load_plugin(self, name):
        self.loaded.append(name)
        return True

    def get_plugin_path(self, name):
        p = self.root / name
        return p if p.exists() else None


class FakeInstallService:
    def __init__(self, root: Path):
        self.loader = FakeInstallLoader(root)

    def find_plugins(self):
        return []

    def get_loaded_plugins(self):
        return self.loader.get_loaded_plugins()

    async def unload_plugin(self, name):
        return await self.loader.unload_plugin(name)

    async def load_plugin(self, name):
        return await self.loader.load_plugin(name)


class TestShareCommand(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir="/tmp/opencode")
        self.base = Path(self._tmp.name)
        self.plugin_dir = _make_plugin_dir(self.base)
        self.bot = types.SimpleNamespace(
            plugin_service=FakeService({"ShareMe": self.plugin_dir})
        )

    def tearDown(self):
        self._tmp.cleanup()

    async def test_share_sends_archive_to_saved_messages(self):
        plugin = _plugin(bot=self.bot)
        event = FakeEvent(".share ShareMe")

        await plugin.share_command(event)

        self.assertEqual(len(event.client.sent), 1)
        sent = event.client.sent[0]
        self.assertEqual(sent["entity"], "me")
        self.assertIn("ShareMe", sent["caption"])
        self.assertIn("2.3.4", sent["caption"])

        payload = sent["file"].getvalue()
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertIn("ShareMe/plugin.py", archive.namelist())
            config = json.loads(archive.read("ShareMe/config.json"))
        self.assertEqual(config["api_key"], "")
        self.assertTrue(any("Saved Messages" in str(r) for r in event.replies))

    async def test_share_replies_with_file_when_saved_disabled(self):
        plugin = _plugin(
            bot=self.bot,
            config={"_version": "1.0.0", "send_to_saved": False},
        )
        event = FakeEvent(".share ShareMe")

        await plugin.share_command(event)

        self.assertEqual(event.client.sent, [])
        files = [item for item in event.replies if isinstance(item, dict)]
        self.assertEqual(len(files), 1)
        self.assertIn("ShareMe", files[0]["caption"])

    async def test_usage_lists_available_plugins(self):
        plugin = _plugin(bot=self.bot)
        event = FakeEvent(".share")

        await plugin.share_command(event)

        self.assertTrue(event.replies)
        self.assertIn("ShareMe", event.replies[-1])

    async def test_unknown_plugin_is_reported(self):
        plugin = _plugin(bot=self.bot)
        event = FakeEvent(".share Missing")

        await plugin.share_command(event)

        self.assertTrue(event.replies)
        self.assertIn("Missing", event.replies[-1])

    async def test_invalid_plugin_folder_is_reported(self):
        broken = self.base / "Broken"
        broken.mkdir()
        self.bot.plugin_service = FakeService({"Broken": broken})
        plugin = _plugin(bot=self.bot)
        event = FakeEvent(".share Broken")

        await plugin.share_command(event)

        self.assertTrue(event.replies)
        self.assertIn("Broken", event.replies[-1])


class TestPlugImportCommand(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir="/tmp/opencode")
        self.base = Path(self._tmp.name)
        self.ext = self.base / "external"
        self.bot = types.SimpleNamespace(plugin_service=FakeInstallService(self.ext))

    def tearDown(self):
        self._tmp.cleanup()

    def _zip_payload(self, name="DemoPlug", extra=None):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(f"{name}/manifest.json", json.dumps({
                "id": "demo.tests", "name": name, "author": "T", "version": "1.2.3"
            }))
            z.writestr(f"{name}/plugin.py", "from core import Plugin\nclass P(Plugin):\n    pass\n")
            z.writestr(f"{name}/config.json", json.dumps({"_version": "1.2.3", "enabled": True}))
            if extra:
                for k, v in extra.items():
                    z.writestr(k, v)
        return buf.getvalue()

    async def test_installs_plugin_from_replied_zip(self):
        payload = self._zip_payload()
        plugin = _plugin(bot=self.bot)
        event = FakeEvent(".plugimport", reply_payload=payload)

        await plugin.plugimport_command(event)

        target = self.ext / "DemoPlug"
        self.assertTrue((target / "plugin.py").exists())
        self.assertTrue((target / "manifest.json").exists())
        self.assertIn("DemoPlug", self.bot.plugin_service.loader.loaded)
        self.assertTrue(any("DemoPlug" in str(r) for r in event.replies))

    async def test_install_hint_requires_reply(self):
        plugin = _plugin(bot=self.bot)
        event = FakeEvent(".plugimport")
        await plugin.plugimport_command(event)
        self.assertTrue(any(".plugimport" in str(r) for r in event.replies))

    async def test_rejects_zip_slip_on_install(self):
        payload = self._zip_payload(extra={"DemoPlug/../../evil.txt": "boom"})
        plugin = _plugin(bot=self.bot)
        event = FakeEvent(".plugimport", reply_payload=payload)

        await plugin.plugimport_command(event)

        self.assertFalse((self.ext / "DemoPlug").exists())
        self.assertFalse((self.base / "evil.txt").exists())
        self.assertTrue(event.replies)


if __name__ == "__main__":
    unittest.main()
