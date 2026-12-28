"""Telegram adapter used by the Heroku compatibility layer.

Heroku subclasses ``herokutl.TelegramClient`` (a Telethon fork).  We must not
create a second account client, nor replace TeleSender's client, so this module
provides a thin *view* around the already connected Telethon client.  The view
adds the handful of attributes and helpers Heroku modules expect and delegates
everything else to the real client.
"""

from __future__ import annotations

import logging
import time
import typing

logger = logging.getLogger(__name__)

_SPECIAL_ATTRIBUTES = {
    "tg_id",
    "_tg_id",
    "me",
    "heroku_me",
    "hikka_me",
    "dispatcher",
    "loader",
    "heroku_inline",
    "inline",
    "heroku_db",
    "api_id",
    "api_hash",
    "_channels_cache",
    "_heroku_entity_cache",
    "_heroku_perms_cache",
}

# Attributes that should be stored on the proxy AND forwarded to the real
# Telegram client (the real client uses them for its own behavior).
_SHARED_ATTRIBUTES = {"parse_mode"}

# Heroku code frequently receives *real* Telethon messages, whose ``message.client``
# is the host client rather than this proxy.  Mirror the Heroku runtime attributes
# onto the host client so paths like ``message.client.loader.inline.form(...)`` and
# ``message.client.tg_id`` keep working.
_HOST_MIRRORED_ATTRIBUTES = {
    "tg_id",
    "_tg_id",
    "me",
    "heroku_me",
    "hikka_me",
    "dispatcher",
    "loader",
    "inline",
    "heroku_inline",
    "heroku_db",
}

_MISSING = object()

_BUILD_ATTR = "__heroku_adapter__"


class CustomTelegramClient:
    """A Telethon-compatible proxy with Heroku-specific helpers."""

    def __init__(
        self,
        client,
        api_id=None,
        api_hash=None,
        *,
        tg_id: int | None = None,
        me=None,
        **kwargs,
    ):
        # Real-client construction mode (used by compat modules like telesender_web
        # that create temporary clients for account login flows).
        if api_id is not None or api_hash is not None:
            from telethon import TelegramClient

            client = TelegramClient(client, api_id, api_hash, **kwargs)

        object.__setattr__(self, "_client", client)
        object.__setattr__(self, "_host_mirrored_originals", {})
        resolved_id = tg_id or getattr(me, "id", None)
        if resolved_id is None:
            resolved_id = getattr(client, "tg_id", 0) or 0
        object.__setattr__(self, "tg_id", int(resolved_id))
        object.__setattr__(self, "_tg_id", int(resolved_id))
        object.__setattr__(self, "me", me)
        object.__setattr__(self, "heroku_me", me)
        object.__setattr__(self, "hikka_me", me)
        object.__setattr__(self, "dispatcher", None)
        object.__setattr__(self, "loader", None)
        object.__setattr__(self, "inline", None)
        object.__setattr__(self, "heroku_inline", None)
        object.__setattr__(self, "heroku_db", None)
        object.__setattr__(self, "_host_parse_mode", getattr(client, "parse_mode", None))
        object.__setattr__(self, "parse_mode", "html")
        try:
            setattr(client, "parse_mode", "html")
        except Exception:
            pass
        object.__setattr__(self, "_channels_cache", {})
        object.__setattr__(self, "_heroku_entity_cache", {})
        object.__setattr__(self, "_heroku_perms_cache", {})
        # Telethon clients expose api_id/api_hash as plain attributes; cache
        # them so ``__getattr__`` does not need to be involved as often.
        object.__setattr__(self, "api_id", getattr(client, "api_id", None))
        object.__setattr__(self, "api_hash", getattr(client, "api_hash", None))

    # -- proxy plumbing ---------------------------------------------------
    def __getattr__(self, name):
        try:
            return object.__getattribute__(self, name)
        except AttributeError:
            return getattr(object.__getattribute__(self, "_client"), name)

    def __setattr__(self, name, value):
        # Compatibility attributes live on the proxy.  Everything else is
        # forwarded to the wrapped client so that callers that mutate the
        # client (e.g. event handlers) observe the change in both places.
        if name in _SPECIAL_ATTRIBUTES or name.startswith("_heroku"):
            object.__setattr__(self, name, value)
            if name in _HOST_MIRRORED_ATTRIBUTES:
                self._mirror_to_host(name, value)
            return
        if name in _SHARED_ATTRIBUTES:
            object.__setattr__(self, name, value)
            try:
                setattr(object.__getattribute__(self, "_client"), name, value)
            except Exception:
                pass
            return
        try:
            underlying = object.__getattribute__(self, "_client")
        except AttributeError:
            object.__setattr__(self, name, value)
            return
        setattr(underlying, name, value)
        object.__setattr__(self, name, value)

    def __call__(self, *args, **kwargs):
        return self._client(*args, **kwargs)

    def __bool__(self):
        return bool(self._client)

    def __repr__(self):
        return f"<HerokuClient proxy for {self._client!r}>"

    # -- helpers ----------------------------------------------------------
    def _mirror_to_host(self, name: str, value) -> None:
        """Copy a Heroku runtime attribute onto the wrapped host client."""
        try:
            underlying = object.__getattribute__(self, "_client")
            originals = object.__getattribute__(self, "_host_mirrored_originals")
        except AttributeError:
            return
        if name not in originals:
            originals[name] = getattr(underlying, name, _MISSING)
        try:
            setattr(underlying, name, value)
        except Exception:
            logger.debug("Could not mirror %s to host client", name, exc_info=True)

    def attach_host_runtime(self) -> None:
        """Expose the Heroku runtime on the host client.

        Real Telethon messages reference the host client via ``message.client``,
        so Heroku modules that go through ``utils.answer``/``utils.get_args``
        must find ``loader``, ``inline``, ``tg_id`` and friends there.
        """
        for name in _HOST_MIRRORED_ATTRIBUTES:
            try:
                value = object.__getattribute__(self, name)
            except AttributeError:
                continue
            self._mirror_to_host(name, value)

    def restore_host_state(self) -> None:
        """Restore host-client settings that were changed for Heroku modules."""
        try:
            setattr(self._client, "parse_mode", self._host_parse_mode)
        except Exception:
            logger.debug("Could not restore host parse_mode", exc_info=True)
        object.__setattr__(self, "parse_mode", self._host_parse_mode)

        try:
            underlying = object.__getattribute__(self, "_client")
            originals = object.__getattribute__(self, "_host_mirrored_originals")
        except AttributeError:
            return

        for name, original in list(originals.items()):
            try:
                if original is _MISSING:
                    delattr(underlying, name)
                else:
                    setattr(underlying, name, original)
            except Exception:
                logger.debug(
                    "Could not restore host attribute %s", name, exc_info=True
                )
        originals.clear()

    async def get_me(self, *args, **kwargs):
        me = await self._client.get_me(*args, **kwargs)
        if me is not None:
            object.__setattr__(self, "me", me)
            object.__setattr__(self, "heroku_me", me)
            object.__setattr__(self, "hikka_me", me)
            if not self.tg_id:
                object.__setattr__(self, "tg_id", me.id)
                object.__setattr__(self, "_tg_id", me.id)
        return me

    async def get_entity(self, *args, exp=None, **kwargs):
        """Resolve an entity, accepting Heroku's ``exp`` cache argument.

        Heroku modules pass ``exp=0`` to bypass their entity cache.  TeleSender's
        Telethon client has no such parameter, so drop it before delegating.
        """
        return await self._client.get_entity(*args, **kwargs)

    async def force_get_entity(self, *args, exp=None, **kwargs):
        """Resolve an entity, falling back to an input entity when needed."""
        try:
            return await self._client.get_entity(*args, **kwargs)
        except Exception:
            input_entity = await self._client.get_input_entity(*args, **kwargs)
            return await self._client.get_entity(input_entity)

    async def get_perms_cached(self, entity, user=None, *args, **kwargs):
        key = (getattr(entity, "id", entity), getattr(user, "id", user))
        cached = self._heroku_perms_cache.get(key)
        if cached and cached.get("exp", 0) > time.time():
            return cached["perms"]
        perms = await self._client.get_permissions(entity, user, *args, **kwargs)
        self._heroku_perms_cache[key] = {"perms": perms, "exp": time.time() + 60}
        return perms

    async def send_rich_message(
        self,
        entity,
        html: str | None = None,
        *,
        markdown: str | None = None,
        rich_message=None,
        reply_to: int | None = None,
        top_msg_id: int | None = None,
        buttons=None,
        silent: bool | None = None,
        rtl: bool | None = None,
        noautolink: bool | None = None,
        **kwargs,
    ):
        from telethon.tl import functions, types
        from telethon.tl.types import InputReplyToMessage

        input_entity = await self._client.get_input_entity(entity)
        rich_input = self._rich_input(html, markdown, rich_message, rtl=rtl, noautolink=noautolink)
        request = functions.messages.SendMessageRequest(
            peer=input_entity,
            message=self._rich_fallback_text(html, markdown, rich_message),
            no_webpage=True,
            silent=silent,
            reply_to=(
                InputReplyToMessage(reply_to_msg_id=reply_to, top_msg_id=top_msg_id)
                if reply_to is not None
                else None
            ),
            reply_markup=self._client.build_reply_markup(buttons),
            rich_message=rich_input,
        )
        return self._client._get_response_message(
            request, await self._client(request), input_entity
        )

    async def edit_rich_message(
        self,
        entity,
        message,
        html: str | None = None,
        *,
        markdown: str | None = None,
        rich_message=None,
        buttons=None,
        rtl: bool | None = None,
        noautolink: bool | None = None,
        **kwargs,
    ):
        from telethon import utils as tl_utils
        from telethon.tl import functions, types

        input_entity = await self._client.get_input_entity(entity)
        rich_input = self._rich_input(html, markdown, rich_message, rtl=rtl, noautolink=noautolink)
        request = functions.messages.EditMessageRequest(
            peer=input_entity,
            id=tl_utils.get_message_id(message),
            no_webpage=True,
            reply_markup=self._client.build_reply_markup(buttons),
            rich_message=rich_input,
        )
        return self._client._get_response_message(
            request, await self._client(request), input_entity
        )

    @staticmethod
    def _rich_input(html=None, markdown=None, rich_message=None, *, rtl=None, noautolink=None):
        from telethon.tl.types import (
            InputRichMessageHTML,
            InputRichMessageMarkdown,
        )

        from .._internal import normalize_rich_html

        if rich_message is not None:
            return rich_message
        if html is not None:
            return InputRichMessageHTML(
                html=normalize_rich_html(html), rtl=rtl, noautolink=noautolink
            )
        if markdown is not None:
            return InputRichMessageMarkdown(
                markdown=markdown, rtl=rtl, noautolink=noautolink
            )
        raise ValueError("One of html, markdown or rich_message is required")

    @staticmethod
    def _rich_fallback_text(html=None, markdown=None, rich_message=None):
        from telethon.extensions import html as html_parser

        if html:
            text, _ = html_parser.parse(html)
            return text or " "
        if markdown:
            return str(markdown) or " "
        if rich_message is not None:
            rich_html = getattr(rich_message, "html", None)
            if rich_html:
                text, _ = html_parser.parse(rich_html)
                return text or " "
            rich_markdown = getattr(rich_message, "markdown", None)
            if rich_markdown:
                return str(rich_markdown)
        return " "
