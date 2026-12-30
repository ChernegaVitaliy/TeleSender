"""Basic TeleSender compatibility info module."""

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

import getpass
import platform as lib_platform
import re
import time

import herokutl
from herokutl.tl.types import Message
from herokutl.utils import get_display_name

from .. import loader, utils, version


@loader.tds
class TeleSenderInfoMod(loader.Module):
    """Show userbot info"""

    strings = {
        "name": "TeleSenderInfo",
        "_cmd_doc_heroku": "Get TeleSender version",
        "_cmd_doc_info": "Send userbot info",
        "_cmd_doc_ubinfo": "Send info aka 'What is TeleSender?'",
    }
    strings_ru = {
        "_cmd_doc_heroku": "Информация о TeleSender",
        "_cmd_doc_info": "Отправить информацию о юзерботе",
        "_cmd_doc_ubinfo": "Отправить информацию о юзерботе (What is TeleSender?)",
    }
    strings_uk = {
        "_cmd_doc_heroku": "Інформація про TeleSender",
        "_cmd_doc_info": "Надіслати інформацію про юзербота",
        "_cmd_doc_ubinfo": "Надіслати інформацію про юзербота (What is TeleSender?)",
    }

    def _get_os_name(self):
        try:
            with open("/etc/os-release") as f:
                for line in f:
                    if line.startswith("PRETTY_NAME"):
                        return line.split("=", 1)[1].strip().strip('"')
        except Exception:
            pass
        return self.strings.get("non_detectable", "N/A")

    def _get_ram_usage(self):
        try:
            import psutil

            process = psutil.Process()
            memory = process.memory_info().rss
            for child in process.children(recursive=True):
                try:
                    memory += child.memory_info().rss
                except psutil.NoSuchProcess:
                    pass
            return f"{memory / 1024 / 1024:.2f} MB"
        except Exception:
            ram = utils.get_ram_usage()
            if ram:
                return f"{ram} MB"
            return "N/A"

    def _get_cpu_usage(self) -> str:
        value = utils.get_cpu_usage()
        if value is None or value == "":
            return "N/A"
        return str(value)

    def _get_cpu_info(self) -> str:
        try:
            import psutil

            return (
                f"{psutil.cpu_count(logical=False)} ({psutil.cpu_count()}) core(-s); "
                f"{psutil.cpu_percent()}% total"
            )
        except Exception:
            return "N/A"

    def _get_update_status(self):
        try:
            if utils.is_up_to_date():
                return self.strings["up-to-date"]
            return self.strings["update_required"].format(prefix=self.get_prefix())
        except Exception:
            return ""

    def _get_platform_emoji(self):
        platform_emoji = utils.get_named_platform_emoji()
        for emoji, icon in [
            ("🍊", '<tg-emoji emoji-id="5449599833973203438">🧡</tg-emoji>'),
            ("🍇", '<tg-emoji emoji-id="5449468596952507859">💜</tg-emoji>'),
            ("😶‍🌫️", '<tg-emoji emoji-id="5370547013815376328">😶‍🌫️</tg-emoji>'),
            ("❓", '<tg-emoji emoji-id="5407025283456835913">📱</tg-emoji>'),
            ("🍀", '<tg-emoji emoji-id="5395325195542078574">🍀</tg-emoji>'),
            ("🦾", '<tg-emoji emoji-id="5386766919154016047">🦾</tg-emoji>'),
            ("🚂", '<tg-emoji emoji-id="5359595190807962128">🚂</tg-emoji>'),
            ("🐳", '<tg-emoji emoji-id="5431815452437257407">🐳</tg-emoji>'),
            ("🕶", '<tg-emoji emoji-id="5407025283456835913">📱</tg-emoji>'),
            ("🐈‍⬛", '<tg-emoji emoji-id="6334750507294262724">🐈‍⬛</tg-emoji>'),
            ("✌️", '<tg-emoji emoji-id="5469986291380657759">✌️</tg-emoji>'),
            ("💎", '<tg-emoji emoji-id="5471952986970267163">💎</tg-emoji>'),
            ("🛡", '<tg-emoji emoji-id="5282731554135615450">🌩</tg-emoji>'),
            ("🌼", '<tg-emoji emoji-id="5224219153077914783">❤️</tg-emoji>'),
            ("🎡", '<tg-emoji emoji-id="5226711870492126219">🎡</tg-emoji>'),
            ("🐧", '<tg-emoji emoji-id="5361541227604878624">🐧</tg-emoji>'),
            ("🧃", '<tg-emoji emoji-id="5422884965593397853">🧃</tg-emoji>'),
            ("🦅", '<tg-emoji emoji-id="5427286516797831670">🦅</tg-emoji>'),
            ("💻", '<tg-emoji emoji-id="5469825590884310445">💻</tg-emoji>'),
            ("🍏", '<tg-emoji emoji-id="5372908412604525258">🍏</tg-emoji>'),
        ]:
            platform_emoji = platform_emoji.replace(emoji, icon)
        return platform_emoji

    def _format_custom_message(self, template, data):
        def replace(match):
            name = match.group(1)
            if name in data:
                return str(data[name])
            try:
                missing = self.strings["missing_placeholder"]
            except Exception:
                missing = "Missing {placeholder}"
            return missing.format(
                placeholder=utils.escape_html(match.group(0)),
                prefix=utils.escape_html(self.get_prefix()),
            )

        return re.sub(r"{(\w+)}", replace, template)

    def _get_placeholder_providers(self):
        return {
            "banner_url": lambda: (
                "https://raw.githubusercontent.com/ChernegaVitaliy/TeleSender/main/assets/logo.png"
            ),
            "me": lambda: (
                '<b><a href="tg://user?id={}">{}</a></b>'.format(
                    getattr(getattr(self, "client", None), "heroku_me", None).id,
                    utils.escape_html(get_display_name(self.client.heroku_me)),
                ).replace("{", "").replace("}", "")
                if getattr(getattr(self, "client", None), "heroku_me", None)
                else "<b>N/A</b>"
            ),
            "version": lambda: f'<i>{".".join(map(str, version.__version__))}</i>',
            "build": utils.get_commit_url,
            "prefix": lambda: f"«<code>{utils.escape_html(self.get_prefix())}</code>»",
            "platform": utils.get_named_platform,
            "platform_emoji": self._get_platform_emoji,
            "upd": self._get_update_status,
            "python_ver": lib_platform.python_version,
            "uptime": utils.formatted_uptime,
            "cpu_usage": self._get_cpu_usage,
            "ram_usage": self._get_ram_usage,
            "branch": lambda: version.branch,
            "hostname": lib_platform.node,
            "user": getpass.getuser,
            "os": self._get_os_name,
            "kernel": lib_platform.release,
            "htl_ver": lambda: herokutl.__version__,
            "htl_layer": lambda: getattr(getattr(getattr(herokutl, "tl", None), "alltlobjects", None), "LAYER", "?"),
            "git_status": utils.get_git_status,
            "cpu": self._get_cpu_info,
            "ping": lambda: "N/A",
        }

    async def _render_info(self, start: float) -> str:
        try:
            template = self.strings["info_message"]
        except Exception:
            template = ""
        if not template:
            template = self._default_message()
        required = set(re.findall(r"{(\w+)}", template))
        providers = self._get_placeholder_providers()
        data = utils.LazyPlaceholderData(providers)
        for name in required & providers.keys():
            data[name]
        if start:
            data["ping"] = str(round((time.perf_counter() - start) * 1000, 3))
        rendered = self._format_custom_message(template, data)
        if rendered.startswith("{}"):
            rendered = rendered[2:].lstrip("\n")
        return rendered

    def _default_message(self) -> str:
        brand_emoji = '<tg-emoji emoji-id="5271889106765393957">📨</tg-emoji>'
        return (
            f"{brand_emoji} <b>TeleSender</b> {{version}} <i>{{build}}</i>\n\n"
            f"<tg-emoji emoji-id=5289608677244811430>📁</tg-emoji> <b>Telegram TL:</b> "
            f"<i>{{htl_ver}} #{{htl_layer}}</i>\n"
            f"<tg-emoji emoji-id=5228879218363872764>⌨</tg-emoji> <b>Prefix:</b> {{prefix}}\n"
            f"<tg-emoji emoji-id=5843799474362652262>🔄</tg-emoji> <b>Uptime:</b> {{uptime}}\n"
            f"<tg-emoji emoji-id=5879770735999717115>👤</tg-emoji> <b>Branch:</b> {{branch}}\n"
            f"<tg-emoji emoji-id=5775887550262546277>❗️</tg-emoji> <b>CPU:</b> {{cpu_usage}}\n"
            f"<tg-emoji emoji-id=5931409969613116639>🛡</tg-emoji> <b>RAM:</b> {{ram_usage}}\n"
            f"<tg-emoji emoji-id=5931472654660800739>📊</tg-emoji> <b>Ping:</b> {{ping}}"
        )

    @loader.command(
        ru_doc="Информация о TeleSender",
        en_doc="Information about TeleSender",
        ua_doc="Інформація про TeleSender",
        de_doc="Informationen über TeleSender",
    )
    async def herokucmd(self, message: Message):
        """Information about TeleSender"""

        branch_text = ""
        is_stable = version.branch in ("main", "master")
        if not is_stable and version.branch == "beta":
            branch_text = self.strings.get("happy_beta", "").format(version.branch)
        elif not is_stable:
            branch_text = self.strings.get("unstable", "").format(version.branch)

        start = time.perf_counter()
        try:
            template = self.strings["info_message"]
        except Exception:
            template = ""
        text = await self._render_info(start)
        if branch_text and "{branch}" not in template:
            text += branch_text
        await utils.answer(
            message,
            text,
            reply_to=getattr(message, "reply_to_msg_id", None),
        )

    @loader.command(
        ru_doc="Отправить информацию о юзерботе",
        en_doc="Send userbot info",
        ua_doc="Надіслати інформацію про юзербота",
        de_doc="Sende Userbot-Informationen",
    )
    async def info(self, message: Message):
        """Send userbot info"""
        start = time.perf_counter()
        await utils.answer(message, await self._render_info(start))

    @loader.command(
        ru_doc="Отправить информацию о юзерботе (What is TeleSender?)",
        en_doc="Send info aka \"What is TeleSender?\"",
        ua_doc="Надіслати інформацію про юзербота (What is TeleSender?)",
        de_doc="Info senden aka \"Was ist TeleSender?\"",
    )
    async def ubinfo(self, message: Message):
        """Send info aka 'What is TeleSender?'"""
        try:
            desc = self.strings["desc"]
        except Exception:
            desc = self.strings.get("description", "TeleSender userbot")
        await utils.answer(message, desc)
