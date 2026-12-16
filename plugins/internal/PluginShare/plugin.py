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


def _safe_zip_members(archive: zipfile.ZipFile, max_bytes: int) -> List[zipfile.ZipInfo]:
    """Validates plugin ZIP members and rejects zip-slip / unsafe entries."""
    infos = archive.infolist()
    if not infos:
        raise ValueError("archive is empty")
    total = 0
    for info in infos:
        name = info.filename or ""
        if not name:
            raise ValueError("archive contains an empty entry name")
        if name.startswith("/") or name.startswith("\\"):
            raise ValueError("archive contains an absolute path")
        if "\\" in name:
            # Normalize is easy, but reject to avoid ambiguous paths.
            raise ValueError("archive contains unsafe path separators")
        parts = [part for part in name.split("/") if part not in ("", ".")]
        if any(part == ".." for part in parts):
            raise ValueError("archive contains path traversal")
        # Reject symlinks (Unix symlink mode in external attrs).
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise ValueError("archive contains a symlink")
        if info.file_size < 0 or info.file_size > max_bytes:
            raise ValueError("archive entry is too large")
        total += info.file_size
        if total > max_bytes:
            raise ValueError("archive is too large")
    return infos


def _detect_plugin_root(infos: List[zipfile.ZipInfo]) -> Tuple[str, str]:
    """Returns (root_prefix, plugin_name) from a plugin ZIP."""
    names = []
    for info in infos:
        name = (info.filename or "").rstrip("/")
        if not name:
            continue
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if not parts or any(p == ".." for p in parts):
            raise ValueError("archive contains unsafe paths")
        names.append("/".join(parts))

    if not names:
        raise ValueError("archive is empty")

    top = {name.split("/", 1)[0] for name in names}
    if len(top) != 1:
        raise ValueError("archive must contain a single plugin folder")

    root = next(iter(top))
    if not PLUGIN_NAME_RE.fullmatch(root):
        raise ValueError("plugin folder name is invalid")

    has_plugin = f"{root}/plugin.py" in set(names)
    has_manifest = f"{root}/manifest.json" in set(names)
    # Also allow files at root (no wrapper dir) only when not ambiguous.
    if not (has_plugin and has_manifest):
        # Maybe archive is wrapped one level deeper? no - keep strict.
        raise ValueError("archive must contain plugin.py and manifest.json")
    return root + "/", root


class PluginSharePlugin(Plugin):
    """Pack and install sanitized plugin archives."""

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
        ) + "\n" + self.t("install_hint_caption")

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

    @command(
        "plugimport",
        aliases=["pimport", "installzip", "plugininstall"],
        description="Install a plugin from a replied .zip archive",
        usage=".plugimport (reply to a plugin .zip)",
    )
    async def plugimport_command(self, event):
        replied = await event.get_reply_message()
        document = getattr(replied, "document", None) if replied else None
        if replied is None or document is None:
            await self._reply(event, self.t("import_hint"))
            return

        max_bytes = self._max_bytes()
        size = int(getattr(document, "size", 0) or 0)
        if size > max_bytes:
            await self._reply(event, self.t("too_large", mb=self._max_mb()))
            return

        await self._reply(event, self.t("installing"))

        try:
            payload = await replied.download_media(file=bytes)
            if not payload:
                raise ValueError("empty file")
            name, version = await self._install_from_zip(payload)
        except Exception as exc:
            self.logger.exception("Failed to install plugin from zip")
            await self._reply(event, self.t("install_failed", error=escape(str(exc))))
            return

        await self._reply(
            event,
            self.t("install_done", name=escape(name), version=escape(version)),
        )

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

    async def _install_from_zip(self, payload: bytes) -> Tuple[str, str]:
        """Installs a plugin ZIP into the external plugins directory."""
        max_bytes = self._max_bytes()
        if len(payload) > max_bytes:
            raise ValueError("plugin archive is too large")

        try:
            archive = zipfile.ZipFile(io.BytesIO(payload))
        except zipfile.BadZipFile as exc:
            raise ValueError("not a zip archive") from exc

        with archive:
            infos = _safe_zip_members(archive, max_bytes)
            root_prefix, folder_name = _detect_plugin_root(infos)
            manifest = self._read_manifest_from_zip(archive, infos, root_prefix)
            name = folder_name
            version = str(manifest.get("version") or "?")

            service = self._service()
            loader = getattr(service, "loader", None) if service is not None else None
            if loader is None:
                loader = getattr(self.bot, "plugin_loader", None)
            if loader is None:
                raise ValueError("plugin loader is unavailable")

            # Never touch built-in plugins.
            is_internal = getattr(loader, "is_internal", None)
            if callable(is_internal) and is_internal(name):
                raise ValueError("cannot overwrite a built-in plugin")

            writable_dir = getattr(loader, "writable_dir", None)
            if not writable_dir:
                raise ValueError("plugins directory is unavailable")

            os.makedirs(writable_dir, exist_ok=True)
            target = (Path(writable_dir) / name).resolve(strict=False)
            base = Path(writable_dir).resolve(strict=False)
            try:
                target.relative_to(base)
            except Exception as exc:
                raise ValueError("unsafe plugin name") from exc

            # Unload before replacing files.
            if service is not None:
                try:
                    loaded = service.get_loaded_plugins()
                except Exception:
                    loaded = []
                if name in set(loaded or []):
                    await service.unload_plugin(name)
            else:
                try:
                    loaded = loader.get_loaded_plugins()
                except Exception:
                    loaded = []
                if name in set(loaded or []):
                    await loader.unload_plugin(name)

            replaced_backup = None
            if target.exists():
                replaced_backup = target.with_name(
                    f".{name}.bak-{datetime.now().strftime('%Y%m%d%H%M%S')}"
                )
                os.replace(str(target), str(replaced_backup))

            try:
                self._extract_zip(archive, infos, root_prefix, target, max_bytes)
                if service is not None:
                    loaded_ok = await service.load_plugin(name)
                else:
                    loaded_ok = await loader.load_plugin(name)
                if not loaded_ok:
                    raise ValueError("plugin was extracted but failed to load")
            except Exception:
                # Best-effort rollback.
                try:
                    if target.exists():
                        import shutil
                        shutil.rmtree(target, ignore_errors=True)
                except Exception:
                    pass
                if replaced_backup and replaced_backup.exists():
                    try:
                        os.replace(str(replaced_backup), str(target))
                    except Exception:
                        pass
                # Try to load previous version back.
                try:
                    if target.exists():
                        if service is not None:
                            await service.load_plugin(name)
                        else:
                            await loader.load_plugin(name)
                except Exception:
                    pass
                raise
            else:
                if replaced_backup and replaced_backup.exists():
                    import shutil
                    shutil.rmtree(replaced_backup, ignore_errors=True)

        return name, version

    @staticmethod
    def _read_manifest_from_zip(
        archive: zipfile.ZipFile,
        infos: List[zipfile.ZipInfo],
        root_prefix: str,
    ) -> Dict[str, Any]:
        manifest_name = root_prefix + "manifest.json"
        info = None
        for item in infos:
            if (item.filename or "").rstrip("/") == manifest_name.rstrip("/"):
                info = item
                break
        if info is None:
            raise ValueError("manifest.json is missing")
        with archive.open(info) as handle:
            raw = handle.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("manifest.json is too large")
        try:
            manifest = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ValueError("manifest.json is invalid") from exc
        if not isinstance(manifest, dict):
            raise ValueError("manifest.json is invalid")
        return manifest

    @staticmethod
    def _extract_zip(
        archive: zipfile.ZipFile,
        infos: List[zipfile.ZipInfo],
        root_prefix: str,
        target: Path,
        max_bytes: int,
    ) -> None:
        target.mkdir(parents=True, exist_ok=False)
        base = target.resolve(strict=False)
        written = 0

        for info in infos:
            raw_name = (info.filename or "")
            if not raw_name.startswith(root_prefix):
                continue
            rel_name = raw_name[len(root_prefix):]
            if not rel_name or rel_name.endswith("/"):
                # directory entry
                rel_parts = [p for p in rel_name.split("/") if p not in ("", ".")]
                if not rel_parts:
                    continue
                dest_dir = (base / Path(*rel_parts)).resolve(strict=False)
                dest_dir.relative_to(base)
                dest_dir.mkdir(parents=True, exist_ok=True)
                continue

            rel_parts = [p for p in rel_name.split("/") if p not in ("", ".")]
            if not rel_parts or any(p == ".." for p in rel_parts):
                raise ValueError("archive contains unsafe paths")

            dest = (base / Path(*rel_parts)).resolve(strict=False)
            dest.relative_to(base)
            dest.parent.mkdir(parents=True, exist_ok=True)

            # Never write through symlinks.
            if dest.exists() or dest.is_symlink():
                raise ValueError("archive contains conflicting files")
            if any(parent.is_symlink() for parent in dest.parents):
                raise ValueError("archive contains unsafe symlink path")

            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise ValueError("archive contains a symlink")

            with archive.open(info) as src, open(dest, "wb") as out:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_bytes:
                        raise ValueError("plugin archive is too large")
                    out.write(chunk)

    def _max_mb(self) -> int:
        try:
            value = int(self.get_config("max_share_mb", DEFAULT_MAX_MB))
        except (TypeError, ValueError):
            value = DEFAULT_MAX_MB
        return max(1, min(value, MAX_MB_LIMIT))

    def _max_bytes(self) -> int:
        return self._max_mb() * 1024 * 1024
