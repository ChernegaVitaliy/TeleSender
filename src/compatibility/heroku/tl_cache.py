"""Compatibility alias for Heroku's ``heroku.tl_cache`` module."""

from .telegram.adapter import CustomTelegramClient

__all__ = ["CustomTelegramClient"]
