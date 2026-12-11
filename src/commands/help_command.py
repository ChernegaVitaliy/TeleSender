#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Help command."""

from src.commands.base_command import BaseCommand
from src.services.translator import lang


class HelpCommand(BaseCommand):
    """Replies with available bot commands guide."""

    async def execute(self, event) -> None:
        help_text = lang.get(
            "commands.help",
            "**AVAILABLE COMMANDS:**\n\n"
            ".id - Chat ID\n"
            ".id @username - User ID\n"
            ".id (as a reply) - User info\n"
            ".apibid - API ID\n"
            ".tasks - Task list\n"
            ".stats - Statistics\n"
            ".start_task <ID> - Start task\n"
            ".stop_task <ID> - Stop task\n"
            ".stop - Stop all tasks\n"
            ".plugins - Loaded plugins\n"
            ".clone <url> - Clone plugin\n"
            ".update [name] - Update plugin(s)\n"
            ".add - Add task\n"
            ".edit <ID> - Edit task\n"
            ".help - Help manual",
        )

        heroku_help = lang.get(
            "commands.help_heroku",
            "**HEROKU MODULES:**\n\n"
            ".dlmod <url|reply> [-n name] - Download and load a Heroku module\n"
            ".dlm <url|reply> - Alias for .dlmod\n"
            ".loadmod <name> - Load an installed module\n"
            ".lm <name> - Alias for .loadmod\n"
            ".unloadmod <name> - Unload a module\n"
            ".ulm <name> - Alias for .unloadmod\n"
            ".addrepo <url> - Register a module repository\n"
            ".delrepo <url> - Remove a module repository",
        )
        if heroku_help:
            help_text = f"{help_text}\n\n{heroku_help}"

        await self._respond(event, help_text)
