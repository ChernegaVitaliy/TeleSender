#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backup plugin — portable TeleSender backups (tasks + plugin configs)."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

from core import Plugin, command
from src.services.export_import_service import ExportImportService


BACKUP_FORMAT = "telesender-backup"
BACKUP_FORMAT_VERSION = 1
BACKUP_MANIFEST = "backup.json"
BACKUP_TASKS = "tasks.json"
BACKUP_CONFIGS = "plugin_configs.json"
BACKUP_MEMBERS = frozenset({BACKUP_MANIFEST, BACKUP_TASKS, BACKUP_CONFIGS})


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def task_fingerprint(task: Any) -> Tuple[str, str, str, str, str, str, str, str, str]:
    """Stable identity of a task, used to skip duplicates on restore."""
    if not isinstance(task, dict):
        return ("", "", "", "", "", "0", "", "", "")

    interval = task.get("interval")
    if not isinstance(interval, dict):
        interval = {"type": "interval", "seconds": 60}

    messages = task.get("messages_list")
    chats = task.get("chats_list")
    is_once = 1 if task.get("is_once") in (1, True, "1", "true") else 0

    return (
        str(task.get("chat_id", "")),
        str(task.get("message", "")),
        str(task.get("media_path") or ""),
        str(task.get("media_type") or ""),
        _dumps(interval),
        str(is_once),
        str(task.get("once_time") or ""),
        _dumps(messages) if messages else "",
        _dumps(chats) if chats else "",
    )


class BackupPlugin(Plugin):
    """Create and restore backups over Telegram."""

    async def main(self) -> None:
        self.logger.info(self.t("loaded", version=self.version))

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------
    @command(
        "backup",
        aliases=["bak"],
        description="Create a TeleSender backup (tasks and plugin configs)",
        usage=".backup",
    )
    async def backup_command(self, event):
        await self._reply(event, self.t("creating"))

        try:
            payload, counts = self._build_backup()
        except Exception as exc:
            self.logger.exception("Failed to build backup")
            await self._reply(event, self.t("failed", error=exc))
            return

        if not counts["tasks"] and not counts["configs"]:
            await self._reply(event, self.t("empty"))
            return

        filename = "telesender-backup-{}.zip".format(
            datetime.now().strftime("%Y%m%d-%H%M%S")
        )
        stream = io.BytesIO(payload)
        stream.name = filename
        caption = self.t(
            "created",
            name=filename,
            tasks=counts["tasks"],
            configs=counts["configs"],
        )

        try:
            if self.get_config("send_to_saved", True):
                await event.client.send_file(
                    "me", stream, caption=caption, parse_mode="html"
                )
                await self._reply(event, self.t("sent_to_saved"))
            else:
                await event.reply(
                    file=stream, caption=caption, parse_mode="html"
                )
        except Exception as exc:
            self.logger.exception("Failed to send backup")
            await self._reply(event, self.t("send_failed", error=exc))

    @command(
        "restore",
        aliases=["backup_restore"],
        description="Restore a TeleSender backup from a replied .zip file",
        usage=".restore (reply to a backup .zip)",
    )
    async def restore_command(self, event):
        replied = await event.get_reply_message()
        document = getattr(replied, "document", None) if replied else None
        if replied is None or document is None:
            await self._reply(event, self.t("restore_hint"))
            return

        max_bytes = self._max_bytes()
        size = int(getattr(document, "size", 0) or 0)
        if size > max_bytes:
            await self._reply(event, self.t("too_large", mb=self._max_mb()))
            return

        await self._reply(event, self.t("restore_reading"))

        try:
            payload = await replied.download_media(file=bytes)
            if not payload:
                raise ValueError("empty file")
            tasks, configs = self._parse_backup(payload)
            added, skipped = self._restore_tasks(tasks)
            configs_count = self._restore_configs(configs)
        except Exception as exc:
            self.logger.exception("Failed to restore backup")
            await self._reply(event, self.t("restore_invalid", error=exc))
            return

        await self._reply(
            event,
            self.t(
                "restore_done",
                tasks=added,
                skipped=skipped,
                configs=configs_count,
            ),
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    @staticmethod
    async def _reply(event, text: str) -> None:
        try:
            await event.reply(text, parse_mode="html")
        except Exception:
            await event.reply(text)

    def _build_backup(self) -> Tuple[bytes, Dict[str, int]]:
        tasks = ExportImportService.export_tasks_data(self.db)
        configs = self._collect_configs()
        metadata = {
            "format": BACKUP_FORMAT,
            "format_version": BACKUP_FORMAT_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "tasks": len(tasks),
            "plugin_configs": len(configs),
            "plugin_version": self.version,
        }

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                BACKUP_MANIFEST,
                json.dumps(metadata, ensure_ascii=False, indent=2),
            )
            archive.writestr(
                BACKUP_TASKS,
                json.dumps(tasks, ensure_ascii=False, indent=2, default=str),
            )
            archive.writestr(
                BACKUP_CONFIGS,
                json.dumps(configs, ensure_ascii=False, indent=2, default=str),
            )

        return buffer.getvalue(), {"tasks": len(tasks), "configs": len(configs)}

    def _collect_configs(self) -> Dict[str, Any]:
        get_all = getattr(self.db, "get_all_plugin_configs", None)
        raw_configs: Dict[str, Any] = {}
        if callable(get_all):
            try:
                raw_configs = get_all() or {}
            except Exception:
                self.logger.warning("Could not read plugin configs", exc_info=True)

        configs: Dict[str, Any] = {}
        for plugin_id, raw in raw_configs.items():
            if not isinstance(plugin_id, str) or not isinstance(raw, str):
                continue
            try:
                parsed = json.loads(raw)
            except Exception:
                continue
            if isinstance(parsed, dict):
                configs[plugin_id] = parsed
        return configs

    def _parse_backup(self, payload: bytes) -> Tuple[List[dict], Dict[str, Any]]:
        max_bytes = self._max_bytes()
        if len(payload) > max_bytes:
            raise ValueError("backup is too large")

        try:
            archive = zipfile.ZipFile(io.BytesIO(payload))
        except zipfile.BadZipFile as exc:
            raise ValueError("not a zip archive") from exc

        with archive:
            infos = {info.filename: info for info in archive.infolist()}
            unknown = set(infos) - BACKUP_MEMBERS
            if unknown:
                raise ValueError(
                    "unexpected files: {}".format(", ".join(sorted(unknown))[:200])
                )
            if BACKUP_MANIFEST not in infos:
                raise ValueError("backup.json is missing")
            if sum(info.file_size for info in infos.values()) > max_bytes:
                raise ValueError("backup is too large")

            def read_json(name: str, default: Any):
                info = infos.get(name)
                if info is None:
                    return default
                if info.file_size > max_bytes:
                    raise ValueError("{} is too large".format(name))
                with archive.open(info) as handle:
                    raw = handle.read(max_bytes + 1)
                if len(raw) > max_bytes:
                    raise ValueError("{} is too large".format(name))
                return json.loads(raw.decode("utf-8"))

            manifest = read_json(BACKUP_MANIFEST, {})
            if not isinstance(manifest, dict) or manifest.get("format") != BACKUP_FORMAT:
                raise ValueError("not a TeleSender backup")
            try:
                version = int(manifest.get("format_version", 0))
            except (TypeError, ValueError):
                version = 0
            if version > BACKUP_FORMAT_VERSION:
                raise ValueError("unsupported backup format: {}".format(version))

            tasks = read_json(BACKUP_TASKS, [])
            configs = read_json(BACKUP_CONFIGS, {})
            if not isinstance(tasks, list):
                raise ValueError("tasks.json must contain a list")
            if not isinstance(configs, dict):
                raise ValueError("plugin_configs.json must contain an object")

        return tasks, configs

    def _restore_tasks(self, tasks: List[Any]) -> Tuple[int, int]:
        existing = {
            task_fingerprint(task)
            for task in ExportImportService.export_tasks_data(self.db)
        }
        added = 0
        skipped = 0
        for task in tasks:
            if not isinstance(task, dict):
                skipped += 1
                continue
            fingerprint = task_fingerprint(task)
            if fingerprint in existing:
                skipped += 1
                continue

            try:
                count = ExportImportService.import_tasks_data(self.db, [task])
            except Exception:
                self.logger.warning("Failed to import a task", exc_info=True)
                count = 0

            if count:
                added += count
                existing.add(fingerprint)
            else:
                skipped += 1

        return added, skipped

    def _restore_configs(self, configs: Dict[str, Any]) -> int:
        save = getattr(self.db, "save_plugin_config", None)
        if not callable(save):
            return 0

        loaded_instances: Dict[str, Any] = {}
        service = getattr(self.bot, "plugin_service", None)
        if service is not None:
            try:
                for name in service.get_loaded_plugins():
                    instance = service.get_plugin_instance(name)
                    plugin_id = getattr(instance, "plugin_id", None)
                    if plugin_id:
                        loaded_instances[plugin_id] = instance
            except Exception:
                self.logger.warning("Could not inspect loaded plugins", exc_info=True)

        restored = 0
        for plugin_id, config in configs.items():
            if not isinstance(plugin_id, str) or not isinstance(config, dict):
                continue
            clean = {
                key: value for key, value in config.items() if key != "_version"
            }
            try:
                save(plugin_id, json.dumps(clean, ensure_ascii=False, sort_keys=True))
            except Exception:
                self.logger.warning(
                    "Failed to restore config %s", plugin_id, exc_info=True
                )
                continue

            instance = loaded_instances.get(plugin_id)
            data = (
                getattr(instance, "_config_data", None)
                if instance is not None
                else None
            )
            if isinstance(data, dict):
                for key, value in clean.items():
                    if key in data:
                        data[key] = value
            restored += 1
        return restored

    def _max_mb(self) -> int:
        try:
            value = int(self.get_config("max_backup_mb", 50))
        except (TypeError, ValueError):
            value = 50
        return max(1, min(value, 200))

    def _max_bytes(self) -> int:
        return self._max_mb() * 1024 * 1024
