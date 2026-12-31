"""Public entry point for the Heroku Userbot compatibility layer.

The layer runs Heroku modules alongside TeleSender's native plugins.  It owns a
separate module registry, a separate JSON database and a separate command
dispatcher, and shares TeleSender's already connected Telethon client through a
thin adapter (see :mod:`src.compatibility.heroku.telegram.adapter`).
"""

from __future__ import annotations

import asyncio
import atexit
import importlib
import importlib.abc
import importlib.util
import logging
import os
import sys
from pathlib import Path

from .shims import install_optional_shims

logger = logging.getLogger(__name__)

_COMPAT_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _COMPAT_DIR.parents[1]

_HOOKS_INSTALLED = False


class _AliasFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Redirect one module prefix to another without loading a second copy."""

    def __init__(self, aliases: dict[str, str]):
        self.aliases = aliases

    def _target(self, fullname: str) -> str | None:
        for prefix, target in self.aliases.items():
            if fullname == prefix or fullname.startswith(prefix + "."):
                return target + fullname[len(prefix) :]
        return None

    def find_spec(self, fullname, path=None, target=None):
        if self._target(fullname) is None:
            return None
        return importlib.util.spec_from_loader(fullname, self, is_package=True)

    def create_module(self, spec):
        real_name = self._target(spec.name)
        if real_name is None:  # pragma: no cover - defensive
            return None
        module = importlib.import_module(real_name)
        sys.modules[spec.name] = module
        return module

    def exec_module(self, module):  # pragma: no cover - nothing to execute
        return None


def _install_dialog_community_shim() -> None:
    """Make Telethon's ``iter_dialogs`` tolerate ``DialogCommunity`` dialogs.

    Newer Telegram layers return ``DialogCommunity`` entries which, unlike
    regular ``Dialog`` objects, only carry ``community_id``.  Telethon's dialog
    iterator assumes every entry has ``peer``, ``top_message`` and the usual
    counters, so one such dialog breaks the whole iteration.  This shim fills
    in those fields from ``community_id`` so dialog scanning keeps working.
    """
    from telethon.tl import types as tl_types

    cls = tl_types.DialogCommunity
    if getattr(cls, "_telesender_dialog_shim", False):
        return

    original_init = cls.__init__

    def __init__(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        self.peer = tl_types.PeerChannel(self.community_id)
        self.top_message = 0
        self.folder_id = None
        self.pts = 0
        self.unread_count = 0
        self.unread_mentions_count = 0
        self.unread_reactions_count = 0
        self.unread_poll_votes_count = 0
        self.draft = None

    cls.__init__ = __init__
    cls._telesender_dialog_shim = True


def _install_import_hooks() -> None:
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return

    # ``herokutl`` is a Telethon fork; map it onto the installed Telethon.
    # ``src.compatibility.heroku`` is an alias of the real ``heroku`` package so
    # both import spellings resolve to the same module objects.
    finder = _AliasFinder(
        {
            "herokutl": "telethon",
            "src.compatibility.heroku": "heroku",
        }
    )
    sys.meta_path.insert(0, finder)
    _HOOKS_INSTALLED = True


def _ensure_heroku_importable():
    install_optional_shims()
    _install_import_hooks()

    compat_dir = str(_COMPAT_DIR)
    if compat_dir not in sys.path:
        sys.path.insert(0, compat_dir)

    package = importlib.import_module("heroku")
    sys.modules.setdefault("src.compatibility.heroku", package)
    _install_dialog_community_shim()
    return package


heroku = _ensure_heroku_importable()

from heroku import main as heroku_main  # noqa: E402
from heroku.database import Database  # noqa: E402
from heroku.dispatcher import CommandDispatcher  # noqa: E402
from heroku.loader import Modules  # noqa: E402
from heroku.telegram.adapter import CustomTelegramClient  # noqa: E402
from heroku.translations import Translator  # noqa: E402

# ``heroku.loader`` computes these once at import time; point them at the
# TeleSender project instead of the compatibility package.
import heroku.loader as heroku_loader  # noqa: E402


def _configure_paths(base_path: Path, modules_dir: Path) -> None:
    base_path = Path(base_path).expanduser().resolve()
    base_path.mkdir(parents=True, exist_ok=True)
    modules_dir = Path(modules_dir).expanduser().resolve()
    modules_dir.mkdir(parents=True, exist_ok=True)

    heroku_main.set_base_path(base_path)
    os.environ["HEROKU_BASE_PATH"] = str(base_path)

    loaded_dir = modules_dir
    langpacks = loaded_dir / "langpacks"
    langpacks.mkdir(parents=True, exist_ok=True)

    heroku_loader.BASE_DIR = str(_PROJECT_ROOT)
    heroku_loader.LOADED_MODULES_DIR = str(loaded_dir)
    heroku_loader.LOADED_MODULES_PATH = loaded_dir
    heroku_loader.MODULES_LANGPACKS_DIR = str(langpacks)
    heroku_loader.MODULES_LANGPACKS_PATH = langpacks


class HerokuCompatibility:
    """Owns the Heroku runtime inside TeleSender."""

    def __init__(
        self,
        client,
        *,
        base_path: str | Path | None = None,
        modules_dir: str | Path | None = None,
        allowed_users: list[int] | None = None,
        owner_id: int | None = None,
        inline_manager=None,
    ):
        self.raw_client = client
        self.base_path = Path(base_path or (_PROJECT_ROOT / "data"))
        self.modules_dir = Path(modules_dir or (_PROJECT_ROOT / "modules" / "heroku"))
        self.allowed_users = {int(user) for user in (allowed_users or []) if user}
        self.owner_id = owner_id
        self.tele_sender_inline = inline_manager

        self.client: CustomTelegramClient | None = None
        self.db: Database | None = None
        self.translator: Translator | None = None
        self.modules: Modules | None = None
        self.dispatcher: CommandDispatcher | None = None
        self.me = None
        self.started = False
        self._handlers: list[tuple[object, object]] = []
        self.loaded: list = []
        self.errors: list[tuple[str, str]] = []
        self._atexit_handler = None
        self._inline_query_matcher = None
        self._callback_matcher = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> "HerokuCompatibility":
        if self.started:
            return self
        _configure_paths(self.base_path, self.modules_dir)

        self.me = await self.raw_client.get_me()
        self.client = CustomTelegramClient(
            self.raw_client, tg_id=getattr(self.me, "id", 0), me=self.me
        )

        self.db = Database(self.client)
        await self.db.init()

        self.translator = Translator(self.client, self.db)
        try:
            await self.translator.init()
        except Exception:
            logger.warning("Heroku translations unavailable", exc_info=True)

        self.modules = Modules(self.client, self.db, [self.client], self.translator)
        self.client.loader = self.modules
        self.client.heroku_db = self.db
        self.client.inline = self.modules.inline
        self.client.heroku_inline = self.modules.inline

        self.dispatcher = CommandDispatcher(self.modules, self.client, self.db)
        self.client.dispatcher = self.dispatcher

        # Real Telethon messages expose the host client as ``message.client``.
        # Mirror the runtime onto it so Heroku utils (e.g. ``utils.answer``
        # with ``reply_markup``) can resolve ``message.client.loader.inline``.
        self.client.attach_host_runtime()

        await self._load_builtin()
        await self._load_external()
        await self._adopt_inline_bot()
        await self._call_ready()
        self._register_event_handlers()

        self.started = True
        self._register_atexit_flush()
        logger.info(
            "Heroku compatibility started: %s module(s), %s error(s)",
            len(self.modules.modules),
            len(self.errors),
        )
        return self

    def _register_atexit_flush(self) -> None:
        """Best-effort config flush if the process exits without calling stop().

        TeleSender does not guarantee a graceful asynchronous shutdown (for
        example under ``SIGTERM``), so persist pending module config changes on
        interpreter exit as well.
        """

        def _flush() -> None:
            try:
                loader_mod = self.modules.lookup("LoaderMod") if self.modules else None
                flush = getattr(loader_mod, "_persist_configs_sync", None)
                if flush:
                    flush()
            except Exception:
                logger.debug("Failed to flush Heroku configs on exit", exc_info=True)

        self._atexit_handler = _flush
        atexit.register(_flush)

    async def _load_builtin(self) -> None:
        builtin_dir = _COMPAT_DIR / "heroku" / "builtin"
        try:
            files = sorted(
                path for path in builtin_dir.glob("*.py")
                if not path.name.startswith("_")
            )
        except OSError:
            files = [builtin_dir / "loader.py"]

        if not files:
            files = [builtin_dir / "loader.py"]

        try:
            loaded = await self.modules._register_modules(
                [str(path) for path in files], origin="<core>"
            )
            self.loaded.extend(loaded)
        except Exception as exc:
            self.errors.append(("builtin", str(exc)))
            logger.exception("Failed to load Heroku builtin modules")

    async def _load_external(self) -> None:
        try:
            files = sorted(
                path
                for path in self.modules_dir.glob("*.py")
                if not path.name.startswith("_")
            )
        except OSError:
            files = []

        if not files:
            return
        try:
            loaded = await self.modules._register_modules(
                [str(path) for path in files], origin="<file>"
            )
            self.loaded.extend(loaded)
        except Exception as exc:
            self.errors.append((str(self.modules_dir), str(exc)))
            logger.exception("Failed to load Heroku modules from %s", self.modules_dir)

    async def _adopt_inline_bot(self) -> None:
        inline = getattr(self.tele_sender_inline, "bot_client", None)
        if inline is None or not getattr(self.modules.inline, "adopt_existing_bot", None):
            return
        try:
            adopted = await self.modules.inline.adopt_existing_bot(inline)
            if adopted:
                self._register_inline_query_matcher()
                self._register_callback_matcher()
                logger.info("Heroku inline API attached to TeleSender's bot client")
        except Exception:
            logger.warning("Could not attach Heroku inline API", exc_info=True)

    # ------------------------------------------------------------------
    # Inline query arbitration
    # ------------------------------------------------------------------
    def _register_inline_query_matcher(self) -> None:
        """Tell TeleSender's inline router which queries Heroku answers.

        Both runtimes share the same inline bot client, and Telegram accepts
        only one answer per inline query.  Without this guard TeleSender's
        fallback article ("inline bot is active") would answer first and the
        Heroku form/gallery/list result would be rejected.
        """
        host_inline = self.tele_sender_inline
        register = getattr(host_inline, "register_external_inline_matcher", None)
        if register is None or self._inline_query_matcher is not None:
            return
        self._inline_query_matcher = self._claims_inline_query
        register(self._inline_query_matcher)

    def _unregister_inline_query_matcher(self) -> None:
        host_inline = self.tele_sender_inline
        unregister = getattr(host_inline, "unregister_external_inline_matcher", None)
        if unregister is not None and self._inline_query_matcher is not None:
            try:
                unregister(self._inline_query_matcher)
            except Exception:
                logger.debug("Failed to unregister inline matcher", exc_info=True)
        self._inline_query_matcher = None

    def _register_callback_matcher(self) -> None:
        """Tell TeleSender's inline router which buttons Heroku owns.

        Both runtimes register a callback handler on the same bot client.
        TeleSender's handler is registered first and answers any data without
        a ``<form_id>:<button_id>`` pair with an "Unknown action" alert, which
        is exactly what Heroku unit buttons looked like.
        """
        host_inline = self.tele_sender_inline
        register = getattr(host_inline, "register_external_callback_matcher", None)
        if register is None or self._callback_matcher is not None:
            return
        self._callback_matcher = self._claims_callback
        register(self._callback_matcher)

    def _unregister_callback_matcher(self) -> None:
        host_inline = self.tele_sender_inline
        unregister = getattr(host_inline, "unregister_external_callback_matcher", None)
        if unregister is not None and self._callback_matcher is not None:
            try:
                unregister(self._callback_matcher)
            except Exception:
                logger.debug("Failed to unregister callback matcher", exc_info=True)
        self._callback_matcher = None

    @staticmethod
    def _iter_unit_buttons(inline) -> list[dict]:
        """Flatten all button rows of all Heroku inline units."""
        buttons: list[dict] = []

        def walk(value) -> None:
            if isinstance(value, dict):
                buttons.append(value)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    walk(item)

        units = getattr(inline, "_units", {}) or {}
        for unit in list(units.values()):
            if isinstance(unit, dict):
                walk(unit.get("buttons", []))
        return buttons

    def _claims_callback(self, data: str) -> bool:
        inline = getattr(self.modules, "inline", None) if self.modules else None
        if inline is None:
            return False

        data = data or ""
        if not data:
            return False

        if data in (getattr(inline, "_custom_map", {}) or {}):
            return True

        for button in self._iter_unit_buttons(inline):
            if button.get("_callback_data") == data or button.get("data") == data:
                return True

        return False

    def _claims_inline_query(self, query: str) -> bool:
        inline = getattr(self.modules, "inline", None) if self.modules else None
        if inline is None:
            return False

        handlers = getattr(self.modules, "inline_handlers", {}) or {}
        query = (query or "").strip()
        if not query:
            # Only claim the empty query when Heroku can render its help
            # article; otherwise the host's fallback stays in charge.
            return bool(handlers)

        first = query.split()[0]
        if first in getattr(inline, "_units", {}):
            return True

        if first.lower() in handlers:
            return True

        # Input-button switch_query tokens (inline form text inputs).
        for button in self._iter_unit_buttons(inline):
            if button.get("_switch_query") == first and "input" in button:
                return True

        return False

    async def _call_ready(self) -> None:
        try:
            # Populate module configs and translators before invoking
            # client_ready(), matching upstream Heroku's boot sequence.
            self.modules.send_config()
        except Exception:
            logger.exception("Failed to apply configuration to Heroku modules")
        try:
            await self.modules.send_ready()
        except Exception:
            logger.exception("Failed to deliver client_ready() to Heroku modules")
        try:
            await self.modules.send_inline_ready()
        except Exception:
            logger.exception("Failed to deliver inline_ready() to Heroku modules")

    # ------------------------------------------------------------------
    # Event routing
    # ------------------------------------------------------------------
    def _is_allowed(self, sender_id) -> bool:
        if not self.allowed_users:
            return True
        if sender_id is None:
            return False
        if sender_id in self.allowed_users:
            return True
        return bool(self.owner_id and sender_id == self.owner_id)

    async def _handle_command(self, event) -> None:
        if not self._is_allowed(getattr(event, "sender_id", None)):
            return
        try:
            await self.dispatcher.handle_command(event)
        except Exception:
            logger.exception("Heroku command dispatch failed")

    async def _handle_incoming(self, event) -> None:
        if not self._is_allowed(getattr(event, "sender_id", None)):
            return
        try:
            await self.dispatcher.handle_incoming(event)
        except Exception:
            logger.exception("Heroku watcher dispatch failed")

    async def _handle_raw(self, event) -> None:
        try:
            await self.dispatcher.handle_raw(event)
        except Exception:
            logger.exception("Heroku raw handler dispatch failed")

    def _register_event_handlers(self) -> None:
        from telethon import events

        handlers = [
            (self._handle_command, events.NewMessage()),
            (self._handle_command, events.MessageEdited()),
            (self._handle_incoming, events.NewMessage()),
            (self._handle_incoming, events.MessageEdited()),
            (self._handle_raw, events.Raw()),
        ]
        for callback, builder in handlers:
            self.raw_client.add_event_handler(callback, builder)
            self._handlers.append((callback, builder))

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------
    async def stop(self) -> None:
        if not self.started:
            return
        self._unregister_inline_query_matcher()
        self._unregister_callback_matcher()
        if self._atexit_handler is not None:
            try:
                atexit.unregister(self._atexit_handler)
            except Exception:
                pass
            self._atexit_handler = None
        for callback, builder in self._handlers:
            try:
                self.raw_client.remove_event_handler(callback, builder)
            except Exception:
                logger.debug("Failed to remove Heroku event handler", exc_info=True)
        self._handlers.clear()

        if self.modules:
            try:
                loader_mod = self.modules.lookup("LoaderMod")
                if loader_mod and hasattr(loader_mod, "_persist_configs"):
                    await loader_mod._persist_configs()
            except Exception:
                logger.debug("Failed to flush Heroku module configs", exc_info=True)

            if getattr(self.modules, "_junk_task", None):
                self.modules._junk_task.cancel()
                try:
                    await self.modules._junk_task
                except (asyncio.CancelledError, Exception):
                    pass
            for module in list(getattr(self.modules, "modules", [])):
                try:
                    await self.modules._shutdown_module(module, "shutdown")
                except Exception:
                    logger.debug("Failed to shut down %s", module, exc_info=True)

            release = getattr(self.modules.inline, "release_existing_bot", None)
            if release is not None:
                try:
                    await release()
                except Exception:
                    logger.debug("Failed to detach Heroku inline handlers", exc_info=True)

        if self.client is not None:
            try:
                self.client.restore_host_state()
            except Exception:
                logger.debug("Failed to restore host client state", exc_info=True)

        self.started = False

    # ------------------------------------------------------------------
    # Introspection helpers (used by tests and the web UI)
    # ------------------------------------------------------------------
    def get_command(self, name: str):
        if not self.modules:
            return None
        return self.modules.commands.get(name.lower())

    def list_commands(self) -> dict[str, object]:
        return dict(self.modules.commands) if self.modules else {}

    def list_modules(self) -> list[str]:
        if not self.modules:
            return []
        return [module.__class__.__name__ for module in self.modules.modules if module]


__all__ = ["HerokuCompatibility"]
