"""Minimal ``heroku.main`` shim used by the compatibility layer.

Heroku's real ``main`` module is the process entry point (client login,
argument parsing, ...).  TeleSender already owns the Telegram client, so we
only expose the handful of attributes that the loader/types/database/inline
subsystems read from ``main``.
"""

from __future__ import annotations

import os
from pathlib import Path

from .version import __version__, branch

# Namespace used for database keys. Keeping the historical value means data
# written by Heroku-compatible modules keeps working unchanged.
NAMESPACE = "heroku.main"

# Filled in by ``HerokuCompatibility`` before the database is initialised.
# Defaults keep the package usable standalone (e.g. inside tests).
BASE_PATH = Path(os.environ.get("HEROKU_BASE_PATH", "data"))
SESSIONS_DIR = os.environ.get("HEROKU_SESSIONS_DIR", str(BASE_PATH / "sessions"))

LATIN_MOCK = (
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
)

# Optional configuration overrides (redis_uri and friends). TeleSender does
# not use this, but Heroku code reads it through ``get_config_key``.
CONFIG: dict[str, object] = {}


def get_config_key(key: str, default=None):
    """Return a compatibility config value, falling back to the environment."""
    if key in CONFIG:
        return CONFIG[key]
    return os.environ.get(key, default)


def set_base_path(path) -> Path:
    """Configure the directory for ``config-{tg_id}.json`` and sessions."""
    global BASE_PATH, SESSIONS_DIR
    BASE_PATH = Path(path).expanduser().resolve()
    BASE_PATH.mkdir(parents=True, exist_ok=True)
    SESSIONS_DIR = str(BASE_PATH / "sessions")
    Path(SESSIONS_DIR).mkdir(parents=True, exist_ok=True)
    return BASE_PATH


# Imported as ``heroku.main`` by the public loader; normalise ``__name__`` so
# database namespaces are stable even when the package is imported through
# ``src.compatibility.heroku``.
__name__ = NAMESPACE
