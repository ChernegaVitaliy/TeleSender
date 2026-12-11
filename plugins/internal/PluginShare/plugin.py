#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PluginShare — send installed plugins as sanitized ZIP archives."""

from __future__ import annotations

import fnmatch
import io
import json
import os
import re
import zipfile
from datetime import datetime
from html import escape, unescape
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core import Plugin, command

PLUGIN_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")

DEFAULT_MAX_MB = 20
MAX_MB_LIMIT = 100

EXCLUDED_DIRS = frozenset({
    ".git", ".hg", ".svn", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".cache", "node_modules", "venv", ".venv", "env",
    "data", "logs", "sessions", ".idea", ".vscode", ".tox", "dist", "build",
})

EXCLUDED_FILE_PATTERNS = (
    "*.pyc", "*.pyo", "*.pyd",
    "*.session", "*.session-journal", "*.session-shm", "*.session-wal",
    ".env", ".env.*", "*.env",
    "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    "*.db", "*.db-journal", "*.db-wal", "*.db-shm",
    "*.sqlite", "*.sqlite3", "*.sqlite-journal",
    "*.log",
    "credentials*", "secrets*", "*.secret", "*.token",
)

EXCLUDED_FILE_NAMES = frozenset({"thumbs.db", ".ds_store"})

SENSITIVE_KEY_TOKENS = (
    "token", "apikey", "secret", "password", "passwd", "passphrase",
    "credential", "authorization", "cookie", "session", "privatekey",
    "accesskey", "webhook", "bearer", "dsn", "connectionstring",
)

SENSITIVE_KEY_EXACT = frozenset({"auth", "pwd", "pass"})

TEXT_CONFIG_EXTENSIONS = (
    ".ini", ".cfg", ".conf", ".toml", ".yaml", ".yml", ".properties", ".txt",
)

SECRET_VALUE_RE = re.compile(
    r"(?:"
    r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"                                    # Telegram bot token
    r"|sk-[A-Za-z0-9_-]{20,}"                                              # OpenAI-style key
    r"|gh[pousr]_[A-Za-z0-9]{20,}"                                         # GitHub token
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"                                       # Slack token
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"        # JWT
    r"|(?:https?|ftp)://[^/\s:@]+:[^/\s@]+@"                               # credentials in URL
    r")"
)

TEXT_CONFIG_LINE_RE = re.compile(
    r'^(\s*(?:-\s*)?["\']?)([A-Za-z0-9_.-]+)(["\']?\s*[:=]\s*)(.*)$'
)


def normalize_key(key: str) -> str:
    """Lowercases a config key and drops separators for tolerant matching."""
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def is_sensitive_key(key: Any) -> bool:
    """Whether a config key name looks like it stores a secret."""
    if not isinstance(key, str) or not key.strip():
        return False
    normalized = normalize_key(key)
    if not normalized:
        return False
    if normalized in SENSITIVE_KEY_EXACT:
        return True
    return any(token in normalized for token in SENSITIVE_KEY_TOKENS)


def empty_like(value: Any) -> Any:
    """Returns an empty value that keeps the original type where possible."""
    if isinstance(value, bool):
        return False
    if isinstance(value, str):
        return ""
    if isinstance(value, (int, float)):
        return 0
    if isinstance(value, list):
        return []
    if isinstance(value, dict):
        return {}
    return None


def sanitize_json(value: Any) -> Tuple[Any, int]:
    """Recursively removes sensitive keys and secret-looking strings."""
    if isinstance(value, dict):
        clean: Dict[Any, Any] = {}
        redacted = 0
        for key, item in value.items():
            if is_sensitive_key(key):
                clean[key] = empty_like(item)
                redacted += 1
                continue
            cleaned, count = sanitize_json(item)
            clean[key] = cleaned
            redacted += count
        return clean, redacted

    if isinstance(value, list):
        clean_list: List[Any] = []
        redacted = 0
        for item in value:
            cleaned, count = sanitize_json(item)
            clean_list.append(cleaned)
            redacted += count
        return clean_list, redacted

    if isinstance(value, str) and SECRET_VALUE_RE.search(value):
        return "", 1

    return value, 0


def sanitize_text_config(text: str) -> Tuple[str, int]:
    """Redacts sensitive keys and secret-looking values in text configs."""
    lines: List[str] = []
    redacted = 0
    skip_indent: Optional[int] = None

    for line in text.splitlines(keepends=True):
        newline = "\n" if line.endswith("\n") else ""
        body = line[:-1] if newline else line
        stripped = body.strip()
        indent = len(body) - len(body.lstrip())

        # Drop nested mapping/block-scalar content of a sensitive key.
        if skip_indent is not None:
            if not stripped or indent > skip_indent:
                redacted += 1
                lines.append(newline)
                continue
            skip_indent = None

        body, count = SECRET_VALUE_RE.subn('""', body)
        redacted += count

        match = TEXT_CONFIG_LINE_RE.match(body)
        if match and is_sensitive_key(match.group(2)):
            separator = match.group(3)
            if separator and not separator[-1].isspace():
                separator += " "
            body = match.group(1) + match.group(2) + separator + '""'
            redacted += 1
            skip_indent = indent

        lines.append(body + newline)
    return "".join(lines), redacted


def _is_excluded(rel: Path) -> bool:
    """Whether a plugin-relative path must never be shared."""
    if any(part.lower() in EXCLUDED_DIRS for part in rel.parts[:-1]):
        return True
    name = rel.name.lower()
    if name in EXCLUDED_FILE_NAMES:
        return True
    return any(fnmatch.fnmatch(name, pattern) for pattern in EXCLUDED_FILE_PATTERNS)


def _is_lang_json(rel: Path) -> bool:
    return any(part.lower() == "lang" for part in rel.parts[:-1])


def _is_json(rel: Path) -> bool:
    return rel.suffix.lower() == ".json"


def _is_text_config(rel: Path) -> bool:
    name = rel.name.lower()
    if name.endswith(".json"):
        return False
    stem, ext = os.path.splitext(name)
    if stem in {"config", "settings"} and ext in TEXT_CONFIG_EXTENSIONS:
        return True
    return False


def _iter_files(root: Path) -> Iterable[Path]:
    """Yields files below root without following symlinked directories."""
    for current, dirs, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        dirs[:] = sorted(
            name
            for name in dirs
            if name.lower() not in EXCLUDED_DIRS
            and not (current_path / name).is_symlink()
        )
        for name in sorted(files):
            yield current_path / name


class PluginSharePlugin(Plugin):
    """Pack installed plugins into sanitized archives."""

    async def main(self) -> None:
        self.logger.info(self.t("loaded", version=self.version))

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------
    @command(
        "share",
        aliases=["shareplugin", "plugin_share", "sendplugin"],
        description="Send an installed plugin as a sanitized .zip archive",
        usage=".share <plugin_name>",
    )
    async def share_command(self, event):
        parts = (event.raw_text or "").split()
        if len(parts) < 2:
            names = ", ".join(self._available_plugins()) or "—"
            await self._reply(event, self.t("usage", names=escape(names)))
            return

        name = parts[1].strip()
        if not PLUGIN_NAME_RE.fullmatch(name):
            await self._reply(event, self.t("not_found", name=escape(name)))
            return

        plugin_dir = self._resolve_plugin_dir(name)
        if plugin_dir is None:
            await self._reply(event, self.t("not_found", name=escape(name)))
            return

        plugin_dir = Path(plugin_dir)
        version = self._manifest_version(plugin_dir)
        if version is None or not (plugin_dir / "plugin.py").is_file():
            await self._reply(event, self.t("invalid", name=escape(name)))
            return

        await self._reply(event, self.t("building", name=escape(name)))

        try:
            payload, info = self._build_share(name, plugin_dir)
        except ValueError as exc:
            if "too large" in str(exc).lower():
                await self._reply(event, self.t("too_large", mb=self._max_mb()))
            else:
                self.logger.exception("Failed to pack plugin %s", name)
                await self._reply(event, self.t("failed", error=escape(str(exc))))
            return
        except Exception as exc:
            self.logger.exception("Failed to pack plugin %s", name)
            await self._reply(event, self.t("failed", error=escape(str(exc))))
            return

        if not payload:
            await self._reply(event, self.t("empty"))
            return

        filename = "{}-plugin-{}.zip".format(
            name, datetime.now().strftime("%Y%m%d-%H%M%S")
        )
        stream = io.BytesIO(payload)
        stream.name = filename
        caption = self.t(
            "created",
            name=escape(name),
            version=escape(version),
            files=info["files"],
            redacted=info["redacted"],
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
            self.logger.exception("Failed to send plugin archive %s", name)
            await self._reply(event, self.t("send_failed", error=escape(str(exc))))

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    @staticmethod
    async def _reply(event, text: str) -> None:
        try:
            await event.reply(text, parse_mode="html")
        except Exception:
            await event.reply(unescape(text))

    def _service(self):
        return getattr(self.bot, "plugin_service", None)

    def _available_plugins(self) -> List[str]:
        service = self._service()
        if service is None:
            return []
        try:
            return sorted(service.find_plugins())
        except Exception:
            self.logger.warning("Could not list plugins", exc_info=True)
            return []

    def _resolve_plugin_dir(self, name: str) -> Optional[Path]:
        service = self._service()
        loader = getattr(service, "loader", None) if service is not None else None
        if loader is None:
            loader = getattr(self.bot, "plugin_loader", None)

        get_path = getattr(loader, "get_plugin_path", None)
        if callable(get_path):
            try:
                path = get_path(name)
            except Exception:
                self.logger.warning("Could not resolve plugin %s", name, exc_info=True)
                return None
            return Path(path) if path else None
        return None

    @staticmethod
    def _manifest_version(plugin_dir: Path) -> Optional[str]:
        try:
            manifest = json.loads(
                (plugin_dir / "manifest.json").read_text(encoding="utf-8")
            )
        except Exception:
            return None
        if not isinstance(manifest, dict):
            return None
        version = manifest.get("version")
        return str(version) if version not in (None, "") else "?"

    def _build_share(
        self, plugin_name: str, plugin_dir: Path
    ) -> Tuple[bytes, Dict[str, int]]:
        root = Path(plugin_dir).resolve(strict=True)
        max_bytes = self._max_bytes()
        entries: List[Tuple[str, bytes]] = []
        total = 0
        redacted = 0
        skipped = 0

        for path in _iter_files(root):
            if path.is_symlink():
                skipped += 1
                continue
            try:
                rel = path.relative_to(root)
            except ValueError:
                skipped += 1
                continue
            if _is_excluded(rel):
                continue

            try:
                file_size = path.stat().st_size
            except OSError:
                skipped += 1
                continue
            if file_size > max_bytes:
                raise ValueError("plugin archive is too large")

            try:
                data = path.read_bytes()
            except OSError:
                skipped += 1
                continue

            if _is_json(rel) and not _is_lang_json(rel):
                try:
                    parsed = json.loads(data.decode("utf-8"))
                except Exception:
                    # Do not risk shipping a malformed config that may hold secrets.
                    self.logger.warning("Skipping unreadable JSON file %s", rel)
                    skipped += 1
                    continue
                cleaned, count = sanitize_json(parsed)
                redacted += count
                data = json.dumps(cleaned, ensure_ascii=False, indent=2).encode("utf-8")
                if not data.endswith(b"\n"):
                    data += b"\n"
            elif _is_text_config(rel):
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    skipped += 1
                    continue
                text, count = sanitize_text_config(text)
                redacted += count
                data = text.encode("utf-8")

            total += len(data)
            if total > max_bytes:
                raise ValueError("plugin archive is too large")

            entries.append(("{}/{}".format(plugin_name, rel.as_posix()), data))

        if not entries:
            return b"", {"files": 0, "redacted": redacted, "skipped": skipped}

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for arcname, data in entries:
                archive.writestr(arcname, data)

        return buffer.getvalue(), {
            "files": len(entries),
            "redacted": redacted,
            "skipped": skipped,
        }

    def _max_mb(self) -> int:
        try:
            value = int(self.get_config("max_share_mb", DEFAULT_MAX_MB))
        except (TypeError, ValueError):
            value = DEFAULT_MAX_MB
        return max(1, min(value, MAX_MB_LIMIT))

    def _max_bytes(self) -> int:
        return self._max_mb() * 1024 * 1024
