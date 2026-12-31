import json
import re
import unittest
from pathlib import Path
from unittest import mock

from src.commands import COMMAND_CLASSES
from src.services.scheduler_service import SchedulerService
from src.services.translator import SUPPORTED_LANGUAGES, lang

ROOT = Path(__file__).resolve().parents[1]


class CommandRegistryTests(unittest.TestCase):
    def test_names_are_unique(self):
        names = [name for cls in COMMAND_CLASSES for name in cls.names]
        self.assertEqual(len(names), len(set(names)))

    def test_every_help_text_lists_every_command(self):
        for code in SUPPORTED_LANGUAGES:
            data = json.loads((ROOT / "languages" / f"{code}.json").read_text(encoding="utf-8"))
            text = data["commands"]["help"]
            for cls in COMMAND_CLASSES:
                with self.subTest(language=code, command=cls.names[0]):
                    self.assertRegex(text, re.escape("." + cls.names[0]) + r"(?![a-z_])")


class PluralTests(unittest.TestCase):
    def forms(self, code, numbers):
        with mock.patch.object(lang, "get_lang", return_value=code):
            return [SchedulerService.pluralize(n, "one", "few", "many") for n in numbers]

    def test_rules(self):
        self.assertEqual(self.forms("en", [1, 2, 21]), ["one", "many", "many"])
        self.assertEqual(self.forms("uk", [1, 3, 11, 12, 21]), ["one", "few", "many", "many", "one"])
        self.assertEqual(self.forms("pl", [1, 3, 12, 21, 22]), ["one", "few", "many", "many", "few"])
        self.assertEqual(self.forms("fr", [0, 1, 2]), ["one", "one", "many"])


if __name__ == "__main__":
    unittest.main()
