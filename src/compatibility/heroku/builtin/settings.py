# ©️ TeleSender / Heroku compat
from .. import loader, utils
from ..translations import SUPPORTED_LANGUAGES, normalize_language


class SettingsMod(loader.Module):
    """Heroku compatibility settings."""

    strings = {
        "name": "Settings",
        "lang_usage": "🌐 <b>Usage:</b> <code>.setlang &lt;code&gt;</code>\n<b>Available:</b> {langs}",
        "lang_set": "🌐 <b>Heroku language set to:</b> <code>{lang}</code>\n<i>Reload modules/restart bot to fully apply.</i>",
        "lang_bad": "❌ <b>Unknown language:</b> <code>{lang}</code>\n<b>Available:</b> {langs}",
        "lang_current": "🌐 <b>Current Heroku language:</b> <code>{lang}</code>",
    }
    strings_ru = {
        "lang_usage": "🌐 <b>Использование:</b> <code>.setlang &lt;код&gt;</code>\n<b>Доступные:</b> {langs}",
        "lang_set": "🌐 <b>Язык Heroku установлен:</b> <code>{lang}</code>\n<i>Перезагрузите модули/бота для полного применения.</i>",
        "lang_bad": "❌ <b>Неизвестный язык:</b> <code>{lang}</code>\n<b>Доступные:</b> {langs}",
        "lang_current": "🌐 <b>Текущий язык Heroku:</b> <code>{lang}</code>",
    }
    strings_uk = {
        "lang_usage": "🌐 <b>Використання:</b> <code>.setlang &lt;код&gt;</code>\n<b>Доступні:</b> {langs}",
        "lang_set": "🌐 <b>Мову Heroku встановлено:</b> <code>{lang}</code>\n<i>Перезавантаж модулі/бота для повного застосування.</i>",
        "lang_bad": "❌ <b>Невідома мова:</b> <code>{lang}</code>\n<b>Доступні:</b> {langs}",
        "lang_current": "🌐 <b>Поточна мова Heroku:</b> <code>{lang}</code>",
    }

    @loader.command()
    async def setlang(self, message):
        """<code> - Set Heroku-compat language (en/ru/uk/de/ja)"""
        args = utils.get_args_raw(message).strip().lower()
        available = ", ".join(sorted(SUPPORTED_LANGUAGES.keys()))
        if not args:
            current = self._db.get("heroku.translations", "lang", "en")
            await utils.answer(
                message,
                self.strings("lang_current").format(lang=utils.escape_html(str(current)))
                + "\n"
                + self.strings("lang_usage").format(langs=available),
            )
            return

        lang = normalize_language(args)
        if lang not in SUPPORTED_LANGUAGES:
            await utils.answer(
                message,
                self.strings("lang_bad").format(
                    lang=utils.escape_html(args),
                    langs=available,
                ),
            )
            return

        self._db.set("heroku.translations", "lang", lang)
        await utils.answer(
            message,
            self.strings("lang_set").format(lang=utils.escape_html(lang)),
        )
