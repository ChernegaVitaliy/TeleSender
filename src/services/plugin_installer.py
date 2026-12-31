#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""The single place where a plugin is fetched and put into the plugins folder."""

import json
import os
import re
import shutil
import subprocess
import tempfile
from typing import NamedTuple

from src.services.translator import lang

PLUGIN_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_IGNORE = shutil.ignore_patterns(".github", "__pycache__", "*.pyc")


class InstalledPlugin(NamedTuple):
    name: str
    version: str
    from_subdirectory: bool


def _check_name(name: str) -> str:
    if not PLUGIN_NAME_RE.fullmatch(name):
        raise ValueError(lang.get(
            "web.errors.invalid_plugin_name",
            "Invalid plugin name. Use only letters, digits, _ and -",
        ))
    return name


def _read_manifest(folder: str) -> dict:
    with open(os.path.join(folder, "manifest.json"), "r", encoding="utf-8") as f:
        return json.load(f)


def _clone(source: str, repo_dir: str) -> None:
    # Imported here: plugin_service imports this module.
    from src.services.plugin_service import PluginService

    git_bin = shutil.which("git")
    if not git_bin:
        raise RuntimeError(lang.get("messages.plugins_git_not_found", "Git is not installed"))

    network_args, network_env = PluginService._git_network_args(source)
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ALLOW_PROTOCOL"] = "https:http:ssh"
    if network_env.get("GIT_SSH_COMMAND"):
        env["GIT_SSH_COMMAND"] = str(network_env["GIT_SSH_COMMAND"])

    result = subprocess.run(
        [git_bin, "-c", "http.followRedirects=false", *network_args, "clone",
         "--depth", "1", "--single-branch", "--", source, repo_dir],
        capture_output=True, text=True, timeout=120, env=env,
    )
    if result.returncode != 0:
        error = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(error or f"git clone failed ({result.returncode})")


def _place(src: str, plugins_dir: str, name: str, overwrite: bool) -> None:
    """Copies ``src`` to ``plugins_dir/name``.

    The new files are copied aside first, so a failed copy never destroys the
    plugin that is already installed.
    """
    target = os.path.join(plugins_dir, name)
    if os.path.exists(target) and not overwrite:
        raise FileExistsError(name)

    with tempfile.TemporaryDirectory(prefix=".install-", dir=plugins_dir) as staging:
        new = os.path.join(staging, "new")
        shutil.copytree(src, new, ignore=_IGNORE)
        old = os.path.join(staging, "old")
        if os.path.exists(target):
            os.replace(target, old)
        try:
            os.replace(new, target)
        except OSError:
            if os.path.exists(old):
                os.replace(old, target)
            raise


def install_from_source(source: str, plugins_dir: str, *, overwrite: bool) -> InstalledPlugin:
    """Installs a plugin from a Git URL or a local folder (blocking)."""
    from src.services.plugin_service import validate_plugin_source

    source = validate_plugin_source(source)
    os.makedirs(plugins_dir, exist_ok=True)

    if source.startswith(("http://", "https://", "git@")):
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_dir = os.path.join(tmpdir, "repo")
            _clone(source, repo_dir)
            for root, _dirs, files in os.walk(repo_dir):
                if "manifest.json" in files and "plugin.py" in files:
                    break
            else:
                raise ValueError(lang.get(
                    "messages.plugins_manifest_missing",
                    "manifest.json or plugin.py not found in repository",
                ))
            manifest = _read_manifest(root)
            fallback = os.path.basename(source.rstrip("/"))
            name = _check_name(str(manifest.get("name") or fallback).replace(".git", ""))
            _place(root, plugins_dir, name, overwrite)
            nested = os.path.abspath(root) != os.path.abspath(repo_dir)
            return InstalledPlugin(name, manifest.get("version", "?"), nested)

    if os.path.isdir(source):
        name = _check_name(os.path.basename(os.path.abspath(source)))
        _place(source, plugins_dir, name, overwrite)
        try:
            version = _read_manifest(os.path.join(plugins_dir, name)).get("version", "?")
        except Exception:
            version = "?"
        return InstalledPlugin(name, version, False)

    raise ValueError(lang.get("messages.plugins_invalid_source", "Invalid path or URL"))
