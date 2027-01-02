#!/usr/bin/env python3
"""Tests for the Heroku Userbot compatibility layer."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import textwrap
import types
import unittest
from pathlib import Path
from unittest import mock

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

os.environ.setdefault("HEROKU_NO_GIT", "1")


MODULE_SOURCE = textwrap.dedent(
    '''
    from heroku import loader, utils
    from herokutl import events  # noqa: F401  (alias must resolve to telethon)


    class DemoMod(loader.Module):
        strings = {"name": "Demo"}

        def __init__(self):
            self.ready = False
            self.unloaded = False
            self.inline_ready_called = False
            self.config = loader.ModuleConfig(
                loader.ConfigValue(
                    "greeting",
                    "hello",
                    "Greeting text",
                    validator=loader.validators.String(),
                ),
            )

        async def client_ready(self):
            self.ready = True

        async def inline_ready(self):
            self.inline_ready_called = True

        async def on_unload(self):
            self.unloaded = True

        @loader.command(aliases=["pong"])
        async def pingcmd(self, message):
            self.db.set("DemoMod", "calls", self.db.get("DemoMod", "calls", 0) + 1)
            await utils.answer(message, f"{self.config['greeting']}!")

        @loader.watcher()
        async def watcher(self, message):
            self.db.set("DemoMod", "watched", self.db.get("DemoMod", "watched", 0) + 1)

        @loader.loop(interval=0.02, autostart=True)
        async def ticker(self):
            self.db.set("DemoMod", "loops", self.db.get("DemoMod", "loops", 0) + 1)
    '''
)

OWNER_ONLY_SOURCE = textwrap.dedent(
    '''
    from heroku import loader, utils


    class OwnerMod(loader.Module):
        strings = {"name": "OwnerOnly"}

        @loader.owner
        @loader.command()
        async def secretcmd(self, message):
            await utils.answer(message, "secret")
    '''
)

BROKEN_SOURCE = "raise RuntimeError('intentional load failure')\n"

REPLY_MODULE_SOURCE = textwrap.dedent(
    '''
    from heroku import loader


    class ReplySavedMod(loader.Module):
        strings = {"name": "ReplySaved"}
    '''
)

LIBRARY_SOURCE = textwrap.dedent(
    '''
    from heroku import loader


    class TestLib(loader.Library):
        version = (1, 0, 0)

        async def init(self):
            self.initialized = True
    '''
)


class FakeMe:
    def __init__(self, user_id=123, username="tester"):
        self.id = user_id
        self.username = username
        self.usernames = []
        self.first_name = "Tester"
        self.premium = False
        self.phone = ""

    def __repr__(self):
        return f"<FakeMe {self.id}>"


class FakeBotClient:
    def __init__(self):
        self.handlers = []
        self.tg_id = 999
        self.heroku_me = FakeMe(999, "inline_bot")
        self.hikka_me = self.heroku_me

    async def get_me(self):
        return FakeMe(999, "inline_bot")

    def add_event_handler(self, callback, builder):
        self.handlers.append((callback, builder))

    def remove_event_handler(self, callback, builder):
        if (callback, builder) in self.handlers:
            self.handlers.remove((callback, builder))


class FakeHostInline:
    """Minimal TeleSender inline manager used for arbitration tests."""

    def __init__(self, bot_client):
        self.bot_client = bot_client
        self.matchers = []
        self.callback_matchers = []

    def register_external_inline_matcher(self, matcher):
        self.matchers.append(matcher)

    def unregister_external_inline_matcher(self, matcher):
        try:
            self.matchers.remove(matcher)
        except ValueError:
            pass

    def register_external_callback_matcher(self, matcher):
        self.callback_matchers.append(matcher)

    def unregister_external_callback_matcher(self, matcher):
        try:
            self.callback_matchers.remove(matcher)
        except ValueError:
            pass


class FakeClient:
    api_id = 1
    api_hash = "deadbeef"

    def __init__(self, user_id=123):
        self.user_id = user_id
        self.event_handlers = []
        self.calls = []
        self.sent = []
        self.edited = []
        self.deleted = []
        self.messages = []

    async def get_messages(self, *args, **kwargs):
        return self.messages

    async def get_me(self):
        return FakeMe(self.user_id)

    def add_event_handler(self, callback, builder):
        self.event_handlers.append((callback, builder))

    def remove_event_handler(self, callback, builder):
        if (callback, builder) in self.event_handlers:
            self.event_handlers.remove((callback, builder))

    def build_reply_markup(self, buttons):
        return {"markup": buttons}

    def _get_response_message(self, request, result, input_entity):
        return {"request": request, "result": result, "entity": input_entity}

    async def get_input_entity(self, entity):
        return ("input", entity)

    async def get_entity(self, entity):
        if entity == "missing":
            raise ValueError("missing")
        return ("entity", entity)

    async def iter_admin_log(self, *args, **kwargs):
        if False:  # pragma: no cover
            yield None

    async def get_permissions(self, entity, user):
        return types.SimpleNamespace(is_admin=True, is_creator=False)

    async def send_message(self, *args, **kwargs):
        self.sent.append((args, kwargs))
        return types.SimpleNamespace(id=len(self.sent), message_id=len(self.sent))

    async def edit_message(self, *args, **kwargs):
        self.edited.append((args, kwargs))

    async def delete_messages(self, *args, **kwargs):
        self.deleted.append((args, kwargs))

    async def __call__(self, request):
        self.calls.append(request)
        return types.SimpleNamespace(messages=[], updates=[])


class FakeMessage:
    def __init__(self, text="", *, client=None, out=True, sender_id=123, reply=None):
        self.message = text
        self.raw_text = text
        self._text = None
        self.entities = []
        self.out = out
        self.sender_id = sender_id
        self.chat_id = sender_id
        self.id = 1
        self.is_private = True
        self.is_group = False
        self.is_channel = False
        self.mentioned = False
        self.edit_date = None
        self.reply_to_msg_id = None
        self.sticker = None
        self.dice = None
        self.audio = None
        self.video = None
        self.photo = None
        self.document = None
        self.media = None
        self.via_bot_id = None
        self.fwd_from = None
        self.client = client
        self._reply = reply
        self.edits = []
        self.replies = []

    async def edit(self, text, **kwargs):
        self.edits.append(text)
        self.last_edit_kwargs = kwargs
        self.message = text
        return self

    async def respond(self, text, **kwargs):
        self.replies.append(text)
        self.last_reply_kwargs = kwargs
        return self

    async def reply(self, text, **kwargs):
        self.replies.append(text)
        self.last_reply_kwargs = kwargs
        return self

    async def delete(self, **kwargs):
        return None

    async def get_reply_message(self):
        return self._reply

    async def download_media(self, *args, **kwargs):
        return b""


class FakeEvent:
    def __init__(self, text, *, client=None, out=True, sender_id=123, **kwargs):
        self.message = FakeMessage(
            text, client=client, out=out, sender_id=sender_id, **kwargs
        )
        self.raw_text = text
        self.out = out
        self.sender_id = sender_id
        self.chat_id = sender_id
        self.id = 1
        self.is_private = True
        self.is_group = False
        self.is_channel = False
        self.mentioned = False
        self.sticker = None
        self.dice = None
        self.audio = None
        self.via_bot_id = None


class FakeReply:
    def __init__(self, text=None, document=None, data=b""):
        self.text = text
        self.raw_text = text
        self.document = document
        self._data = data

    async def download_media(self, *args, **kwargs):
        return self._data


class CompatTestCase(unittest.IsolatedAsyncioTestCase):
    module_source = MODULE_SOURCE

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="heroku-compat-")
        self.root = Path(self._tmp.name)
        self.base_path = self.root / "data"
        self.modules_dir = self.root / "modules"
        self.base_path.mkdir(parents=True)
        self.modules_dir.mkdir(parents=True)
        if self.module_source:
            (self.modules_dir / "demo.py").write_text(self.module_source, encoding="utf-8")

        from src.compatibility import HerokuCompatibility

        self.HerokuCompatibility = HerokuCompatibility
        self.client = FakeClient()
        self.compat = HerokuCompatibility(
            self.client,
            base_path=self.base_path,
            modules_dir=self.modules_dir,
            allowed_users=[123],
            owner_id=123,
        )

    async def asyncTearDown(self):
        try:
            await self.compat.stop()
        finally:
            self._tmp.cleanup()

    async def start(self):
        await self.compat.start()
        return self.compat


class TestImportsAndAliases(unittest.TestCase):
    def test_aliases_and_public_api(self):
        from src.compatibility import HerokuCompatibility
        import heroku
        import herokutl
        import telethon
        import src.compatibility.heroku as aliased

        self.assertIs(herokutl, telethon)
        self.assertIs(aliased, heroku)
        self.assertTrue(hasattr(heroku.loader, "Module"))
        self.assertTrue(hasattr(heroku.loader, "command"))
        self.assertTrue(hasattr(heroku.loader, "owner"))
        self.assertTrue(hasattr(heroku.loader, "loop"))
        self.assertTrue(hasattr(heroku.loader, "Library"))
        self.assertTrue(hasattr(heroku.types, "ModuleConfig"))
        self.assertTrue(hasattr(heroku.types, "ConfigValue"))
        self.assertTrue(hasattr(heroku.inline.core, "InlineManager"))
        self.assertTrue(issubclass(HerokuCompatibility, object))

        from heroku.inline import (
            bot_pm,
            events as inline_events,
            form,
            gallery,
            list as inline_list,
            query_gallery,
            types as inline_types,
        )

        for module in (
            bot_pm,
            form,
            gallery,
            inline_list,
            query_gallery,
            inline_events,
            inline_types,
        ):
            self.assertIsNotNone(module)

    def test_shims_are_optional_only(self):
        from src.compatibility.shims import install_optional_shims

        installed = install_optional_shims()
        # Calling again must be idempotent.
        self.assertEqual(install_optional_shims(), [])
        for name in installed:
            self.assertIn(name, sys.modules)

    def test_yaml_shim_decodes_quoted_escapes(self):
        from src.compatibility.shims import install_optional_shims

        install_optional_shims()
        from ruamel.yaml import YAML

        data = YAML(typ="safe").load(
            'en:\n'
            '  board: "line1\\nline2 <b>bold</b>"\n'
            "  quote: 'it''s'\n"
            '  tab: "a\\tb"\n'
        )
        self.assertEqual(data["en"]["board"], "line1\nline2 <b>bold</b>")
        self.assertEqual(data["en"]["quote"], "it's")
        self.assertEqual(data["en"]["tab"], "a\tb")


class TestRuntime(CompatTestCase):
    async def test_registry_lifecycle_and_adapter(self):
        compat = await self.start()

        self.assertTrue(compat.started)
        self.assertIs(compat.client._client, self.client)
        self.assertEqual(compat.client.tg_id, 123)
        self.assertEqual(compat.client.heroku_me.id, 123)
        self.assertEqual(
            {"dlmod", "dlm", "loadmod", "lm", "unloadmod", "ulm", "addrepo", "delrepo"},
            set(compat.list_commands()) & {
                "dlmod", "dlm", "loadmod", "lm", "unloadmod", "ulm", "addrepo", "delrepo"
            },
        )
        self.assertIn("DemoMod", compat.list_modules())
        demo = next(m for m in compat.modules.modules if m.__class__.__name__ == "DemoMod")
        self.assertTrue(demo.ready)
        self.assertEqual(demo.config["greeting"], "hello")
        self.assertEqual(demo.tg_id, 123)
        self.assertIs(demo.client, compat.client)
        self.assertIs(demo._client, compat.client)
        self.assertIs(demo.db, compat.db)
        self.assertIs(demo._db, compat.db)
        self.assertEqual(demo.get_prefix(), ".")
        # Event handlers are registered on the real client only.
        self.assertTrue(self.client.event_handlers)
        self.assertIs(compat.modules.inline, compat.client.inline)

    async def test_host_client_runtime_is_mirrored_and_restored(self):
        compat = await self.start()

        # Real Telethon messages expose the host client as ``message.client``,
        # so the Heroku runtime must be visible there too.
        self.assertIs(self.client.loader, compat.modules)
        self.assertIs(self.client.inline, compat.modules.inline)
        self.assertIs(self.client.dispatcher, compat.dispatcher)
        self.assertEqual(self.client.tg_id, 123)
        self.assertEqual(self.client.heroku_me.id, 123)

        # A message backed by the *host* client can resolve the inline manager
        # through ``message.client.loader`` (the reported AttributeError path).
        raw_message = FakeMessage("hello", client=self.client)
        self.assertIs(raw_message.client.loader, compat.modules)
        normalized = raw_message.client.loader.inline._normalize_markup(
            {"text": "ok", "data": "cb"}
        )
        self.assertEqual(normalized, [[{"text": "ok", "data": "cb"}]])

        await compat.stop()
        for attr in ("loader", "inline", "heroku_db", "dispatcher", "tg_id"):
            self.assertFalse(hasattr(self.client, attr), attr)

    async def test_command_execution_and_watchers(self):
        compat = await self.start()
        demo = next(m for m in compat.modules.modules if m.__class__.__name__ == "DemoMod")

        event = FakeEvent(".ping", client=compat.client)
        await compat.dispatcher.handle_command(event)
        await asyncio.sleep(0.15)
        self.assertIn("hello!", event.message.edits)
        self.assertEqual(compat.db.get("DemoMod", "calls", 0), 1)

        watched = FakeEvent("a normal message", client=compat.client)
        await compat.dispatcher.handle_incoming(watched)
        await asyncio.sleep(0.1)
        self.assertEqual(compat.db.get("DemoMod", "watched", 0), 1)

        # The command registry is separate from the native plugin registry.
        self.assertIsNot(compat.modules.commands, {})
        self.assertEqual(compat.get_command("ping").__self__, demo)

    async def test_permissions_enforced(self):
        (self.modules_dir / "owner.py").write_text(OWNER_ONLY_SOURCE, encoding="utf-8")
        compat = await self.start()
        handler = compat.get_command("secret")
        self.assertIsNotNone(handler)

        allowed = FakeMessage(".secret", client=compat.client, out=False, sender_id=123)
        self.assertTrue(
            await compat.dispatcher.security.check(allowed, handler)
        )

        denied_group = FakeMessage(
            ".secret", client=compat.client, out=False, sender_id=999
        )
        denied_group.is_private = False
        denied_group.is_group = True
        # Owner-only command must be denied for a random user.
        self.assertFalse(
            await compat.dispatcher.security.check(denied_group, handler)
        )

        # The TeleSender allowed_users guard is also applied before dispatch.
        compat.allowed_users = {123}
        self.assertFalse(compat._is_allowed(999))
        self.assertTrue(compat._is_allowed(123))

    async def test_database_pointer_and_account_isolation(self):
        compat = await self.start()
        compat.db.set("DemoMod", "value", {"nested": [1, 2]})
        pointer = compat.db.pointer("DemoMod", "items", [])
        pointer.append("one")
        compat.db.save()

        file_one = self.base_path / "config-123.json"
        self.assertTrue(file_one.exists())
        payload = json.loads(file_one.read_text(encoding="utf-8"))
        self.assertEqual(payload["DemoMod"]["value"], {"nested": [1, 2]})
        self.assertEqual(payload["DemoMod"]["items"], ["one"])
        # No SQLite database is created by the compatibility layer.
        self.assertFalse((self.base_path / "telesender.db").exists())

        # A second account gets a separate JSON file and separate namespace.
        other = self.HerokuCompatibility(
            FakeClient(user_id=456),
            base_path=self.base_path,
            modules_dir=self.modules_dir,
            allowed_users=[456],
            owner_id=456,
        )
        await other.start()
        try:
            self.assertNotEqual(other.db.get("DemoMod", "value"), {"nested": [1, 2]})
            other.db.set("DemoMod", "value", "other-account")
            self.assertTrue((self.base_path / "config-456.json").exists())
            self.assertEqual(
                json.loads(file_one.read_text(encoding="utf-8"))["DemoMod"]["value"],
                {"nested": [1, 2]},
            )
        finally:
            await other.stop()

    async def test_module_config_validation(self):
        await self.start()
        from heroku import loader

        config = loader.ModuleConfig(
            loader.ConfigValue(
                "number", 5, "A number", validator=loader.validators.Integer(minimum=1)
            ),
            loader.ConfigValue(
                "choice", "a", "A choice", validator=loader.validators.Choice(["a", "b"])
            ),
        )
        self.assertEqual(config["number"], 5)
        config["number"] = 10
        self.assertEqual(config["number"], 10)
        with self.assertRaises(Exception):
            config["number"] = 0
        with self.assertRaises(Exception):
            config["choice"] = "c"
        self.assertIn("number", list(config))

    async def test_module_config_persists_across_restart(self):
        compat = await self.start()
        compat.db.set("DemoMod", "__config__", {"greeting": "persisted"})
        await compat.stop()

        restarted = self.HerokuCompatibility(
            FakeClient(user_id=123),
            base_path=self.base_path,
            modules_dir=self.modules_dir,
            allowed_users=[123],
            owner_id=123,
        )
        await restarted.start()
        try:
            demo = next(
                m for m in restarted.modules.modules if m.__class__.__name__ == "DemoMod"
            )
            self.assertEqual(demo.config["greeting"], "persisted")
        finally:
            await restarted.stop()

    async def test_module_config_assignment_is_persisted(self):
        compat = await self.start()
        demo = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "DemoMod"
        )
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )

        demo.config["greeting"] = "typed"
        self.assertTrue(await loader_mod._persist_configs())
        self.assertEqual(
            compat.db.get("DemoMod", "__config__", {}).get("greeting"),
            "typed",
        )
        # A second run with no changes must not rewrite the value.
        self.assertFalse(await loader_mod._persist_configs())

    async def test_sync_config_flush_persists_on_exit(self):
        compat = await self.start()
        demo = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "DemoMod"
        )
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )

        demo.config["greeting"] = "flushed-on-exit"
        # The synchronous flush is what the atexit hook invokes.
        self.assertTrue(loader_mod._persist_configs_sync())
        self.assertFalse(loader_mod._persist_configs_sync())

        restarted = self.HerokuCompatibility(
            FakeClient(user_id=123),
            base_path=self.base_path,
            modules_dir=self.modules_dir,
            allowed_users=[123],
            owner_id=123,
        )
        await restarted.start()
        try:
            reloaded = next(
                m for m in restarted.modules.modules if m.__class__.__name__ == "DemoMod"
            )
            self.assertEqual(reloaded.config["greeting"], "flushed-on-exit")
        finally:
            await restarted.stop()

    async def test_prefix_override(self):
        compat = await self.start()
        compat.db.set("heroku.main", "command_prefix", "!")
        self.assertEqual(compat.modules.get_prefix(), "!")

        event = FakeEvent("!ping", client=compat.client)
        await compat.dispatcher.handle_command(event)
        await asyncio.sleep(0.05)
        self.assertIn("hello!", event.message.edits)

        # The old default prefix must no longer trigger the command.
        ignored = FakeEvent(".ping", client=compat.client)
        await compat.dispatcher.handle_command(ignored)
        await asyncio.sleep(0.05)
        self.assertEqual(ignored.message.edits, [])

    async def test_corrupt_database_is_recovered(self):
        corrupt = self.base_path / "config-123.json"
        corrupt.write_text("{ this is not valid json", encoding="utf-8")

        compat = await self.start()
        self.assertEqual(compat.db.get("DemoMod", "calls", 0), 0)
        compat.db.set("DemoMod", "recovered", True)
        payload = json.loads(corrupt.read_text(encoding="utf-8"))
        self.assertTrue(payload["DemoMod"]["recovered"])

    async def test_no_conflict_with_native_plugin_registry(self):
        from core import PluginLoader

        native_dir = self.root / "plugins"
        plugin_dir = native_dir / "nativeecho"
        plugin_dir.mkdir(parents=True)
        (plugin_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "id": "nativeecho.tester",
                    "name": "NativeEcho",
                    "author": "tester",
                    "version": "1.0.0",
                }
            ),
            encoding="utf-8",
        )
        (plugin_dir / "plugin.py").write_text(
            textwrap.dedent(
                '''
                from core import Plugin, command

                class NativeEcho(Plugin):
                    async def main(self):
                        pass

                    @command(command="native_echo")
                    async def native_echo(self, event):
                        await event.reply("native")
                '''
            ),
            encoding="utf-8",
        )

        native = PluginLoader(plugins_dir=str(native_dir))
        self.assertEqual(await native.load_all_plugins(), 1)
        self.assertIsNotNone(native.registry.get_command("native_echo"))

        compat = await self.start()
        self.assertIsNotNone(compat.get_command("ping"))
        self.assertIsNone(compat.get_command("native_echo"))
        # The native registry is left exactly as it was.
        self.assertIsNotNone(native.registry.get_command("native_echo"))
        self.assertIsNone(native.registry.get_command("ping"))

    async def test_loop_starts_and_stops_on_unload(self):
        compat = await self.start()
        demo = next(m for m in compat.modules.modules if m.__class__.__name__ == "DemoMod")
        for _ in range(50):
            if compat.db.get("DemoMod", "loops", 0) > 0:
                break
            await asyncio.sleep(0.02)
        self.assertGreater(compat.db.get("DemoMod", "loops", 0), 0)

        watchers_before = list(compat.modules.watchers)
        demo_watchers = [
            watcher
            for watcher in watchers_before
            if getattr(watcher, "__self__", None) is demo
        ]
        self.assertTrue(demo_watchers)

        await compat.modules.unload_module("DemoMod")
        await asyncio.sleep(0.05)
        after_unload = compat.db.get("DemoMod", "loops", 0)
        await asyncio.sleep(0.12)
        self.assertLessEqual(compat.db.get("DemoMod", "loops", 0), after_unload + 1)
        self.assertTrue(demo.unloaded)
        self.assertNotIn("ping", compat.modules.commands)
        # Built-in modules may keep their own watchers; only the unloaded
        # module's watchers must be gone.
        self.assertFalse(
            any(
                getattr(watcher, "__self__", None) is demo
                for watcher in compat.modules.watchers
            )
        )
        self.assertEqual(
            len(compat.modules.watchers),
            len(watchers_before) - len(demo_watchers),
        )

    async def test_load_error_is_isolated(self):
        (self.modules_dir / "broken.py").write_text(BROKEN_SOURCE, encoding="utf-8")
        compat = await self.start()
        self.assertIn("DemoMod", compat.list_modules())
        self.assertNotIn("BrokenMod", compat.list_modules())
        self.assertIsNotNone(compat.get_command("ping"))

    async def test_management_dlmod_and_unload(self):
        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )
        source = textwrap.dedent(
            '''
            from heroku import loader, utils

            class DownloadedMod(loader.Module):
                strings = {"name": "Downloaded"}

                async def on_dlmod(self):
                    self.db.set("DownloadedMod", "dlmod", True)

                @loader.command()
                async def downloadedcmd(self, message):
                    await utils.answer(message, "downloaded")
            '''
        )
        message = FakeMessage(".dlmod", client=compat.client)
        message._reply = FakeReply(text=source)
        await loader_mod.dlmodcmd(message)
        self.assertIn("DownloadedMod", compat.list_modules())
        self.assertIn("downloaded", compat.modules.commands)
        self.assertTrue(compat.db.get("DownloadedMod", "dlmod", False))

        unload = FakeMessage(".unloadmod DownloadedMod", client=compat.client)
        await loader_mod.unloadmodcmd(unload)
        self.assertNotIn("DownloadedMod", compat.list_modules())
        self.assertNotIn("downloaded", compat.modules.commands)

    async def test_ml_sends_module_as_file(self):
        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )

        empty = FakeMessage(".ml", client=compat.client)
        await loader_mod.mlcmd(empty)
        self.assertIn("specify arguments", empty.edits[-1])

        message = FakeMessage(".ml DemoMod", client=compat.client)
        await loader_mod.mlcmd(message)
        file = message.last_edit_kwargs["file"]
        self.assertEqual(file.name, "Demo.py")
        self.assertIn("class DemoMod(loader.Module)", file.read().decode("utf-8"))
        self.assertIn("File of", message.edits[-1])
        self.assertIn(".lm", message.edits[-1])

        fuzzy = FakeMessage(".ml DemMo", client=compat.client)
        await loader_mod.mlcmd(fuzzy)
        self.assertEqual(fuzzy.last_edit_kwargs["file"].name, "Demo.py")
        self.assertIn("No exact match", fuzzy.edits[-1])

        restricted = FakeMessage(".ml LoaderRestrictor", client=compat.client)
        await loader_mod.mlcmd(restricted)
        self.assertIn("cannot be exported", restricted.edits[-1])
        self.assertNotIn("file", restricted.last_edit_kwargs)

    async def test_ml_shows_install_link_for_url_loaded_module(self):
        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )
        source = textwrap.dedent(
            '''
            from heroku import loader

            class FromUrlMod(loader.Module):
                strings = {"name": "FromUrl"}
            '''
        )
        url = "https://example.com/modules/from_url.py"
        with mock.patch.dict(
            loader_mod.load_module.__func__.__globals__,
            {"fetch_text": lambda *a, **k: source},
        ):
            message = FakeMessage(f".dlmod {url}", client=compat.client)
            await loader_mod.dlmodcmd(message)
            self.assertIn("FromUrlMod", compat.list_modules())

        exported = FakeMessage(".ml FromUrlMod", client=compat.client)
        await loader_mod.mlcmd(exported)
        self.assertIn(f".dlm {url}", exported.edits[-1])
        self.assertEqual(
            compat.db.get("LoaderMod", "loaded_modules", {}).get("FromUrlMod"),
            url,
        )
        # Simulate a restart: startup must not wipe the saved download URL.
        loader_mod.update_modules_in_db()
        self.assertEqual(
            compat.db.get("LoaderMod", "loaded_modules", {}).get("FromUrlMod"),
            url,
        )

    async def test_loader_restrictor_blocks_module_installs(self):
        from src.compatibility.heroku.builtin.loader import MODULE_LOADING_FAILED

        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )
        inline = loader_mod.inline
        previous_complete = inline.init_complete
        inline.init_complete = True
        inline.bot_username = "TeleSenderBot"
        try:
            source = textwrap.dedent(
                '''
                from heroku import loader

                class GatedMod(loader.Module):
                    strings = {"name": "Gated"}
                '''
            )

            for cmd in ("dlmodcmd", "loadmodcmd"):
                message = FakeMessage(f".{cmd}", client=compat.client)
                message._reply = FakeReply(text=source)
                await getattr(loader_mod, cmd)(message)
                self.assertIn("complete the test", message.edits[-1])
            self.assertNotIn("GatedMod", compat.list_modules())

            message = FakeMessage(".dlmod", client=compat.client)
            self.assertEqual(
                await loader_mod.download_and_install("anything", message),
                MODULE_LOADING_FAILED,
            )
            self.assertIn("complete the test", message.edits[-1])

            compat.db.set("LoaderRestrictor", "passed", True)

            message = FakeMessage(".dlmod", client=compat.client)
            message._reply = FakeReply(text=source)
            await loader_mod.dlmodcmd(message)
            self.assertIn("GatedMod", compat.list_modules())
        finally:
            inline.init_complete = previous_complete

    async def test_lm_supports_common_module_shapes(self):
        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )

        # 1. ``from heroku.loader import Module`` must not make the loader
        #    instantiate the base Module class instead of the real one.
        imported_base = textwrap.dedent(
            '''
            from heroku.loader import Module, command

            class ImportedBaseMod(Module):
                strings = {"name": "ImportedBase"}

                @command()
                async def importedbasecmd(self, message):
                    pass
            '''
        )
        message = FakeMessage(".lm", client=compat.client)
        message._reply = FakeReply(text=imported_base)
        await loader_mod.lmcmd(message)
        self.assertIn("ImportedBaseMod", compat.list_modules())
        self.assertNotIn("Module", compat.list_modules())
        self.assertIn("importedbase", compat.modules.commands)

        # 1b. A helper Library defined above the module class must not shadow
        #     the actual module.
        mixed = textwrap.dedent(
            '''
            from heroku import loader

            class HelperLib(loader.Library):
                version = (1, 0, 0)

            class MixedMod(loader.Module):
                strings = {"name": "Mixed"}

                @loader.command()
                async def mixedcmd(self, message):
                    pass
            '''
        )
        message = FakeMessage(".lm", client=compat.client)
        message._reply = FakeReply(text=mixed)
        await loader_mod.lmcmd(message)
        self.assertIn("MixedMod", compat.list_modules())
        self.assertNotIn("HelperLib", compat.list_modules())
        self.assertIn("mixed", compat.modules.commands)

        # 2. Legacy Heroku/FTG ``register(cb)`` style.
        legacy = textwrap.dedent(
            '''
            from heroku import loader

            def register(cb):
                class LegacyMod(loader.Module):
                    strings = {"name": "Legacy"}

                    @loader.command()
                    async def legacycmd(self, message):
                        pass

                cb(LegacyMod())
            '''
        )
        message = FakeMessage(".lm", client=compat.client)
        message._reply = FakeReply(text=legacy)
        await loader_mod.lmcmd(message)
        self.assertIn("LegacyMod", compat.list_modules())
        self.assertIn("legacy", compat.modules.commands)

        # 3. A library loaded through .lm is registered as a library, not as a
        #    command module.
        message = FakeMessage(".lm", client=compat.client)
        message._reply = FakeReply(text=LIBRARY_SOURCE)
        await loader_mod.lmcmd(message)
        names = {lib.__class__.__name__ for lib in compat.modules.libraries}
        self.assertIn("TestLib", names)
        self.assertNotIn("TestLib", compat.list_modules())
        self.assertTrue(compat.modules.libraries[-1].initialized)

    async def test_lm_bool_register_reports_clear_error(self):
        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )
        broken = "def register(name):\n    return False\n"
        message = FakeMessage(".lm", client=compat.client)
        message._reply = FakeReply(text=broken)
        await loader_mod.lmcmd(message)

        self.assertTrue(message.edits)
        error = message.edits[-1]
        self.assertIn("Loading failed", error)
        self.assertNotIn("'bool' object has no attribute", error)

    async def test_loader_errors_are_localised(self):
        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )

        empty = FakeMessage(".dlmod", client=compat.client)
        await loader_mod.dlmodcmd(empty)
        self.assertIn("Provide a module to load", empty.edits[-1])
        self.assertNotIn("Pass a URL", empty.edits[-1])

        # Restart with Ukrainian langpack and ensure the same error is translated.
        self.compat.db.set("heroku.translations", "lang", "ua")
        await compat.stop()
        compat = self.HerokuCompatibility(
            self.client,
            base_path=self.base_path,
            modules_dir=self.modules_dir,
            allowed_users=[123],
            owner_id=123,
        )
        await compat.start()
        try:
            loader_mod = next(
                m
                for m in compat.modules.modules
                if m.__class__.__name__ == "LoaderMod"
            )
            empty = FakeMessage(".dlmod", client=compat.client)
            await loader_mod.dlmodcmd(empty)
            self.assertIn("Вкажи модуль для завантаження", empty.edits[-1])
            self.assertNotIn("Pass a URL", empty.edits[-1])

            unknown = FakeMessage(".unloadmod NoSuchMod", client=compat.client)
            await loader_mod.unloadmodcmd(unknown)
            self.assertIn("не знайдено", unknown.edits[-1])
        finally:
            await compat.stop()

    async def test_html_parse_mode_is_forwarded_and_restored(self):
        from heroku import utils

        self.assertFalse(hasattr(self.client, "parse_mode"))
        compat = await self.start()
        self.assertEqual(self.client.parse_mode, "html")

        message = FakeMessage("", client=compat.client, out=True)
        await utils.answer(message, "<b>Bold</b> and <i>italic</i>")
        self.assertTrue(message.edits)
        parse = message.last_edit_kwargs["parse_mode"]
        text, entities = parse(message.edits[-1])
        self.assertEqual(text, "Bold and italic")
        self.assertTrue(entities)

        # On a real Telethon ``Message``, ``message.client`` is the host
        # client (not the proxy).  Formatting must work there too.
        raw_message = FakeMessage("", client=self.client, out=True)
        await utils.answer(raw_message, "<b>Raw</b>")
        self.assertTrue(raw_message.edits)
        parse = raw_message.last_edit_kwargs["parse_mode"]
        text, entities = parse(raw_message.edits[-1])
        self.assertEqual(text, "Raw")
        self.assertTrue(entities)

        await compat.stop()
        self.assertIsNone(self.client.parse_mode)

    async def test_loader_install_helpers(self):
        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )

        class FakeProc:
            def __init__(self, returncode):
                self.returncode = returncode

            async def communicate(self):
                return (b"", b"")

        async def fake_exec(*args, **kwargs):
            return FakeProc(0)

        with mock.patch("asyncio.create_subprocess_exec", side_effect=fake_exec) as exec_mock:
            with mock.patch("shutil.which", return_value="/usr/bin/apt"):
                self.assertTrue(await loader_mod.install_requirements(["requests"]))
                self.assertTrue(await loader_mod.install_packages(["ffmpeg"]))
            self.assertGreaterEqual(exec_mock.await_count, 2)
            command = exec_mock.await_args_list[0].args
            self.assertIn("-m", command)
            self.assertIn("pip", command)

        async def failing_exec(*args, **kwargs):
            return FakeProc(1)

        with mock.patch("asyncio.create_subprocess_exec", side_effect=failing_exec):
            with mock.patch("shutil.which", return_value="/usr/bin/apt"):
                self.assertFalse(await loader_mod.install_requirements(["missing"]))
                self.assertFalse(await loader_mod.install_packages(["missing"]))

    async def test_lm_imports_dependency_installed_into_user_site(self):
        from src.compatibility import heroku as heroku_pkg

        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )
        dep = "heroku_user_site_dependency"
        sys.modules.pop(dep, None)

        with tempfile.TemporaryDirectory() as user_site:
            source = textwrap.dedent(
                f'''
                import {dep}
                from heroku import loader

                class UserSiteMod(loader.Module):
                    strings = {{"name": "UserSite"}}

                    @loader.command()
                    async def usersitecmd(self, message):
                        pass
                '''
            )

            class FakeProc:
                returncode = 0

                async def communicate(self):
                    return (b"", b"")

            async def fake_exec(*args, **kwargs):
                (Path(user_site) / f"{dep}.py").write_text("", encoding="utf-8")
                return FakeProc()

            try:
                with (
                    mock.patch("site.getusersitepackages", return_value=user_site),
                    mock.patch.object(heroku_pkg.loader, "USER_INSTALL", True),
                    mock.patch("asyncio.create_subprocess_exec", side_effect=fake_exec),
                ):
                    message = FakeMessage(".lm", client=compat.client)
                    message._reply = FakeReply(text=source)
                    await loader_mod.lmcmd(message)

                self.assertIn("UserSiteMod", compat.list_modules())
                self.assertIn("usersite", compat.modules.commands)
            finally:
                sys.modules.pop(dep, None)
                if user_site in sys.path:
                    sys.path.remove(user_site)

    async def test_load_module_installs_requirements_and_updates_db(self):
        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )
        self.assertTrue(loader_mod.fully_loaded)
        self.assertIn(
            "DemoMod", compat.db.get("LoaderMod", "loaded_modules", {})
        )

        source = textwrap.dedent(
            '''
            # requires: imaginary-dependency

            from heroku import loader
            from herokutl import events  # noqa: F401

            class RequiresMod(loader.Module):
                strings = {"name": "Requires"}

                @loader.command()
                async def requirescmd(self, message):
                    pass
            '''
        )
        installer = mock.AsyncMock(return_value=True)
        with mock.patch.object(loader_mod, "install_requirements", installer):
            self.assertTrue(
                await loader_mod.load_module(
                    source, FakeMessage(".lm", client=compat.client), "requires"
                )
            )
        installer.assert_awaited_once_with(["imaginary-dependency"])
        self.assertIn("RequiresMod", compat.list_modules())
        self.assertIn("requires", compat.modules.commands)

    async def test_load_module_installs_missing_import(self):
        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )
        dependency = "heroku_fake_optional_dependency"
        sys.modules.pop(dependency, None)

        source = textwrap.dedent(
            f'''
            import {dependency}
            from heroku import loader

            class MissingDepMod(loader.Module):
                strings = {{"name": "MissingDep"}}

                @loader.command()
                async def missingdepcmd(self, message):
                    pass
            '''
        )

        requested = []

        async def installer(requirements):
            requested.append(list(requirements))
            sys.modules[dependency] = types.ModuleType(dependency)
            return True

        try:
            with mock.patch.object(
                loader_mod, "install_requirements", side_effect=installer
            ):
                self.assertTrue(
                    await loader_mod.load_module(
                        source,
                        FakeMessage(".lm", client=compat.client),
                        "missingdep",
                    )
                )
        finally:
            sys.modules.pop(dependency, None)

        self.assertTrue(any(dependency in req for req in requested))
        self.assertIn("MissingDepMod", compat.list_modules())

    async def test_repo_helpers_and_download_and_install(self):
        from src.compatibility.heroku.builtin.loader import (
            MODULE_LOADING_FAILED,
            MODULE_LOADING_SUCCESS,
        )

        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )
        repo = "https://example.com/modules"
        loader_mod.config["MODULES_REPO"] = repo
        loader_mod.config["ADDITIONAL_REPOS"] = []

        remote_source = textwrap.dedent(
            '''
            from heroku import loader
            from herokutl import events  # noqa: F401

            class RemoteMod(loader.Module):
                strings = {"name": "Remote"}

                @loader.command()
                async def remotecmd(self, message):
                    pass
            '''
        )

        def fake_fetch(url, **kwargs):
            if url.endswith("/full.txt"):
                return "remote\nmissing\n"
            if url.endswith("/remote.py"):
                return remote_source
            raise AssertionError(f"unexpected fetch: {url}")

        module_globals = loader_mod.load_module.__func__.__globals__
        with mock.patch.dict(module_globals, {"fetch_text": fake_fetch}):
            repo_list = await loader_mod.get_repo_list()
            self.assertIn(repo, repo_list)
            self.assertEqual(
                sorted(repo_list[repo].values()),
                sorted([f"{repo}/remote.py", f"{repo}/missing.py"]),
            )
            links = await loader_mod.get_links_list()
            self.assertIn(f"{repo}/remote.py", links)
            self.assertGreaterEqual(loader_mod.inspect_cache(), 2)

            self.assertEqual(
                await loader_mod.download_and_install(
                    "remote", FakeMessage(".lm", client=compat.client)
                ),
                MODULE_LOADING_SUCCESS,
            )
            self.assertIn("RemoteMod", compat.list_modules())

            self.assertEqual(
                await loader_mod.download_and_install("absent"), MODULE_LOADING_FAILED
            )

        flushed = loader_mod.flush_cache()
        self.assertGreaterEqual(flushed, 2)
        self.assertEqual(loader_mod.inspect_cache(), 0)

    async def test_lm_installs_declared_requirements(self):
        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )
        source = textwrap.dedent(
            '''
            # requires: imaginary-package

            from heroku import loader

            class DeclaredReqMod(loader.Module):
                strings = {"name": "DeclaredReq"}

                @loader.command()
                async def declaredreqcmd(self, message):
                    pass
            '''
        )
        installer = mock.AsyncMock(return_value=True)
        message = FakeMessage(".lm", client=compat.client)
        message._reply = FakeReply(text=source)
        with mock.patch.object(loader_mod, "install_requirements", installer):
            await loader_mod.lmcmd(message)

        installer.assert_awaited()
        self.assertIn("imaginary-package", installer.await_args.args[0])
        self.assertIn("DeclaredReqMod", compat.list_modules())
        self.assertIn("declaredreq", compat.modules.commands)

    async def test_management_command_via_dispatcher(self):
        compat = await self.start()
        source = textwrap.dedent(
            '''
            from heroku import loader, utils

            class DispatchedMod(loader.Module):
                strings = {"name": "Dispatched"}

                @loader.command()
                async def dispatchedcmd(self, message):
                    await utils.answer(message, "ok")
            '''
        )
        message = FakeEvent(".dlmod", client=compat.client)
        message.message._reply = FakeReply(text=source)
        await compat.dispatcher.handle_command(message)
        await asyncio.sleep(0.05)

        self.assertIn("DispatchedMod", compat.list_modules())
        self.assertIn("dispatched", compat.modules.commands)
        self.assertTrue(any("🪐" in edit and "Dispatched" in edit for edit in message.message.edits))

    async def test_dlmod_uses_heroku_loaded_message(self):
        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )
        source = textwrap.dedent(
            '''
            # meta developer: @TeleSender_Community
            from heroku import loader, utils

            class HerokuStyleMod(loader.Module):
                """Module description for the load card."""
                strings = {"name": "HerokuStyle"}
                __version__ = (1, 2, 3)

                @loader.command()
                async def herokustylecmd(self, message):
                    """Command documentation."""
                    await utils.answer(message, "ok")
            '''
        )
        message = FakeMessage(".dlmod", client=compat.client)
        message._reply = FakeReply(text=source)
        await loader_mod.dlmodcmd(message)

        final = message.edits[-1]
        self.assertIn("🪐", final)
        self.assertIn("HerokuStyle", final)
        self.assertIn("(v1.2.3)", final)
        self.assertIn("Module description for the load card.", final)
        self.assertIn(".herokustyle", final)
        self.assertIn("Command documentation.", final)
        self.assertIn("@TeleSender_Community", final)
        self.assertIn("Installing module", message.edits[0])

        instance = next(
            m
            for m in compat.modules.modules
            if m.__class__.__name__ == "HerokuStyleMod"
        )
        rich = loader_mod._loaded_message(instance, source, "<string>", rich=True)
        self.assertIn("<details><summary>Commands</summary>", rich)
        self.assertIn(".herokustyle", rich)
        self.assertIn("<code>(1.2.3)</code>", rich)

    async def test_repo_management(self):
        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )
        add = FakeMessage(".addrepo", client=compat.client)
        add._reply = None
        add.raw_text = ".addrepo https://example.com/repo"
        from heroku import utils

        with mock.patch.object(utils, "get_args_raw", return_value="https://example.com/repo"):
            await loader_mod.addrepocmd(add)
        self.assertIn("https://example.com/repo", compat.db.get("heroku.main", "repos", []))
        remove = FakeMessage(".delrepo", client=compat.client)
        with mock.patch.object(utils, "get_args_raw", return_value="https://example.com/repo"):
            await loader_mod.delrepocmd(remove)
        self.assertNotIn("https://example.com/repo", compat.db.get("heroku.main", "repos", []))

    async def test_loadmod_from_reply_persists_module_file(self):
        compat = await self.start()
        loader_mod = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "LoaderMod"
        )
        message = FakeMessage(
            ".lm",
            client=compat.client,
            reply=FakeReply(
                document=object(),
                data=REPLY_MODULE_SOURCE.encode(),
            ),
        )
        from heroku import utils

        with mock.patch.object(utils, "get_args_raw", return_value=""):
            await loader_mod._loadmod(message)

        saved = self.modules_dir / f"ReplySavedMod_{compat.client.tg_id}.py"
        self.assertTrue(saved.exists(), message.edits)

    async def test_telegram_adapter_rich_messages(self):
        compat = await self.start()
        adapter = compat.client

        self.assertEqual(await adapter.force_get_entity("thing"), ("entity", "thing"))
        self.assertEqual(await adapter.force_get_entity("missing"), ("entity", ("input", "missing")))

        perms = await adapter.get_perms_cached("chat", 1)
        self.assertTrue(perms.is_admin)
        perms2 = await adapter.get_perms_cached("chat", 1)
        self.assertIs(perms, perms2)

        result = await adapter.send_rich_message("chat", "<b>hello</b>")
        self.assertIn("request", result)
        request = result["request"]
        self.assertIsNotNone(getattr(request, "rich_message", None))

        result = await adapter.edit_rich_message("chat", 10, html="<b>bye</b>")
        self.assertIn("request", result)

    async def test_inline_api_adoption(self):
        compat = await self.start()
        from heroku.inline.core import InlineManager
        from heroku.types import InlineDownError

        self.assertIsInstance(compat.modules.inline, InlineManager)
        with self.assertRaises(InlineDownError):
            _ = compat.modules.inline.bot

        bot_client = FakeBotClient()
        self.assertTrue(await compat.modules.inline.adopt_existing_bot(bot_client))
        self.assertTrue(compat.modules.inline.init_complete)
        self.assertEqual(compat.modules.inline.bot_username, "inline_bot")
        self.assertTrue(bot_client.handlers)  # handlers registered on the shared bot
        self.assertIsNotNone(compat.modules.inline.bot)

        demo = next(
            m for m in compat.modules.modules if m.__class__.__name__ == "DemoMod"
        )
        await asyncio.sleep(0.05)
        self.assertTrue(demo.inline_ready_called)

        markup = compat.modules.inline._normalize_markup(
            [[{"text": "Click", "data": "x"}]]
        )
        self.assertTrue(markup)

        await compat.stop()
        self.assertEqual(bot_client.handlers, [])
        self.assertFalse(compat.modules.inline.init_complete)

    async def test_inline_ready_on_startup_with_existing_bot(self):
        bot_client = FakeBotClient()
        compat = self.HerokuCompatibility(
            FakeClient(),
            base_path=self.base_path,
            modules_dir=self.modules_dir,
            allowed_users=[123],
            owner_id=123,
            inline_manager=types.SimpleNamespace(bot_client=bot_client),
        )
        await compat.start()
        try:
            demo = next(
                m for m in compat.modules.modules if m.__class__.__name__ == "DemoMod"
            )
            self.assertTrue(compat.modules.inline.init_complete)
            self.assertTrue(demo.inline_ready_called)
            self.assertTrue(bot_client.handlers)
        finally:
            await compat.stop()
        self.assertEqual(bot_client.handlers, [])

    async def test_default_heroku_translations_are_loaded(self):
        compat = await self.start()
        # The inline help/form code builds Telegram articles directly from
        # ``translator.getkey`` values; missing keys resolve to ``False`` and
        # make ``InlineBuilder.article`` raise "Must set exactly one of text".
        self.assertTrue(compat.translator.getkey("inline.no_inline_cmds_msg"))
        self.assertTrue(compat.translator.getkey("inline.show_inline_cmds"))
        self.assertTrue(compat.translator.getkey("inline.opening_form"))

    async def test_inline_query_arbitration_for_heroku_units(self):
        bot_client = FakeBotClient()
        host_inline = FakeHostInline(bot_client)
        compat = self.HerokuCompatibility(
            FakeClient(),
            base_path=self.base_path,
            modules_dir=self.modules_dir,
            allowed_users=[123],
            owner_id=123,
            inline_manager=host_inline,
        )
        await compat.start()
        try:
            self.assertEqual(len(host_inline.matchers), 1)
            matcher = host_inline.matchers[0]

            unit_id = "heroku-unit-1"
            compat.modules.inline._units[unit_id] = {"type": "form"}
            self.assertTrue(matcher(unit_id))
            self.assertFalse(matcher("not-a-heroku-unit"))
            # Built-in modules register inline handlers (e.g. terminal), so
            # the empty query belongs to Heroku when any handler exists.
            self.assertEqual(matcher(""), bool(compat.modules.inline_handlers))

            compat.modules.inline_handlers["ping"] = object()
            self.assertTrue(matcher("ping"))
            self.assertTrue(matcher("PING query text"))
            self.assertTrue(matcher(""))
        finally:
            await compat.stop()
        self.assertEqual(host_inline.matchers, [])

    async def test_inline_query_arbitration_for_input_buttons(self):
        bot_client = FakeBotClient()
        client = FakeClient()
        host_inline = FakeHostInline(bot_client)
        compat = self.HerokuCompatibility(
            client,
            base_path=self.base_path,
            modules_dir=self.modules_dir,
            allowed_users=[123],
            owner_id=123,
            inline_manager=host_inline,
        )
        await compat.start()
        try:
            matcher = host_inline.matchers[0]
            # Emulate a form with an input button whose switch_query token is not
            # a registered inline handler and not a unit id.
            token = "AbC123token"
            compat.modules.inline._units["some-form"] = {
                "type": "form",
                "chat": 123,
                "message_id": 42,
                "buttons": [
                    [
                        {
                            "text": "Enter",
                            "input": "Phone",
                            "_switch_query": token,
                            "handler": lambda *a, **k: None,
                        }
                    ]
                ],
            }
            self.assertTrue(matcher(token))
            self.assertFalse(matcher("unknown-token"))

            # Simulate Telegram chosen-inline result with a string msg_id.
            from herokutl.tl.types import UpdateBotInlineSend

            real = UpdateBotInlineSend(
                id=10,
                user_id=123,
                query=f"{token} 12345",
                msg_id="INLINE_MSG_ID_STRING",
                geo=None,
            )
            captured = {}

            async def handler(call, value, *a, **k):
                captured["value"] = value
                captured["msg_id"] = call.inline_message_id
                captured["unit_id"] = call.unit_id

            compat.modules.inline._units["some-form"]["buttons"][0][0][
                "handler"
            ] = handler
            await compat.modules.inline._chosen_inline_handler(real)
            self.assertEqual(captured.get("value"), "12345")
            self.assertEqual(captured.get("msg_id"), "INLINE_MSG_ID_STRING")
            self.assertEqual(captured.get("unit_id"), "some-form")
            # The old form message is replaced by the edited inline message, so
            # the stale copy in chat must be deleted.
            self.assertEqual(client.deleted[-1][0], (123, [42]))

            # Telegram sends msg_id=None for results chosen via
            # switch_inline_query_current_chat. Then the placeholder remains as
            # a regular chat message and must be deleted explicitly.
            client.deleted.clear()
            client.messages = [
                types.SimpleNamespace(
                    id=99,
                    raw_text=(
                        "🔄 Transferring value to userbot...\n"
                        "This message will be deleted automatically"
                    ),
                ),
                types.SimpleNamespace(id=100, raw_text="Код надіслано"),
            ]
            real_no_msg_id = UpdateBotInlineSend(
                id=11,
                user_id=123,
                query=f"{token} 67890",
                msg_id=None,
                geo=None,
            )
            await compat.modules.inline._chosen_inline_handler(real_no_msg_id)
            self.assertEqual(captured.get("value"), "67890")
            self.assertEqual(client.deleted[-1][0], (123, 99))
        finally:
            await compat.stop()

    async def test_callback_query_arbitration_for_heroku_units(self):
        bot_client = FakeBotClient()
        host_inline = FakeHostInline(bot_client)
        compat = self.HerokuCompatibility(
            FakeClient(),
            base_path=self.base_path,
            modules_dir=self.modules_dir,
            allowed_users=[123],
            owner_id=123,
            inline_manager=host_inline,
        )
        await compat.start()
        try:
            self.assertEqual(len(host_inline.callback_matchers), 1)
            matcher = host_inline.callback_matchers[0]

            unit_id = "heroku-unit-2"
            compat.modules.inline._units[unit_id] = {
                "type": "form",
                "buttons": [[{"text": "Move", "_callback_data": "cb-heroku-1"}]],
            }
            compat.modules.inline._custom_map["cb-custom-1"] = {"handler": object()}

            self.assertTrue(matcher("cb-heroku-1"))
            self.assertTrue(matcher("cb-custom-1"))
            self.assertFalse(matcher("123:456"))
            self.assertFalse(matcher(""))
        finally:
            await compat.stop()
        self.assertEqual(host_inline.callback_matchers, [])

    async def test_host_inline_router_skips_callbacks_claimed_by_heroku(self):
        from src.inline.events import EventRouter

        answered = []

        async def answer(*args, **kwargs):
            answered.append((args, kwargs))

        def make_event(data):
            return types.SimpleNamespace(
                data=data,
                sender_id=123,
                answer=answer,
            )

        manager = types.SimpleNamespace(
            is_external_callback=lambda data: data == "cb-heroku-1",
        )

        router = object.__new__(EventRouter)
        router._manager = manager

        await router._handle_callback(make_event(b"cb-heroku-1"))
        self.assertEqual(answered, [])

        await router._handle_callback(make_event(b"unknown"))
        self.assertEqual(len(answered), 1)
        self.assertTrue(answered[0][1].get("alert"))

    async def test_host_inline_router_skips_queries_claimed_by_heroku(self):
        from src.inline.events import EventRouter

        answered = []

        async def answer(*args, **kwargs):
            answered.append((args, kwargs))

        manager = types.SimpleNamespace(
            _owner_id=123,
            _allowed_users=[123],
            form_manager=types.SimpleNamespace(get_form=lambda query: None),
            plugin_registry=None,
            is_external_inline_query=lambda query: query == "heroku-unit-1",
        )

        router = object.__new__(EventRouter)
        router._manager = manager

        await router._handle_inline_query(
            types.SimpleNamespace(
                text="heroku-unit-1",
                sender_id=123,
                answer=answer,
            )
        )
        self.assertEqual(answered, [])

        await router._handle_inline_query(
            types.SimpleNamespace(
                text="ordinary-query",
                sender_id=123,
                answer=answer,
            )
        )
        self.assertEqual(len(answered), 1)
        self.assertEqual(answered[0][0], ([],))

    async def test_library_api(self):
        compat = await self.start()
        demo = next(m for m in compat.modules.modules if m.__class__.__name__ == "DemoMod")
        import heroku.types as heroku_types

        with mock.patch.object(heroku_types, "fetch_text", lambda url: LIBRARY_SOURCE):
            lib = await demo.import_lib("https://example.com/TestLib.py")
        self.assertEqual(lib.__class__.__name__, "TestLib")
        self.assertTrue(lib.initialized)
        self.assertIs(lib.db, compat.db)
        self.assertIs(lib.client, compat.client)
        self.assertIs(compat.modules.lookup("TestLib"), lib)
        # Same version is reused instead of loaded twice.
        with mock.patch.object(heroku_types, "fetch_text", lambda url: LIBRARY_SOURCE):
            again = await demo.import_lib("https://example.com/TestLib.py")
        self.assertIs(again, lib)

    async def test_shutdown_unregisters_handlers(self):
        compat = await self.start()
        self.assertTrue(self.client.event_handlers)
        await compat.stop()
        self.assertFalse(self.client.event_handlers)
        self.assertFalse(compat.started)


class TestOwnerModule(CompatTestCase):
    module_source = OWNER_ONLY_SOURCE

    async def test_owner_only_registration(self):
        compat = await self.start()
        handler = compat.get_command("secret")
        self.assertIsNotNone(handler)
        self.assertTrue(getattr(handler, "security", 0))
        await compat.stop()


if __name__ == "__main__":
    unittest.main()
