#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Base class for Telegram bot commands."""

from src.interfaces.command_interface import CommandInterface


class BaseCommand(CommandInterface):
    """Base command providing common access to bot services."""

    #: Command words without the dot; the first one is the main name.
    names: tuple = ()

    def __init__(self, bot):
        self.bot = bot
        self.client = bot.client
        self.db = bot.db
        self.task_service = getattr(bot, "task_service", None)
        self.scheduler = getattr(bot, "scheduler_service", None)

    async def _respond(self, event, text: str):
        """Edit the message if outgoing (event.out), otherwise reply.

        ``parse_mode`` is passed explicitly because the Heroku compatibility
        layer switches the shared Telethon client to HTML parsing globally.
        Native TeleSender commands use Markdown, so relying on the client's
        default would render ``**bold**`` literally.
        """
        if getattr(event, "out", False):
            await event.edit(text, parse_mode="md")
        else:
            await event.reply(text, parse_mode="md")
