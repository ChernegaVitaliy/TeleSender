"""``.dlmod`` / ``.loadmod`` / ``.ml`` / ``.unloadmod`` / repo management commands.

These commands operate on the *Heroku* module registry only.  TeleSender's own
plugin loader is never touched.
"""

from __future__ import annotations

import asyncio
import difflib
import inspect
import io
import logging
import os
import re
import shutil
import sys
import time
import typing
from pathlib import Path

from .. import loader, utils
from .._internal import fetch_text, validate_url
from ..types import StringLoader

logger = logging.getLogger(__name__)

OWNER_NS = "heroku.main"

MODULE_LOADING_FAILED = 0
MODULE_LOADING_SUCCESS = 1

_NAME_RE = re.compile(r"[^a-zA-Z0-9_]+")

DEFAULT_MODULES_REPO = "https://raw.githubusercontent.com/coddrago/modules/main"


class LoaderMod(loader.Module):
    """Loads and unloads Heroku modules."""

    strings = {"name": "Loader"}

    def __init__(self):
        self.fully_loaded = False
        self._links_cache: dict[str, dict] = {}
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "MODULES_REPO",
                DEFAULT_MODULES_REPO,
                "Primary module repository",
                validator=loader.validators.Link(),
            ),
            loader.ConfigValue(
                "ADDITIONAL_REPOS",
                [],
                "Additional module repositories",
                validator=loader.validators.Series(validator=loader.validators.Link()),
            ),
            loader.ConfigValue(
                "share_link",
                False,
                "Allow sharing modules via links",
                validator=loader.validators.Boolean(),
            ),
            loader.ConfigValue(
                "basic_auth",
                None,
                "Basic auth for the primary repository (user:password)",
                validator=loader.validators.Hidden(
                    loader.validators.RegExp(r"^.*:.*$")
                ),
            ),
            loader.ConfigValue(
                "command_emoji",
                "▫️",
                "Emoji used in command listings",
            ),
            loader.ConfigValue(
                "rich_mode",
                False,
                "Use rich messages for loader responses",
                validator=loader.validators.Boolean(),
            ),
            loader.ConfigValue(
                "show_banner",
                True,
                "Show module banners",
                validator=loader.validators.Boolean(),
            ),
        )

    async def client_ready(self, client, db):
        self.fully_loaded = True
        self.update_modules_in_db()

    async def _check_pass(self, message) -> bool:
        """Block third-party module installs until LoaderRestrictor is passed."""
        if self._db.get("LoaderRestrictor", "passed", False):
            return False

        inline = getattr(self, "inline", None)
        if not getattr(inline, "init_complete", False):
            # Do not soft-lock installs when the inline bot is unavailable.
            return False

        await utils.answer(
            message,
            self.strings["verify_required"].format(inline.bot_username),
        )
        return True

    def update_modules_in_db(self):
        """Persist the mapping of loaded modules to their origins."""
        previous = self.get("loaded_modules", {})
        known_urls = (
            {
                name: origin
                for name, origin in previous.items()
                if isinstance(origin, str)
                and origin.startswith(("http://", "https://"))
            }
            if isinstance(previous, dict)
            else {}
        )
        origins = {}
        for module in self.allmodules.modules:
            name = module.__class__.__name__
            origin = getattr(module, "__origin__", "<core>")
            if isinstance(origin, str) and origin.startswith(("http://", "https://")):
                known_urls[name] = origin
            origins[name] = known_urls.get(name, origin)
        self.set("loaded_modules", origins)

    def _remember_origin(self, class_name: str, url: str) -> None:
        """Keep the download URL so ``.ml`` can show the install command."""
        loaded = self.get("loaded_modules", {})
        if not isinstance(loaded, dict):
            loaded = {}
        loaded[class_name] = url
        self.set("loaded_modules", loaded)

    def _loaded_command_name(self, name: str, handler) -> str:
        prefix = utils.escape_html(self.get_prefix())
        result = f"<code>{prefix}{utils.escape_html(name)}</code>"
        aliases = getattr(handler, "aliases", None) or []
        if not aliases and (alias := getattr(handler, "alias", None)):
            aliases = [alias]
        if aliases:
            result += " ({})".format(
                ", ".join(
                    f"<code>{prefix}{utils.escape_html(alias)}</code>"
                    for alias in aliases
                )
            )
        return result

    @staticmethod
    def _module_display_name(instance) -> str:
        strings = getattr(instance, "strings", {})
        try:
            name = strings("name")
        except (TypeError, KeyError, AttributeError):
            name = strings.get("name") if isinstance(strings, dict) else None
        if not name or name == "Unknown strings: name":
            base = getattr(strings, "_base_strings", {})
            name = base.get("name") if isinstance(base, dict) else None
        if not name:
            class_strings = getattr(type(instance), "strings", {})
            name = (
                class_strings.get("name")
                if isinstance(class_strings, dict)
                else None
            )
        return (name or instance.__class__.__name__).strip()

    def _loaded_message(
        self,
        instance,
        source: str,
        origin: str,
        blob_link: bool = False,
        rich: bool | None = None,
    ) -> str:
        """Render the Heroku-style module load message."""

        if rich is None:
            rich = bool(self.config["rich_mode"])

        modname = self._module_display_name(instance)
        version_raw = getattr(instance, "__version__", None)
        if isinstance(version_raw, (tuple, list)):
            version = ".".join(map(str, version_raw))
        elif version_raw is not None:
            version = str(version_raw).strip()
        else:
            version = ""

        doc = inspect.getdoc(instance) or ""
        mod_doc = (
            "<i>\n<tg-emoji emoji-id=5879813604068298387>ℹ️</tg-emoji>"
            f" {utils.escape_html(doc)}</i>\n\n"
            if doc
            else ""
        )

        depends_from = []
        for key in dir(instance):
            value = getattr(instance, key, None)
            if isinstance(value, loader.Library):
                depends_from.append(
                    "<tg-emoji emoji-id=5197195523794157505>▫️</tg-emoji>"
                    " <code>{}</code> <b>{}</b> <code>{}</code>".format(
                        value.__class__.__name__,
                        self.strings["by"],
                        (
                            value.developer
                            if isinstance(getattr(value, "developer", None), str)
                            else "Unknown"
                        ),
                    )
                )
        depends_from = (
            self.strings["depends_from"].format("\n".join(depends_from))
            if depends_from
            else ""
        )

        try:
            placeholders = utils.help_placeholders(instance.__class__.__name__, self)
        except Exception:
            placeholders = []

        developer_match = re.search(r"# ?meta developer: ?(.+)", source)
        developer = (
            self.strings["developer"].format(
                utils.escape_html(developer_match.group(1).strip())
            )
            if developer_match
            else ""
        )

        link = (
            self.strings["modlink"].format(utils.escape_html(origin))
            if origin != "<string>" and self.config["share_link"]
            else ""
        )
        blob_warning = self.strings["blob_link"] if blob_link else ""

        modhelp = []
        for _name, fun in sorted(instance.commands.items(), key=lambda x: x[0]):
            modhelp.append(
                (
                    "{} {} - {}"
                    if rich
                    else "{} {} {}"
                ).format(
                    self.config["command_emoji"],
                    self._loaded_command_name(_name, fun),
                    (
                        utils.escape_html(inspect.getdoc(fun))
                        if fun.__doc__
                        else self.strings["undoc"]
                    ),
                )
            )

        inline = getattr(self, "inline", None)
        if inline and getattr(inline, "init_complete", False):
            for _name, fun in sorted(
                instance.inline_handlers.items(), key=lambda x: x[0]
            ):
                modhelp.append(
                    self.strings["ihandler"].format(
                        f"@{inline.bot_username} {_name}",
                        (
                            utils.escape_html(inspect.getdoc(fun))
                            if fun.__doc__
                            else self.strings["undoc"]
                        ),
                    )
                )

        if not rich:
            return self.strings["loaded"].format(
                modname,
                f"<b><i> (v{utils.escape_html(version)})</i></b>" if version else "",
                utils.ascii_face(),
                mod_doc,
                "<blockquote expandable>{}</blockquote>".format("\n".join(modhelp))
                if modhelp
                else "",
                "\n<blockquote expandable>{}</blockquote>".format(
                    "\n".join(placeholders)
                )
                if placeholders
                else "",
                developer,
                depends_from,
                link,
                blob_warning,
                "",
            )

        title = (
            '<tg-emoji emoji-id="5134452506935427991">🪐</tg-emoji>'
            f" <b>{utils.escape_html(modname)}</b>"
            + (f" <code>({utils.escape_html(version)})</code>" if version else "")
        )
        parts = [f"<p>{title}</p>"]
        if doc:
            parts.append(
                "<p><i><tg-emoji emoji-id=5879813604068298387>ℹ️</tg-emoji> "
                + utils.escape_html(doc).replace("\n", "<br/>")
                + "</i></p>"
            )
        if modhelp:
            parts.append(
                "<details><summary>"
                + self.strings["batch_commands"]
                + "</summary>"
                + "".join(
                    f"<p>{line.replace(chr(10), '<br/>')}</p>" for line in modhelp
                )
                + "</details>"
            )
        if placeholders:
            parts.append(
                "<details><summary>"
                + self.strings["loaded_placeholders"]
                + "</summary>"
                + "".join(
                    f"<p>{line.replace(chr(10), '<br/>')}</p>"
                    for line in placeholders
                )
                + "</details>"
            )
        for extra in (developer, depends_from, link, blob_warning):
            if extra:
                parts.append("<p>" + extra.replace("\n", "<br/>") + "</p>")
        return "".join(parts)

    def _load_error_text(self, exc: Exception) -> str:
        """Map an internal load error to a localised user-facing message."""

        if isinstance(exc, FileNotFoundError):
            return self.strings["no_file"]
        if isinstance(exc, ValueError) and "Pass a URL" in str(exc):
            return self.strings["provide_module"]
        if isinstance(exc, UnicodeError):
            return self.strings["bad_unicode"]
        logger.debug("External module load failed: %s", exc)
        return self.strings["load_failed"]

    async def _send_loaded_message(
        self,
        message,
        instance,
        source: str,
        origin: str,
        blob_link: bool = False,
    ) -> None:
        text = self._loaded_message(instance, source, origin, blob_link=blob_link)
        if self.config["rich_mode"]:
            await utils.answer_with_media_fallback(message, rich_message=text)
        else:
            await utils.answer(message, text)

    def _modules_dir(self) -> Path:
        return Path(getattr(loader, "LOADED_MODULES_DIR", "modules/heroku"))

    @staticmethod
    def _clean_name(value: str) -> str:
        name = _NAME_RE.sub("_", Path(value).stem).strip("_")
        return name or "module"

    def _persist_configs_sync(self) -> bool:
        """Flush changed module/library config values into the JSON database."""
        changed = False

        for mod in list(self.allmodules.modules):
            config = getattr(mod, "config", None)
            if not isinstance(config, loader.ModuleConfig) or not config:
                continue
            for option, item in config._config.items():
                if not hasattr(item, "_save_marker"):
                    continue
                delattr(item, "_save_marker")
                mod.pointer("__config__", {})[option] = item.value
                changed = True

        for lib in list(self.allmodules.libraries):
            config = getattr(lib, "config", None)
            if not isinstance(config, loader.ModuleConfig) or not config:
                continue
            for option, item in config._config.items():
                if not hasattr(item, "_save_marker"):
                    continue
                delattr(item, "_save_marker")
                lib._lib_pointer("__config__", {})[option] = item.value
                changed = True

        if changed:
            self._db.save()
        return changed

    async def _persist_configs(self) -> bool:
        """Async wrapper used by the autosave loop."""
        return self._persist_configs_sync()

    @loader.loop(interval=3, wait_before=True, autostart=True)
    async def _config_autosaver(self):
        await self._persist_configs()

    async def install_requirements(self, requirements: list) -> bool:
        """Install pip requirements requested by a Heroku module."""
        is_venv = hasattr(sys, "real_prefix") or sys.prefix != getattr(
            sys, "base_prefix", sys.prefix
        )
        need_user_flag = getattr(loader, "USER_INSTALL", False) and not is_venv

        cmd = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--upgrade",
            "-q",
            "--disable-pip-version-check",
            "--no-warn-script-location",
            *(["--user"] if need_user_flag else []),
            *requirements,
        ]

        def _error_text(out: bytes, err: bytes) -> str:
            return (err or out or b"").decode("utf-8", errors="replace").strip()

        utils.ensure_child_watcher()
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await proc.communicate()
            if (
                requirements
                and proc.returncode != 0
                and "externally-managed-environment" in _error_text(out, err).lower()
            ):
                cmd.insert(-len(requirements), "--break-system-packages")
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                out, err = await proc.communicate()
        except Exception as e:
            loader.LAST_PIP_ERROR = str(e)
            return False

        if proc.returncode != 0:
            loader.LAST_PIP_ERROR = _error_text(out, err)[-500:] or f"pip exited with code {proc.returncode}"
            logger.warning(
                "Failed to install requirements %s: %s",
                requirements,
                loader.LAST_PIP_ERROR,
            )
            return False

        loader.LAST_PIP_ERROR = ""
        loader.ensure_user_site_on_path()
        return True

    async def install_packages(self, packages: list) -> bool:
        """Install system packages requested by a Heroku module (best effort)."""
        try:
            is_root = os.geteuid() == 0

            def _which(names):
                for name in names:
                    path = shutil.which(name)
                    if path:
                        return path
                return None

            pm = None
            for marker, name in (
                (["apt", "apt-get"], "apt"),
                (["apk"], "apk"),
                (["dnf"], "dnf"),
                (["yum"], "yum"),
                (["pacman"], "pacman"),
                (["brew"], "brew"),
            ):
                if _which(marker):
                    pm = name
                    break

            if not pm:
                return False

            if pm == "apt":
                tool = _which(["apt", "apt-get"])
                cmd = [tool, "install", "-y", *packages]
            elif pm == "apk":
                cmd = ["apk", "add", "--no-cache", *packages]
            elif pm == "dnf":
                cmd = ["dnf", "install", "-y", *packages]
            elif pm == "yum":
                cmd = ["yum", "install", "-y", *packages]
            elif pm == "pacman":
                cmd = ["pacman", "-Syu", "--noconfirm", *packages]
            else:
                cmd = ["brew", "install", *packages]

            if not is_root and shutil.which("sudo"):
                cmd = ["sudo", *cmd]

            utils.ensure_child_watcher()
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _out, _err = await proc.communicate()
            return proc.returncode == 0
        except Exception:
            return False

    async def _get_repo(self, repo: str) -> list[str]:
        """Fetch the ``full.txt`` module list of a repository."""
        repo = (repo or "").strip().rstrip("/")
        cached = self._links_cache.get(repo)
        if cached and cached.get("exp", 0) >= time.time():
            return cached["data"]

        try:
            content = await utils.run_sync(
                fetch_text,
                f"{repo}/full.txt",
                auth=self.config.get("basic_auth"),
                trusted_url=self.config.get("MODULES_REPO"),
            )
        except Exception:
            logger.warning("Can't load repository contents of %s", repo, exc_info=True)
            return []

        data = [line.strip() for line in content.splitlines() if line.strip()]
        self._links_cache[repo] = {"exp": time.time() + 300, "data": data}
        return data

    async def get_repo_list(self, only_primary: bool = False) -> dict:
        """Return ``{repo: {button_id: url}}`` for all configured repositories."""
        repos = [self.config.get("MODULES_REPO") or ""]
        if not only_primary:
            additional = list(self.config.get("ADDITIONAL_REPOS") or [])
            # Older versions of the compatibility layer stored repositories
            # in a dedicated database key; keep supporting it.
            for repo in self._db.get(OWNER_NS, "repos", []) or []:
                if repo not in additional:
                    additional.append(repo)
            repos += additional

        result = {}
        for repo_id, repo in enumerate(repos):
            if not isinstance(repo, str) or not repo.startswith("http"):
                continue
            links = await self._get_repo(repo)
            result[repo] = {
                f"Mod/{repo_id}/{i}": f'{repo.strip("/")}/{link}.py'
                for i, link in enumerate(dict.fromkeys(links))
            }
        return result

    async def get_links_list(self) -> list[str]:
        """Return all module links from the primary and additional repos."""
        repos = await self.get_repo_list()
        primary = self.config.get("MODULES_REPO") or ""
        main = list(repos.pop(primary, {}).values())
        additional = []
        for mapping in repos.values():
            additional.extend(mapping.values())
        return main + [link for link in dict.fromkeys(additional) if link not in main]

    async def _find_link(self, module_name: str) -> str | bool:
        name = module_name.lower()
        if not name.endswith(".py"):
            name += ".py"
        return next(
            (
                link
                for link in await self.get_links_list()
                if link.lower().endswith(f"/{name}")
            ),
            False,
        )

    def flush_cache(self) -> int:
        """Flush the cache of repository links."""
        count = sum(len(item.get("data", [])) for item in self._links_cache.values())
        self._links_cache = {}
        return count

    def inspect_cache(self) -> int:
        """Return the number of cached repository links."""
        return sum(len(item.get("data", [])) for item in self._links_cache.values())

    async def approve_internal(self, call, channel, event):
        """Join a channel and mark the approval event as handled."""
        from telethon.tl.functions.channels import JoinChannelRequest

        try:
            await self._client(JoinChannelRequest(channel))
        except Exception:
            logger.debug("Could not join channel", exc_info=True)
        event.status = True
        event.set()

        username = getattr(channel, "username", None) or ""
        title = getattr(channel, "title", None) or username
        try:
            await call.edit(
                "💫 <b>Joined "
                f'<a href="https://t.me/{utils.escape_html(username)}">'
                f"{utils.escape_html(title)}</a></b>"
            )
        except Exception:
            logger.debug("Could not edit approval message", exc_info=True)

    def _get_modules_to_load(self):
        return self.get("loaded_modules", {})

    async def unload_module(self, module: str, force: bool = False) -> str:
        """Unload a module and return a human-readable status string."""
        instance = self.lookup(module)
        if instance and getattr(instance, "__origin__", "").startswith("<core"):
            return f"❌ Module {module} is core and cannot be unloaded"

        if isinstance(instance, loader.Library):
            return f"❌ {module} is a library and cannot be unloaded this way"

        previous = self._db.get(OWNER_NS, "remove_core_protection", False)
        if force:
            self._db.set(OWNER_NS, "remove_core_protection", True)
        try:
            worked = await self.allmodules.unload_module(module)
        except Exception as exc:
            return f"❌ Failed to unload {module}: {exc}"
        finally:
            if force:
                self._db.set(OWNER_NS, "remove_core_protection", previous)

        if not worked:
            return f"❌ Module {module} not found"

        if not getattr(self.allmodules, "secure_boot", False):
            loaded = self.get("loaded_modules", {})
            if isinstance(loaded, dict):
                self.set(
                    "loaded_modules",
                    {
                        name: link
                        for name, link in loaded.items()
                        if name not in worked
                    },
                )

        return f"✅ Unloaded {', '.join(worked)}"

    async def download_and_install(
        self,
        module_name: str,
        message=None,
        force_pm: bool = False,
        name: str | None = None,
        _loaded_modules: list | None = None,
    ) -> int:
        """Download a module by name or URL and install it.

        Returns :data:`MODULE_LOADING_SUCCESS` or :data:`MODULE_LOADING_FAILED`.
        """
        if await self._check_pass(message):
            return MODULE_LOADING_FAILED

        try:
            module_name = (module_name or "").strip()
            blob_link = False
            resolved_name = name

            if re.match(r"^https?://", module_name):
                url = module_name
                if re.match(
                    r"^(https:\/\/github\.com\/.*?\/.*?\/blob\/.*\.py)|"
                    r"(https:\/\/gitlab\.com\/.*?\/.*?\/-\/blob\/.*\.py)$",
                    url,
                ):
                    url = url.replace("/blob/", "/raw/")
                    blob_link = True
            else:
                url = await self._find_link(module_name)
                resolved_name = name or module_name
                if not url:
                    if message is not None:
                        await utils.answer(
                            message,
                            self.strings["no_module"].format(
                                utils.escape_html(module_name),
                                prefix=utils.escape_html(self.get_prefix()),
                            ),
                        )
                    return MODULE_LOADING_FAILED

            validate_url(url)
            doc = await utils.run_sync(
                fetch_text,
                url,
                auth=self.config.get("basic_auth"),
                trusted_url=self.config.get("MODULES_REPO"),
            )

            installed = await self.load_module(
                doc,
                message,
                resolved_name,
                url,
                blob_link=blob_link,
                _loaded_modules=_loaded_modules,
            )
            return MODULE_LOADING_SUCCESS if installed else MODULE_LOADING_FAILED
        except Exception:
            logger.exception("Failed to install external module %s", module_name)
            return MODULE_LOADING_FAILED

    async def load_module(
        self,
        doc: str,
        message=None,
        name: str | None = None,
        origin: str = "<string>",
        did_requirements: bool = False,
        save_fs: bool = True,
        blob_link: bool = False,
        did_requires: bool = False,
        did_packages: bool = False,
        _raise_install_errors: bool = False,
        _loaded_modules: list | None = None,
    ) -> bool:
        """Load a module from source text, installing its dependencies."""
        module_label = name or origin
        source = doc if isinstance(doc, str) else doc.decode("utf-8-sig")

        # Honour optional module scopes before doing any work.
        normalized = [
            line.replace(" ", "").lower() for line in source.splitlines()
        ]
        if "#scope:ffmpeg" in normalized and not shutil.which("ffmpeg"):
            if message is not None:
                await utils.answer(
                    message,
                    self.strings["ffmpeg_required"],
                )
            return False

        if "#scope:inline" in normalized and not self.allmodules.inline.init_complete:
            if message is not None:
                await utils.answer(
                    message,
                    self.strings["inline_scope_required"],
                )
            return False

        if not did_requires:
            match = loader.VALID_PIP_PACKAGES.search(source)
            requirements = []
            if match:
                requirements = [
                    item
                    for item in match.group(1).split()
                    if not item.startswith(("-", "_", "."))
                ]
            if requirements:
                logger.debug("Installing requirements for %s: %s", module_label, requirements)
                result = await self.install_requirements(requirements)
                if not result:
                    logger.error(
                        "Module %s requirements failed to install: %s",
                        module_label,
                        requirements,
                    )
                    if message is not None:
                        await utils.answer(
                            message,
                            self.strings["requirements_failed"],
                        )
                    if _raise_install_errors:
                        raise RuntimeError(
                            f"Failed to install requirements: {requirements}"
                        )
                    return False

                import importlib

                importlib.invalidate_caches()
                return await self.load_module(
                    source,
                    message,
                    name,
                    origin,
                    did_requirements=did_requirements,
                    save_fs=save_fs,
                    blob_link=blob_link,
                    did_requires=True,
                    did_packages=did_packages,
                    _raise_install_errors=_raise_install_errors,
                    _loaded_modules=_loaded_modules,
                )

        if not did_packages:
            match = loader.VALID_APT_PACKAGES.search(source)
            packages = []
            if match:
                packages = [
                    item
                    for item in match.group(1).split()
                    if not item.startswith(("-", "_", "."))
                ]
            if packages:
                logger.debug("Installing system packages for %s: %s", module_label, packages)
                result = await self.install_packages(packages)
                if not result:
                    logger.error(
                        "Module %s system packages failed to install: %s",
                        module_label,
                        packages,
                    )
                    if message is not None:
                        await utils.answer(
                            message,
                            self.strings["packages_failed"],
                        )
                    if _raise_install_errors:
                        raise RuntimeError(
                            f"Failed to install system packages: {packages}"
                        )
                    return False

                import importlib

                importlib.invalidate_caches()
                return await self.load_module(
                    source,
                    message,
                    name,
                    origin,
                    did_requirements=did_requirements,
                    save_fs=save_fs,
                    blob_link=blob_link,
                    did_requires=did_requires,
                    did_packages=True,
                    _raise_install_errors=_raise_install_errors,
                    _loaded_modules=_loaded_modules,
                )

        try:
            instance = await self._load_source(
                message, source, name or origin, origin
            )
        except Exception:
            logger.exception("Loading external module %s failed", module_label)
            if message is not None:
                await utils.answer(message, self.strings["load_failed"])
            if _raise_install_errors:
                raise
            return False

        if _loaded_modules is not None:
            _loaded_modules.append(instance)
        return True

    async def _read_source(self, message, argument: str) -> tuple[str, str]:
        """Return ``(source, suggested_name)`` for a URL, path or reply."""
        argument = (argument or "").strip()
        if argument.startswith(("https://", "http://")):
            validate_url(argument)
            return await utils.run_sync(fetch_text, argument), Path(
                argument.split("?", 1)[0]
            ).stem

        if argument:
            path = Path(argument).expanduser()
            if path.is_file():
                return path.read_text(encoding="utf-8"), path.stem
            # Bare module name: look it up in the Heroku modules directory.
            candidate = self._modules_dir() / f"{self._clean_name(argument)}.py"
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8"), candidate.stem
            raise FileNotFoundError(f"File not found: {argument}")

        reply = await message.get_reply_message()
        if reply is not None and (reply.document or reply.text):
            if reply.document:
                data = await reply.download_media(bytes)
                return data.decode("utf-8-sig"), "downloaded_module"
            return reply.raw_text, "downloaded_module"

        raise ValueError("Pass a URL, a file path or reply to a module file")

    async def _load_source(
        self,
        message,
        source: str,
        name: str,
        origin: str,
        install_deps: bool = False,
    ):
        from importlib.machinery import ModuleSpec

        if install_deps:
            requested = []
            match = loader.VALID_PIP_PACKAGES.search(source)
            if match:
                requested = [
                    item
                    for item in match.group(1).split()
                    if not item.startswith(("-", "_", "."))
                ]
            if requested:
                if message is not None:
                    await utils.answer(
                        message,
                        self.strings["requirements_installing"].format(
                            "\n".join(
                                f"{self.config['command_emoji']} {req}"
                                for req in requested
                            )
                        ),
                    )
                if not await self.install_requirements(requested):
                    raise RuntimeError(
                        f"Failed to install requirements: {requested}"
                    )

            packages = []
            match = loader.VALID_APT_PACKAGES.search(source)
            if match:
                packages = [
                    item
                    for item in match.group(1).split()
                    if not item.startswith(("-", "_", "."))
                ]
            if packages:
                if message is not None:
                    await utils.answer(
                        message,
                        self.strings["requirements_installing"].format(
                            "\n".join(
                                f"{self.config['command_emoji']} {pkg}"
                                for pkg in packages
                            )
                        ),
                    )
                if not await self.install_packages(packages):
                    raise RuntimeError(
                        f"Failed to install system packages: {packages}"
                    )

        module_name = f"heroku.modules.{self._clean_name(name)}"

        def _spec():
            return ModuleSpec(
                module_name,
                StringLoader(source, origin),
                origin=origin,
            )

        try:
            instance = await self.allmodules.register_module(
                _spec(), module_name, origin=origin, save_fs=True
            )
        except ImportError as exc:
            missing = getattr(exc, "name", None)
            if not missing:
                raise
            top_level = missing.split(".")[0]
            requirement = loader.IMPORT_PIP_ALIASES.get(top_level.lower(), top_level)
            logger.debug(
                "Module %s needs %s, installing it", module_name, requirement
            )
            if not await self.install_requirements([requirement]):
                detail = getattr(loader, "LAST_PIP_ERROR", "")
                if detail:
                    raise RuntimeError(
                        f"{exc} (failed to install {requirement}: {detail[:300]})"
                    ) from exc
                raise
            loader.ensure_user_site_on_path()
            instance = await self.allmodules.register_module(
                _spec(), module_name, origin=origin, save_fs=True
            )

        if instance is None:
            raise TypeError("Module did not return a Module instance")
        if not isinstance(instance, loader.Library):
            # Populate the module config from the database before the module
            # runs its ready hooks, exactly like a startup load would.
            self.allmodules.send_config_one(instance)
            await self.allmodules.send_ready_one(instance, from_dlmod=True)
        return instance

    @loader.command()
    @loader.owner
    async def dlmodcmd(self, message):
        """<url|reply> [-n name] - Download and load a Heroku module"""
        await self._dlmod(message)

    @loader.command()
    @loader.owner
    async def dlmcmd(self, message):
        """<url|reply> - Alias for .dlmod"""
        await self._dlmod(message)

    async def _dlmod(self, message):
        if await self._check_pass(message):
            return

        raw = utils.get_args_raw(message)
        name_hint = None
        match = re.search(r"(?:^|\s)-n\s+(\S+)", raw)
        if match:
            name_hint = match.group(1)
            raw = raw[: match.start()].strip()

        is_url = raw.startswith(("http://", "https://"))
        blob_link = bool(
            is_url
            and re.match(
                r"^(https:\/\/github\.com\/.*?\/.*?\/blob\/.*\.py)|"
                r"(https:\/\/gitlab\.com\/.*?\/.*?\/-\/blob\/.*\.py)$",
                raw,
            )
        )
        await utils.answer(
            message,
            self.strings["installing"].format(name_hint or raw or "module"),
        )
        try:
            source, suggested = await self._read_source(message, raw)
            instance = await self._load_source(
                message,
                source,
                name_hint or suggested,
                "<string>",
                install_deps=True,
            )
            if is_url:
                self._remember_origin(instance.__class__.__name__, raw)
            await self._send_loaded_message(
                message, instance, source, raw if is_url else "<string>", blob_link
            )
        except Exception as exc:
            await utils.answer(
                message,
                self._load_error_text(exc),
            )

    @loader.command()
    @loader.owner
    async def loadmodcmd(self, message):
        """<path|url|name> - Load an existing Heroku module"""
        await self._loadmod(message)

    @loader.command()
    @loader.owner
    async def lmcmd(self, message):
        """<path|url|name> - Alias for .loadmod"""
        await self._loadmod(message)

    async def _loadmod(self, message):
        if await self._check_pass(message):
            return

        try:
            raw = utils.get_args_raw(message).strip()
            is_url = raw.startswith(("http://", "https://"))
            blob_link = bool(
                is_url
                and re.match(
                    r"^(https:\/\/github\.com\/.*?\/.*?\/blob\/.*\.py)|"
                    r"(https:\/\/gitlab\.com\/.*?\/.*?\/-\/blob\/.*\.py)$",
                    raw,
                )
            )
            await utils.answer(
                message,
                self.strings["installing"].format(raw or "module"),
            )
            source, suggested = await self._read_source(message, raw)
            # A reply (or URL) is source text, so it must be persisted into the
            # Heroku modules directory.  Only an explicit local path already
            # lives on disk and must not be copied.
            origin = "<string>" if not raw or is_url else "<file>"
            instance = await self._load_source(
                message, source, suggested, origin, install_deps=True
            )
            if is_url:
                self._remember_origin(instance.__class__.__name__, raw)
            await self._send_loaded_message(
                message, instance, source, raw if is_url else origin, blob_link
            )
        except Exception as exc:
            await utils.answer(
                message,
                self._load_error_text(exc),
            )

    @loader.command()
    @loader.owner
    async def mlcmd(self, message):
        """<module> - Send module as a file"""
        args = utils.get_args_raw(message).strip()
        if not args:
            await utils.answer(
                message,
                self.strings["args"].format(
                    prefix=utils.escape_html(self.get_prefix())
                ),
            )
            return

        await utils.answer(message, self.strings["ml_load_module"])

        modules = [
            (module, str(module.strings("name")), module.__class__.__name__)
            for module in self.allmodules.modules
            if module is not None
        ]

        exact = True
        match = next(
            (
                entry
                for entry in modules
                if args.lower() in {entry[1].lower(), entry[2].lower()}
            ),
            None,
        )
        if match is None:
            match = next(
                reversed(
                    sorted(
                        modules,
                        key=lambda entry: difflib.SequenceMatcher(
                            None, args.lower(), entry[1].lower()
                        ).ratio(),
                    )
                ),
                None,
            )
            exact = False

        if match is None:
            await utils.answer(message, self.strings["404"])
            return

        module, class_name, _ = match
        source = getattr(module, "__source__", None)
        if source is None:
            sys_module = inspect.getmodule(module)
            source = getattr(getattr(sys_module, "__loader__", None), "data", None)
        if isinstance(source, str):
            module_data = source.encode("utf-8")
        elif isinstance(source, (bytes, bytearray)):
            module_data = bytes(source)
        else:
            await utils.answer(message, self.strings["404"])
            return

        module_doc = module_data.decode("utf-8", errors="ignore")
        if any(
            line.replace(" ", "").lower() == "#scope:no_ml"
            for line in module_doc.splitlines()
        ):
            await utils.answer(
                message,
                self.strings["no_ml"].format(utils.escape_html(class_name)),
            )
            return

        link = getattr(module, "__origin__", "<core>")
        if not utils.check_url(link):
            loaded = self.get("loaded_modules", {})
            if isinstance(loaded, dict):
                link = loaded.get(module.__class__.__name__, link)
        not_exact = "" if exact else self.strings["not_exact"]
        text = self.strings[
            "link" if utils.check_url(link) else "file"
        ].format(
            class_name=utils.escape_html(class_name),
            url=utils.escape_html(link),
            not_exact=not_exact,
            prefix=utils.escape_html(self.get_prefix()),
        )

        file = io.BytesIO(module_data)
        file.name = f"{self._clean_name(class_name)}.py"
        file.seek(0)

        await utils.answer(message, text, file=file)

    @loader.command()
    @loader.owner
    async def unloadmodcmd(self, message):
        """<name> [-f] - Unload a Heroku module (-f allows core modules)"""
        await self._unloadmod(message)

    @loader.command()
    @loader.owner
    async def ulmcmd(self, message):
        """<name> [-f] - Alias for .unloadmod"""
        await self._unloadmod(message)

    async def _unloadmod(self, message):
        arguments = utils.get_args(message)
        force = any(arg in {"-f", "--force"} for arg in arguments)
        names = [arg for arg in arguments if arg not in {"-f", "--force"}]
        if not names:
            await utils.answer(message, self.strings["unload_usage"])
            return

        previous = self._db.get(OWNER_NS, "remove_core_protection", False)
        if force:
            self._db.set(OWNER_NS, "remove_core_protection", True)

        try:
            for name in names:
                try:
                    removed = await self.allmodules.unload_module(name)
                except Exception as exc:
                    await utils.answer(
                        message,
                        self.strings["unload_failed"].format(
                            utils.escape_html(name)
                        ),
                    )
                    continue
                if removed:
                    await utils.answer(
                        message,
                        self.strings["unloaded_modules"].format(
                            utils.escape_html(", ".join(removed))
                        ),
                    )
                else:
                    await utils.answer(
                        message,
                        self.strings["module_not_found"].format(
                            utils.escape_html(name)
                        ),
                    )
        finally:
            if force:
                self._db.set(OWNER_NS, "remove_core_protection", previous)

    @loader.command()
    @loader.owner
    async def addrepocmd(self, message):
        """<https url> - Register a module repository"""
        url = utils.get_args_raw(message).strip()
        try:
            validate_url(url)
        except Exception as exc:
            await utils.answer(
                message,
                self.strings["invalid_repo_url"],
            )
            return

        repos = self._db.get(OWNER_NS, "repos", [])
        if url in repos:
            await utils.answer(
                message, self.strings["repo_exists"].format(utils.escape_html(url))
            )
            return
        repos.append(url)
        self._db.set(OWNER_NS, "repos", repos)

        additional = list(self.config.get("ADDITIONAL_REPOS") or [])
        if url not in additional:
            additional.append(url)
            self.config["ADDITIONAL_REPOS"] = additional

        await utils.answer(
            message, self.strings["repo_added"].format(utils.escape_html(url))
        )

    @loader.command()
    @loader.owner
    async def delrepocmd(self, message):
        """<https url> - Remove a registered module repository"""
        url = utils.get_args_raw(message).strip()
        repos = self._db.get(OWNER_NS, "repos", [])
        if url not in repos:
            await utils.answer(
                message, self.strings["repo_not_exists"].format(utils.escape_html(url))
            )
            return
        repos.remove(url)
        self._db.set(OWNER_NS, "repos", repos)

        additional = list(self.config.get("ADDITIONAL_REPOS") or [])
        if url in additional:
            additional.remove(url)
            self.config["ADDITIONAL_REPOS"] = additional

        await utils.answer(
            message, self.strings["repo_deleted"].format(utils.escape_html(url))
        )
