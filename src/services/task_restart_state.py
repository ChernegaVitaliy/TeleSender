#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Keep stopped tasks stopped across an explicit ``.restart`` only.

A running task that is stopped (via ``.stop``, ``.stop_task`` or the web UI)
keeps its ``is_active`` flag in the database — stop is a runtime action, not a
deactivation.  When ``.restart`` is issued we snapshot the IDs of active tasks
that are not currently running into a small one-shot file; the next startup
skips starting those tasks and deletes the file.  Normal restarts without that
snapshot (or after the next ``.restart``) behave as before.
"""

import json
import logging
import os
from pathlib import Path
from typing import Set

from src.config.config import config

logger = logging.getLogger(__name__)


def _state_path() -> Path:
    return Path(config.db_path).resolve().parent / "restart_stopped_tasks.json"


def snapshot_stopped_tasks(bot) -> None:
    """Record active-but-not-running task IDs right before a process restart."""
    if bot is None:
        return

    db = getattr(bot, "db", None)
    task_service = getattr(bot, "task_service", None)
    if db is None or task_service is None:
        return

    try:
        running = set(getattr(task_service, "running", {}) or {})
        active = {int(task[0]) for task in db.get_active()}
        stopped = sorted(active - running)

        path = _state_path()
        if not stopped:
            path.unlink(missing_ok=True)
            return

        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"stopped": stopped}), encoding="utf-8")
        os.replace(tmp, path)
        logger.info("Saved stopped tasks for restart: %s", stopped)
    except Exception:
        logger.exception("Failed to snapshot stopped tasks for restart")


def consume_stopped_tasks(bot) -> Set[int]:
    """Read and remove the one-shot stopped-tasks snapshot for this startup."""
    path = _state_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    except Exception:
        logger.exception("Failed to read stopped tasks state")
        return set()

    try:
        path.unlink()
    except OSError:
        pass

    try:
        data = json.loads(raw)
        return {int(tid) for tid in data.get("stopped", [])}
    except Exception:
        logger.exception("Invalid stopped tasks state")
        return set()
