#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stop specific task command."""

from src.commands.base_command import BaseCommand
from src.services.translator import lang


class StopTaskCommand(BaseCommand):
    """Stops a specific background task by ID."""

    names = ("stop_task",)

    async def execute(self, event) -> None:
        parts = event.raw_text.split()
        if len(parts) != 2:
            await self._respond(event, ".stop_task <ID>")
            return
        try:
            tid = int(parts[1])
            if self.task_service:
                await self.task_service.stop_task(tid)
            elif hasattr(self.bot, "stop_task"):
                await self.bot.stop_task(tid)

            await self._respond(event,
                lang.get("commands.stop_task", "Ⅱ Task #{tid} stopped").format(tid=tid)
            )
        except Exception:
            await self._respond(event, lang.get("messages.wrong_format", "Invalid format"))
