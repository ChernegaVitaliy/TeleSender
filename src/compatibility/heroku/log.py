"""Lightweight compatibility implementation of ``heroku.log``.

The upstream module wires Heroku's Telegram log handler and traceback
formatting.  Inside TeleSender the host already owns logging, so this module
only provides the pieces external Heroku modules import (most commonly
:class:`HerokuException`).
"""

from __future__ import annotations

import logging
import traceback

logger = logging.getLogger(__name__)


def _escape(text: str) -> str:
    from .utils import escape_html

    try:
        return escape_html(str(text))
    except Exception:  # pragma: no cover - defensive
        return str(text)


def override_text(exception: Exception) -> str | None:
    """Return a human-friendly description for known exception types."""
    name = type(exception).__name__
    if name in {"TimeoutError", "ServerError"}:
        return "✈️ <b>Telegram or the network is currently unavailable.</b>"
    if name == "FloodWaitError":
        seconds = getattr(exception, "seconds", 0)
        return f"✋ <b>Floodwait: retry in {seconds} seconds</b>"
    return None


class HerokuException:
    """Formatted traceback container used by eval-like modules."""

    def __init__(self, message: str, full_stack: str, sysinfo=None):
        self.message = message
        self.full_stack = full_stack
        self.sysinfo = sysinfo
        self.debug_url = None

    @classmethod
    def from_exc_info(
        cls,
        exc_type,
        exc_value: Exception,
        tb,
        stack=None,
        comment=None,
    ) -> "HerokuException":
        full = "".join(traceback.format_exception(exc_type, exc_value, tb))
        description = override_text(exc_value) or (
            f"❓ <b>Error:</b> <code>{_escape(exc_value)}</code>"
        )
        if comment:
            description += f"\n💭 <b>Message:</b> <code>{_escape(comment)}</code>"
        return cls(message=description, full_stack=_escape(full), sysinfo=(exc_type, exc_value, tb))


class TelegramLogsHandler(logging.Handler):
    """No-op stand-in for Heroku's Telegram logging handler."""

    def __init__(self, targets=None, capacity: int = 100):
        super().__init__(0)
        self.targets = targets or []
        self.capacity = capacity
        self.buffer: list[str] = []
        self.handledbuffer: list[str] = []

    def install_tg_log(self, mod) -> None:  # noqa: D401 - compat API
        """Attach the handler to a module (no-op in TeleSender)."""
        return None

    def dump(self) -> list[str]:
        return self.handledbuffer + self.buffer

    def dumps(self, lvl: int = 0, client_id=None, mods=None) -> list[str]:
        return list(self.buffer)
