# ©️ Codrago, 2024-2030
# This file is a part of Heroku Userbot
# 🌐 https://github.com/Heroku-userbot/Heroku
# You can redistribute it and/or modify it under the terms of the GNU AGPLv3
# 🔑 https://www.gnu.org/licenses/agpl-3.0.html

import contextlib
import logging
import os
import shutil
import sys
import time
from datetime import timedelta

import telethon

parser = telethon.utils.sanitize_parse_mode("html")
logger = logging.getLogger(__name__)

IS_DOCKER = "DOCKER" in os.environ
IS_HIKKAHOST = "HIKKAHOST" in os.environ
IS_MACOS = "com.apple" in os.environ.get("PATH", "")
IS_USERLAND = "userland" in os.environ.get("USER", "")
IS_WSL = False
IS_WINDOWS = False
with contextlib.suppress(Exception):
    from platform import uname

    if "microsoft-standard" in uname().release:
        IS_WSL = True
    elif uname().system == "Windows":
        IS_WINDOWS = True


def get_named_platform() -> str:
    """
    Returns formatted platform name
    :return: Platform name
    """

    with contextlib.suppress(Exception):
        if os.path.isfile("/proc/device-tree/model"):
            with open("/proc/device-tree/model") as f:
                model = f.read().strip()
                if any(board in model for board in ("Orange", "Raspberry")):
                    return model

    match True:

        case _ if IS_WSL:
            return "WSL"

        case _ if IS_WINDOWS:
            return "Windows"

        case _ if IS_MACOS:
            return "MacOS"

        case _ if IS_USERLAND:
            return "UserLand"

        case _ if IS_HIKKAHOST:
            return "HikkaHost"

        case _ if IS_DOCKER:
            return "Docker"

        case _:
            return "VDS"


def get_named_platform_emoji() -> str:
    """
    Returns emoji for current platform
    """

    with contextlib.suppress(Exception):
        if os.path.isfile("/proc/device-tree/model"):
            with open("/proc/device-tree/model") as f:
                model = f.read()
                if "Orange" in model:
                    return "🍊 "

                if "Raspberry" in model:
                    return "🍇 "
                else:
                    return "?"

    match True:

        case _ if IS_WSL:
            return "🍀 "

        case _ if IS_WINDOWS:
            return "💻 "

        case _ if IS_MACOS:
            return "🍏 "

        case _ if IS_USERLAND:
            return "🐧 "

        case _ if IS_HIKKAHOST:
            return "🌼 "

        case _ if IS_DOCKER:
            return "🐳 "

        case _:
            return "💎 "


def get_platform_emoji() -> str:
    """
    Returns custom emoji for current platform
    :return: Emoji entity in string
    """

    # TeleSender branding (premium emoji). Kept as a single emoji to avoid
    # invalid/Heroku-specific document IDs in inline/rich contexts.
    return '<tg-emoji emoji-id="5271889106765393957">📨</tg-emoji>'


def uptime() -> int:
    """
    Returns userbot uptime in seconds
    """
    current_uptime = round(time.perf_counter() - init_ts)
    return current_uptime


def formatted_uptime() -> str:
    """
    Returns formatted uptime including days if applicable.
    :return: Formatted uptime
    """
    total_seconds = uptime()
    days, remainder = divmod(total_seconds, 86400)
    time_formatted = str(timedelta(seconds=remainder))
    if days > 0:
        return f"{days} day(s), {time_formatted}"
    return time_formatted


def _read_proc_rss_bytes(pid: int) -> int:
    # /proc/<pid>/statm: size resident shared ... in pages
    try:
        with open(f"/proc/{pid}/statm", "r", encoding="utf-8") as f:
            parts = f.read().split()
        if len(parts) >= 2:
            return int(parts[1]) * os.sysconf("SC_PAGE_SIZE")
    except Exception:
        pass
    try:
        with open(f"/proc/{pid}/status", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except Exception:
        pass
    return 0


def _proc_children(pid: int) -> list[int]:
    children = []
    try:
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/stat", "r", encoding="utf-8") as f:
                    stat = f.read()
                # comm may contain spaces/parens; ppid is field 4 after ") "
                rparen = stat.rfind(") ")
                if rparen == -1:
                    continue
                rest = stat[rparen + 2 :].split()
                ppid = int(rest[1])
            except Exception:
                continue
            if ppid == pid:
                children.append(int(name))
    except Exception:
        pass
    return children


def _process_tree_pids(root_pid: int) -> list[int]:
    seen = set()
    stack = [root_pid]
    result = []
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        result.append(pid)
        stack.extend(_proc_children(pid))
    return result


def get_ram_usage() -> float:
    """Returns current process tree memory usage in MB"""
    try:
        total = 0
        for pid in _process_tree_pids(os.getpid()):
            total += _read_proc_rss_bytes(pid)
        if total:
            return round(total / (1024 * 1024), 1)
    except Exception:
        pass
    # Fallback for non-/proc platforms
    try:
        import resource

        rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux reports KB, macOS reports bytes
        if sys.platform == "darwin":
            return round(rss_kb / (1024 * 1024), 1)
        return round(rss_kb / 1024, 1)
    except Exception:
        return 0


def _read_proc_meminfo() -> dict[str, int]:
    """Read /proc/meminfo values in kB."""
    info = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                key, _, rest = line.partition(":")
                parts = rest.split()
                if parts and parts[0].isdigit():
                    info[key.strip()] = int(parts[0])
    except Exception:
        pass
    return info


def get_ram_usage_system() -> dict:
    """
    Get system-wide RAM usage information
    :return: Dictionary with used, total in MB and percent
    """
    mem = _read_proc_meminfo()
    total = mem.get("MemTotal")
    available = mem.get("MemAvailable")
    if total:
        if available is None:
            available = mem.get("MemFree", 0) + mem.get("Buffers", 0) + mem.get("Cached", 0)
        used = max(total - available, 0)
        return {
            "percent": round(used * 100.0 / total, 1),
            "used": round(used / 1024),
            "total": round(total / 1024),
        }
    return {"error": "Failed to get RAM usage"}


def get_swap_usage() -> dict:
    """
    Get swap usage information
    :return: Dictionary with used, total in MB and percent, or error string
    """
    mem = _read_proc_meminfo()
    total = mem.get("SwapTotal")
    free = mem.get("SwapFree")
    if total is None or free is None:
        return {"error": "Failed to get swap usage"}
    if total == 0:
        return {"error": "Swap is not configured on this system"}
    used = total - free
    return {
        "percent": round(used * 100.0 / total, 1),
        "used": round(used / 1024),
        "total": round(total / 1024),
    }


def _read_proc_cpu_total() -> tuple[int, int] | None:
    try:
        with open("/proc/stat", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("cpu "):
                    parts = [int(x) for x in line.split()[1:]]
                    idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
                    total = sum(parts)
                    return total, idle
    except Exception:
        pass
    return None


_last_cpu_sample = _read_proc_cpu_total()
_last_cpu_sample_ts = time.monotonic()


def get_cpu_usage():
    """
    Get CPU usage percentage using /proc/stat deltas.
    """
    global _last_cpu_sample, _last_cpu_sample_ts
    cur = _read_proc_cpu_total()
    if cur is None:
        return "N/A"
    prev = _last_cpu_sample
    _last_cpu_sample = cur
    _last_cpu_sample_ts = time.monotonic()
    if prev is None:
        return "0.00"
    total_delta = cur[0] - prev[0]
    idle_delta = cur[1] - prev[1]
    if total_delta <= 0:
        return "0.00"
    usage = (total_delta - idle_delta) * 100.0 / total_delta
    if usage < 0:
        usage = 0.0
    return f"{usage:.2f}"


init_ts = time.perf_counter()

get_platform_name = get_named_platform


def get_ip_address() -> str:
    """
    Get the public IP address
    :return: IP address string
    """
    try:
        import requests

        response = requests.get("https://api.ipify.org?format=json", timeout=5)
        return response.json()["ip"]
    except Exception:
        return "Unknown"


def get_disk_usage() -> dict:
    """
    Get disk usage information
    :return: Dictionary with total, used, free in GB
    """
    try:
        disk = shutil.disk_usage("/")
        return {
            "total": round(disk.total / (1024**3), 2),
            "used": round(disk.used / (1024**3), 2),
            "free": round(disk.free / (1024**3), 2),
            "percent": round(disk.used * 100.0 / disk.total, 1) if disk.total else 0,
        }
    except Exception:
        return {"total": 0, "used": 0, "free": 0, "percent": 0}
