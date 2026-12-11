#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the built-in Backup plugin (backup build/parse/restore)."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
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

PLUGIN_DIR = ROOT / "plugins" / "internal" / "Backup"


def _load_plugin_module():
    """Imports the Backup plugin without leaving handlers in the decorator queues."""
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
            "telesender_backup_plugin_test", PLUGIN_DIR / "plugin.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        clear_pending_handlers()
        for cls, items in saved.items():
            cls._pending_handlers.extend(items)
    return module


BACKUP = _load_plugin_module()


class FakeDB:
    """Minimal in-memory stand-in for DatabaseService used by the plugin."""

    def __init__(self, tasks=None, configs=None):
        self.tasks = list(tasks or [])
        self.configs = dict(configs or {})
        self._next_id = max((t[0] for t in self.tasks), default=0) + 1

    def get_all(self):
        return list(self.tasks)

    def add(
        self,
        chat_id,
        message,
        media_path,
        media_type,
        interval_config,
        is_once=0,
        once_time=None,
        messages_list=None,
        chats_list=None,
    ):
        task_id = self._next_id
        self._next_id += 1
        self.tasks.append(
            (
                task_id,
                chat_id,
                message,
                media_path,
                media_type,
                interval_config,
                1,
                0,
                None,
                is_once,
                once_time,
                None,
                messages_list,
                chats_list,
            )
        )
        return task_id

    def get_plugin_config(self, plugin_id):
        return self.configs.get(plugin_id)

    def save_plugin_config(self, plugin_id, config_json):
        self.configs[plugin_id] = config_json

    def get_all_plugin_configs(self):
        return dict(self.configs)


def _make_task(**overrides):
    task = {
        "id": 1,
        "chat_id": "-100123",
        "message": "hello",
        "media_path": None,
        "media_type": None,
        "interval": {"type": "interval", "seconds": 60},
        "is_active": 1,
        "total_sent": 0,
        "last_sent": None,
        "is_once": 0,
        "once_time": None,
        "messages_list": None,
        "chats_list": None,
    }
    task.update(overrides)
    return task


def _row(task_id, task):
    return (
        task_id,
        task.get("chat_id", ""),
        task.get("message", ""),
        task.get("media_path"),
        task.get("media_type"),
        task.get("interval"),
        1,
        0,
        None,
        task.get("is_once", 0),
        task.get("once_time"),
        None,
        task.get("messages_list"),
        task.get("chats_list"),
    )


def _plugin(db, config=None):
    manifest = json.loads((PLUGIN_DIR / "manifest.json").read_text(encoding="utf-8"))
    config = (
        config
        if config is not None
        else json.loads((PLUGIN_DIR / "config.json").read_text(encoding="utf-8"))
    )
    return BACKUP.BackupPlugin(db=db, bot=None, manifest=manifest, config=config)


def _zip_bytes(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, value in members.items():
            archive.writestr(name, value)
    return buffer.getvalue()


class TestBackupFingerprint(unittest.TestCase):
    def test_stable_and_order_independent_for_lists(self):
        first = BACKUP.task_fingerprint(
            _make_task(messages_list=["a", "b"], chats_list=["x"])
        )
        second = BACKUP.task_fingerprint(
            _make_task(messages_list=["a", "b"], chats_list=["x"])
        )
        self.assertEqual(first, second)

    def test_changed_message_changes_fingerprint(self):
        first = BACKUP.task_fingerprint(_make_task(message="one"))
        second = BACKUP.task_fingerprint(_make_task(message="two"))
        self.assertNotEqual(first, second)

    def test_non_dict_is_safe(self):
        self.assertEqual(BACKUP.task_fingerprint(None)[0], "")


class TestBackupBuildParse(unittest.TestCase):
    def test_build_and_parse_roundtrip(self):
        db = FakeDB(
            tasks=[_row(1, _make_task())],
            configs={"demo.plugin": json.dumps({"enabled": True})},
        )
        plugin = _plugin(db)

        payload, counts = plugin._build_backup()
        self.assertEqual(counts, {"tasks": 1, "configs": 1})

        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual(
                set(archive.namelist()),
                {BACKUP.BACKUP_MANIFEST, BACKUP.BACKUP_TASKS, BACKUP.BACKUP_CONFIGS},
            )
            manifest = json.loads(archive.read(BACKUP.BACKUP_MANIFEST))
            self.assertEqual(manifest["format"], BACKUP.BACKUP_FORMAT)
            self.assertEqual(manifest["format_version"], BACKUP.BACKUP_FORMAT_VERSION)

        tasks, configs = plugin._parse_backup(payload)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["chat_id"], "-100123")
        self.assertEqual(configs, {"demo.plugin": {"enabled": True}})

    def test_parse_rejects_unknown_member(self):
        payload = _zip_bytes(
            {
                BACKUP.BACKUP_MANIFEST: json.dumps(
                    {"format": BACKUP.BACKUP_FORMAT, "format_version": 1}
                ),
                "evil.sh": "rm -rf /",
            }
        )
        plugin = _plugin(FakeDB())
        with self.assertRaises(ValueError):
            plugin._parse_backup(payload)

    def test_parse_rejects_non_backup_manifest(self):
        payload = _zip_bytes(
            {BACKUP.BACKUP_MANIFEST: json.dumps({"format": "something-else"})}
        )
        plugin = _plugin(FakeDB())
        with self.assertRaises(ValueError):
            plugin._parse_backup(payload)

    def test_parse_rejects_too_new_format(self):
        payload = _zip_bytes(
            {
                BACKUP.BACKUP_MANIFEST: json.dumps(
                    {
                        "format": BACKUP.BACKUP_FORMAT,
                        "format_version": BACKUP.BACKUP_FORMAT_VERSION + 1,
                    }
                )
            }
        )
        plugin = _plugin(FakeDB())
        with self.assertRaises(ValueError):
            plugin._parse_backup(payload)

    def test_max_size_setting_is_clamped(self):
        self.assertEqual(_plugin(FakeDB(), config={"max_backup_mb": 0})._max_mb(), 1)
        self.assertEqual(
            _plugin(FakeDB(), config={"max_backup_mb": 9999})._max_mb(), 200
        )


class TestBackupRestore(unittest.TestCase):
    def test_restore_tasks_dedupes_existing(self):
        existing = _make_task(message="existing")
        db = FakeDB(tasks=[_row(1, existing)])
        plugin = _plugin(db)

        added, skipped = plugin._restore_tasks(
            [
                _make_task(message="existing"),
                _make_task(message="brand new", chat_id="-100999"),
            ]
        )

        self.assertEqual((added, skipped), (1, 1))
        self.assertEqual(len(db.get_all()), 2)
        self.assertEqual(db.get_all()[1][2], "brand new")

    def test_restore_tasks_skips_invalid_entries(self):
        db = FakeDB()
        plugin = _plugin(db)

        added, skipped = plugin._restore_tasks([None, "nope", _make_task()])

        self.assertEqual((added, skipped), (1, 2))
        self.assertEqual(len(db.get_all()), 1)

    def test_restore_configs_saves_clean_json(self):
        db = FakeDB()
        plugin = _plugin(db)

        restored = plugin._restore_configs(
            {
                "demo.plugin": {"enabled": True, "_version": "9.9.9"},
                "ignored": "not a dict",
            }
        )

        self.assertEqual(restored, 1)
        self.assertEqual(
            json.loads(db.configs["demo.plugin"]), {"enabled": True}
        )
        self.assertNotIn("_version", json.loads(db.configs["demo.plugin"]))


if __name__ == "__main__":
    unittest.main()
