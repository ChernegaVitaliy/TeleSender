import json
import os
import tempfile
import unittest
from unittest import mock

from src.services import plugin_installer
from src.services.plugin_installer import install_from_source


def make_plugin(root, name, version="1.0.0"):
    folder = os.path.join(root, name)
    os.makedirs(folder)
    with open(os.path.join(folder, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump({"name": name, "version": version}, f)
    open(os.path.join(folder, "plugin.py"), "w").close()
    return folder


class PluginInstallerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.plugins = os.path.join(self.tmp, "plugins")
        self.source = make_plugin(os.path.join(self.tmp, "src"), "demo", "2.0.0")

    def test_installs_local_folder(self):
        result = install_from_source(self.source, self.plugins, overwrite=False)
        self.assertEqual((result.name, result.version), ("demo", "2.0.0"))
        self.assertEqual(os.listdir(self.plugins), ["demo"])

    def test_refuses_to_overwrite(self):
        make_plugin(self.plugins, "demo")
        with self.assertRaises(FileExistsError):
            install_from_source(self.source, self.plugins, overwrite=False)

    def test_failed_copy_keeps_old_plugin(self):
        old = make_plugin(self.plugins, "demo")
        with mock.patch.object(plugin_installer.shutil, "copytree", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                install_from_source(self.source, self.plugins, overwrite=True)
        self.assertTrue(os.path.isfile(os.path.join(old, "plugin.py")))
        self.assertEqual(os.listdir(self.plugins), ["demo"])

    def test_rejects_traversal_name_from_manifest(self):
        victim = make_plugin(self.tmp, "victim")

        def fake_clone(source, repo_dir):
            folder = make_plugin(repo_dir, "p")
            with open(os.path.join(folder, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump({"name": "../victim"}, f)

        with mock.patch.object(plugin_installer, "_clone", fake_clone), \
                mock.patch("src.services.plugin_service.validate_plugin_source", lambda s: s):
            with self.assertRaises(ValueError):
                install_from_source("https://example.com/p.git", self.plugins, overwrite=True)
        self.assertTrue(os.path.isfile(os.path.join(victim, "plugin.py")))


if __name__ == "__main__":
    unittest.main()
