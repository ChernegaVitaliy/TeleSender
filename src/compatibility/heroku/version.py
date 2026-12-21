"""Represents current userbot version"""

# ©️ Dan Gazizullin, 2021-2023
# This file is a part of Hikka Userbot
# 🌐 https://github.com/hikariatama/Hikka
# You can redistribute it and/or modify it under the terms of the GNU AGPLv3
# 🔑 https://www.gnu.org/licenses/agpl-3.0.html

# ©️ Codrago, 2024-2030
# This file is a part of Heroku Userbot
# 🌐 https://github.com/Heroku-userbot/Heroku
# You can redistribute it and/or modify it under the terms of the GNU AGPLv3
# 🔑 https://www.gnu.org/licenses/agpl-3.0.html

from __future__ import annotations

import os
import re
from pathlib import Path


def _read_pyproject_version() -> tuple[int, ...] | None:
    # /root/TeleSender/src/compatibility/heroku/version.py -> repo root
    root = Path(__file__).resolve().parents[3]
    pyproject = root / "pyproject.toml"
    try:
        raw = pyproject.read_text(encoding="utf-8")
    except Exception:
        return None

    # Avoid extra deps; pyproject version is a simple string.
    m = re.search(r'(?m)^version\s*=\s*"([^"]+)"\s*$', raw)
    if not m:
        return None
    parts = []
    for part in m.group(1).split("."):
        if part.isdigit():
            parts.append(int(part))
        else:
            # Keep numeric prefix for values like "1.0.1rc1"
            num = re.match(r"(\d+)", part)
            if num:
                parts.append(int(num.group(1)))
    return tuple(parts) if parts else None


__version__ = _read_pyproject_version() or (1, 0, 1)

NO_GIT = os.environ.get("HEROKU_NO_GIT") == "1"
if not NO_GIT:
    import git
else:
    git = None
from ._internal import (
    check_commit_ancestor,
    get_branch_name,
    reset_to_master,
    restart,
    restore_worktree,
)

if NO_GIT:
    branch = "master"
else:
    try:
        assert git is not None
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
        with git.Repo(path=root, search_parent_directories=True) as repo:
            branch = repo.active_branch.name
    except Exception:
        branch = "master"


async def check_branch(me_id: int, allowed_ids: list[int] | None, self):
    if NO_GIT or branch == "master":
        return
    if not allowed_ids:
        return
    if git is None:
        return
    repo_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

    try:
        with git.Repo(path=repo_path) as repo:
            if me_id in allowed_ids:
                return

            branch_name = get_branch_name(repo_path)
            is_ancestor = check_commit_ancestor(repo, branch_name)
            if is_ancestor is not False:
                return

            logger = __import__("logging").getLogger(__name__)
            logger.warning(
                "Forked branch %s detected from foreign source, rolling back",
                branch_name,
            )

            reset_to_master(repo)
            restore_worktree(repo)

            await self.inline.bot.send_message(
                self._client.tg_id,
                self.strings["wrong_branch"],
            )

            restart()
    except Exception:
        __import__("logging").getLogger(__name__).exception(
            "Cannot check branch name"
        )
