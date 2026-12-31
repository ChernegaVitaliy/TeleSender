#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Help command."""

from src.commands.base_command import BaseCommand
from src.services.translator import lang


class HelpCommand(BaseCommand):
    """Replies with available bot commands guide."""

    names = ("help",)

    async def execute(self, event) -> None:
        help_text = lang.get("commands.help", self._command_list())
        await self._respond(event, help_text)

    @staticmethod
    def _command_list() -> str:
        """Bare list of commands, used only if the translation is missing."""
        from src.commands import COMMAND_CLASSES

        return "\n".join(f".{cls.names[0]}" for cls in COMMAND_CLASSES)
