import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import REPO, ClientCase

spec = importlib.util.spec_from_file_location("installer", REPO / "install.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.config = self.root / "config.ghostty"

    def test_exact_restore(self):
        for text in ("", "# existing", "# existing\n", "# existing\r\n"):
            self.config.write_bytes(text.encode())
            before, marked = installer.block(self.config, installer.HOTKEY, False)
            self.assertEqual(before, text)
            self.config.write_text(marked)
            self.assertEqual(installer.block(self.config, installer.HOTKEY, False)[1], marked)
            self.assertEqual(installer.block(self.config, installer.HOTKEY, True)[1], text)

    def test_edited_binding_refused(self):
        self.config.write_text(installer.START + "\ncustom edits\n" + installer.END + "\n")
        for remove in (True, False):
            with self.assertRaises(RuntimeError):
                installer.block(self.config, installer.HOTKEY, remove)

    def test_symlink_kept_and_concurrent_edit_preserved(self):
        real = self.root / "target"
        real.write_text("first")
        self.config.symlink_to(real)
        installer.update_text(self.config, "first", "second")
        self.assertTrue(self.config.is_symlink())
        self.assertEqual(real.read_text(), "second")
        with self.assertRaises(RuntimeError):
            installer.update_text(self.config, "first", "third")
        self.assertEqual(real.read_text(), "second")

    def test_validation_failure_is_atomic(self):
        self.config.write_text("original")

        def check(path):
            self.assertEqual(path.read_text(), "replacement")
            raise ValueError

        with self.assertRaises(ValueError):
            installer.update_text(self.config, "original", "replacement", check)
        self.assertEqual(self.config.read_text(), "original")

    def test_ghostty_can_restore_empty_file(self):
        self.config.write_text(installer.block(self.config, installer.HOTKEY, False)[1])
        with (
            mock.patch.object(installer, "config_path", return_value=self.config),
            mock.patch.object(installer, "GHOST", self.config),
            mock.patch.object(installer, "run") as run,
        ):
            installer.ghostty(True, False)
            run.assert_not_called()
            self.assertEqual(self.config.read_bytes(), b"")

    def test_conflicting_ghostty_binding(self):
        with (
            mock.patch.object(installer, "config_path", return_value=self.config),
            mock.patch.object(installer, "GHOST", Path(__file__)),
            mock.patch.object(installer, "run") as run,
        ):
            run.return_value.stdout = "keybind = super+alt+v=ignore\n"
            with self.assertRaises(RuntimeError):
                installer.ghostty(False, False)
        self.assertFalse(self.config.exists())


class RemovalTests(ClientCase):
    def test_keep_unrelated_installation_file(self):
        other = self.home / ".local/share/ssh-clipboard/other"
        other.write_text("preserve this")
        self.assertNotEqual(self.install("--uninstall", check=False).returncode, 0)
        self.assertEqual(other.read_text(), "preserve this")
        self.assertTrue((self.bin / "mac-copy").is_symlink())

    def test_conflicting_tmux_config(self):
        file = self.home / ".tmux.conf"
        file.write_text("bind v display-message existing\n")
        self.assertNotEqual(self.install("--tmux", check=False).returncode, 0)
        self.assertEqual(file.read_text(), "bind v display-message existing\n")
