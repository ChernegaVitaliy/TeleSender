# ©️ Codrago, 2024-2030
# This file is a part of Heroku Userbot
# 🌐 https://github.com/Heroku-userbot/Heroku
# You can redistribute it and/or modify it under the terms of the GNU AGPLv3
# 🔑 https://www.gnu.org/licenses/agpl-3.0.html

import logging
import socket

logger = logging.getLogger(__name__)


def get_hostname() -> str:
    """
    Get the hostname of the machine
    :return: Hostname
    """
    try:
        return socket.gethostname()
    except Exception:
        return "Unknown"


def resolve_domain(domain: str) -> str:
    """
    Resolve domain to IP address
    :param domain: Domain name
    :return: IP address or error message
    """
    try:
        return socket.gethostbyname(domain)
    except socket.gaierror:
        return "Unable to resolve"


def is_port_open(host: str, port: int) -> bool:
    """
    Check if a port is open on a host
    :param host: Hostname or IP
    :param port: Port number
    :return: True if open, False otherwise
    """
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(1)
        result = sock.connect_ex((host, port))
        sock.close()
        return result == 0
    except Exception:
        return False


def get_network_interfaces() -> dict[str, str]:
    """
    Get network interfaces and their IP addresses (stdlib /proc, no psutil).
    :return: Dictionary of interface: IP
    """
    import fcntl
    import struct

    interfaces: dict[str, str] = {}
    try:
        with open("/proc/net/dev", "r", encoding="utf-8") as f:
            names = [
                line.split(":", 1)[0].strip()
                for line in f.readlines()[2:]
                if ":" in line
            ]
    except Exception:
        return {}

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for name in names:
            try:
                packed = fcntl.ioctl(
                    sock.fileno(),
                    0x8915,  # SIOCGIFADDR
                    struct.pack("256s", name.encode("utf-8")[:15]),
                )
                interfaces[name] = socket.inet_ntoa(packed[20:24])
            except Exception:
                continue
    finally:
        sock.close()
    return interfaces
