"""Basic TeleSender compatibility info module."""

from __future__ import annotations

from .. import loader, utils


class TeleSenderInfoMod(loader.Module):
    """Info about loaded TeleSender modules."""

    strings = {
        "name": "TeleSenderInfo",
        "list_title": "🧩 <b>TeleSender modules ({count}):</b>",
        "no_modules": "🧩 <b>No TeleSender modules loaded.</b>",
    }
    strings_ru = {
        "list_title": "🧩 <b>TeleSender-модули ({count}):</b>",
        "no_modules": "🧩 <b>TeleSender-модули не загружены.</b>",
    }
    strings_uk = {
        "list_title": "🧩 <b>TeleSender-модулі ({count}):</b>",
        "no_modules": "🧩 <b>TeleSender-модулі не завантажені.</b>",
    }

    @loader.command()
    async def hmods(self, message):
        """List loaded TeleSender modules"""
        modules = []
        for mod in getattr(self.allmodules, "modules", []) or []:
            if mod is None:
                continue
            name = mod.__class__.__name__
            mod_name = getattr(getattr(mod, "strings", None), "get", lambda *_: None)("name") if getattr(mod, "strings", None) else None
            # strings may be Strings object or dict
            try:
                display = mod.strings["name"]
            except Exception:
                display = mod_name or name
            modules.append(f"• <b>{utils.escape_html(str(display))}</b> (<code>{utils.escape_html(name)}</code>)")

        if not modules:
            await utils.answer(message, self.strings("no_modules"))
            return

        text = self.strings("list_title").format(count=len(modules)) + "\n" + "\n".join(modules)
        await utils.answer(message, text)
