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

import asyncio
import contextlib
import logging

import aiohttp
from herokutl.tl.custom import Message

from .. import loader, utils

logger = logging.getLogger(__name__)


@loader.tds
class Translator(loader.Module):
    """Translates text"""

    strings = {
        "name": "Translator",
    }

    def __init__(self):
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "only_text",
                False,
                lambda: self.strings["_cfg_only_text"],
                validator=loader.validators.Boolean(),
            ),
            loader.ConfigValue(
                "provider",
                "google",
                lambda: self.strings["_cfg_provider"],
                validator=loader.validators.Choice(["telegram", "google"]),
            ),
        )

    async def _translate_external(self, text: str, target_lang: str) -> str:
        target = {"ua": "uk", "uk": "uk"}.get(target_lang.lower(), target_lang)
        errors = []
        loop = asyncio.get_running_loop()

        def _extract(data):
            if not isinstance(data, list) or not isinstance(data[0], list):
                raise ValueError(f"Unexpected translation response: {data!r}")
            return "".join(part[0] for part in data[0] if part and part[0])

        # 1. Optional deep_translator package, when installed
        try:
            from deep_translator import GoogleTranslator
        except ImportError:
            pass
        else:
            try:
                result = await loop.run_in_executor(
                    None,
                    lambda: GoogleTranslator(source="auto", target=target).translate(
                        text
                    ),
                )
                if result:
                    return result
            except Exception as e:
                errors.append(f"deep_translator: {e}")

        url = "https://translate.googleapis.com/translate_a/single"
        params = {"client": "gtx", "sl": "auto", "tl": target, "dt": "t", "q": text}

        # 2. aiohttp (default TeleSender HTTP client)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, params=params) as response:
                    response.raise_for_status()
                    return _extract(await response.json(content_type=None))
        except Exception as e:
            errors.append(f"aiohttp: {e}")

        # 3. requests fallback (works even when aiohttp/proxy setup fails)
        try:
            import requests
        except ImportError:
            pass
        else:
            try:
                response = await loop.run_in_executor(
                    None,
                    lambda: requests.get(url, params=params, timeout=15),
                )
                response.raise_for_status()
                return _extract(response.json())
            except Exception as e:
                errors.append(f"requests: {e}")

        raise RuntimeError("; ".join(errors) or "No translation backend available")

    @loader.command()
    async def tr(self, message: Message):
        """[lang] <text> - Translate text or reply to a message"""
        if not (args := utils.get_args_raw(message.raw_text)):
            text = None
            lang = self.strings["language"]
        else:
            lang = args.split(maxsplit=1)[0]
            if len(lang) != 2:
                text = args
                lang = self.strings["language"]
            else:
                try:
                    text = args.split(maxsplit=1)[1]
                except IndexError:
                    text = None

        reply = None
        if not text:
            reply = await message.get_reply_message()
            if not reply:
                await utils.answer(message, self.strings["no_args"])
                return

            text = reply.raw_text
            entities = reply.entities
        else:
            entities = []

        provider = self.config["provider"]
        if provider == "telegram" and not hasattr(self._client, "translate"):
            provider = "google"

        try:
            tr_text = None
            if provider == "telegram":
                try:
                    rich_message = None
                    if reply is not None:
                        with contextlib.suppress(Exception):
                            rich_message = await self._client.get_rich_message(
                                message.peer_id,
                                reply.id,
                                raw=True,
                            )

                    if rich_message is not None:
                        translated = await self._client.translate_rich_message(
                            lang,
                            entity=message.peer_id,
                            messages=[reply],
                            raw=True,
                        )
                        if not translated:
                            raise ValueError("Telegram returned no translated Rich Message")
                        if self.config["only_text"]:
                            tr_text = utils.rich_message_to_html(translated[0])
                        elif not self._client.heroku_me.premium:
                            await utils.answer(
                                message,
                                rich_message=utils.rich_message_to_html(translated[0]),
                                reply_to=reply.id,
                            )
                            return
                        else:
                            await self._client.send_rich_message(
                                message.peer_id,
                                rich_message=translated[0],
                                reply_to=reply.id,
                                top_msg_id=utils.get_topic(reply),
                            )
                            if message.out:
                                await message.delete()
                            return
                    else:
                        tr_text = await self._client.translate(
                            message.peer_id,
                            message,
                            lang,
                            raw_text=text,
                            entities=entities,
                        )
                except Exception:
                    # TeleSender's Telethon client may not support Telegram
                    # translation APIs; fall back to external translation.
                    logger.debug("Telegram translate failed, falling back", exc_info=True)
                    tr_text = None

            if tr_text is None:
                tr_text = await self._translate_external(text, lang)

            if not tr_text:
                raise ValueError("Empty translation result")

            if self.config["only_text"]:
                await utils.answer(message, tr_text)
            else:
                await utils.answer(
                    message, self.strings["translated_text"].format(tr_text=tr_text)
                )

        except Exception as e:
            logger.exception("Unable to translate text")
            reason = str(e).replace("<", "&lt;").replace(">", "&gt;")
            await utils.answer(
                message,
                f'{self.strings["error"]}\n<code>{utils.escape_html(reason[:400])}</code>',
            )
