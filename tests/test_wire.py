import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import wire


class TransferTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.dest = self.base / "received"
        self.dest.mkdir()
        self.file = self.base / "a file with 'quotes' & 한글"
        self.file.write_bytes(bytes(range(256)) * 2401)

    def encode(self, *paths):
        data = io.BytesIO()
        wire.send_files(data, paths)
        return data.getvalue()

    def decode(self, data):
        return wire.receive(io.BytesIO(data), self.dest)

    def test_round_trip(self):
        folder = self.base / "nested"
        folder.mkdir()
        (folder / "empty").mkdir()
        (folder / ".hidden").write_bytes(b"")
        (folder / "emoji 😀").write_text("ok")
        item = self.decode(self.encode(self.file, folder))
        a, b = item.paths
        self.assertEqual(a.read_bytes(), self.file.read_bytes())
        self.assertEqual(a.name, self.file.name)
        self.assertEqual((b / "emoji 😀").read_text(), "ok")
        self.assertTrue((b / "empty").is_dir())
        self.assertEqual((b / ".hidden").read_bytes(), b"")
        for path in (item.folder, a, b, b / "empty", b / ".hidden"):
            expected = 0o700 if path.is_dir() else 0o600
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), expected)

    def test_duplicate_names_and_multiple_pastes(self):
        payload = self.encode(self.file, self.file)
        first = self.decode(payload)
        second = self.decode(payload)
        self.assertNotEqual(first.paths[0], first.paths[1])
        self.assertNotEqual(first.folder, second.folder)
        self.assertEqual(second.paths[1].read_bytes(), self.file.read_bytes())

    def test_zero_byte_file(self):
        self.file.write_bytes(b"")
        self.assertEqual(self.decode(self.encode(self.file)).paths[0].stat().st_size, 0)

    def test_reject_special_files_and_links(self):
        folder = self.base / "nested"
        folder.mkdir()
        link = folder / "link"
        link.symlink_to(self.file)
        for path in (link, folder):
            with self.assertRaises(wire.ClipError):
                self.encode(path)
        link.unlink()
        os.mkfifo(link)
        with self.assertRaises(wire.ClipError):
            self.encode(folder)

    def test_refuse_changed_source(self):
        _, files = wire._collect([self.file])
        self.file.write_bytes(b"changed")
        with self.assertRaises(wire.ClipError):
            wire._open_source(*files[0])

    def test_directory_swap_for_link_does_not_redirect(self):
        folder = self.base / "dir"
        folder.mkdir()
        (folder / "doc").write_bytes(b"public")
        _, files = wire._collect([folder])
        folder.rename(self.base / "new")
        folder.symlink_to(self.base / "new")
        with self.assertRaises(OSError):
            wire._open_source(*files[0])

    def test_malformed_or_hostile_entries(self):
        vectors = [
            [],
            None,
            1,
            ["not a record"],
            [["link", "x", 0]],
            [["file", "x", -1]],
            [["file", "x", True]],
            [["dir", "x", 1]],
            [["file", "d/e", 1]],
            [["file", "x", 0], ["file", "x", 0]],
            [["file", "x", 0], ["dir", "x/sub", 0]],
            [["file", "hybrid", 1], ["png", "", 5]],
            [["text", "", wire.MAX_TEXT + 1]],
            [["png", "name", 0]],
            [["text", "", 0], ["text", "", 0]],
            [["file", "huge", wire.MAX_BYTES + 1]],
            [["file", 5, 4]],
        ]
        for name in (
            "",
            ".",
            "..",
            "foo/",
            "//",
            "/absolute",
            "../escape",
            "a/../../b",
            "a//b",
            "a\0x",
            "x\nfile",
            "\033[abc",
            "x" * 256,
            "\ud800",
        ):
            vectors.append([["file", name, 2]])
        for entries in vectors:
            with self.subTest(entries=entries), self.assertRaises(wire.ClipError):
                self.decode(wire.MAGIC + json.dumps(entries).encode() + b"\n")
        self.assertFalse(list(self.dest.iterdir()))

    def test_limits(self):
        for limit in ("MAX_BYTES", "MAX_ENTRIES", "MAX_MANIFEST", "MAX_DEPTH", "MAX_ROOTS"):
            with self.subTest(limit=limit), mock.patch.object(wire, limit, 0):
                with self.assertRaises(wire.ClipError):
                    self.encode(self.file)

    def test_truncated_corrupt_and_trailing_data_is_not_published(self):
        data = self.encode(self.file)
        bad = bytearray(data)
        bad[-40] ^= 1
        for sample in (data[:8], data[:30], data[:-40], data[:-1], bad, data + b"x"):
            with self.assertRaises(wire.ClipError):
                self.decode(sample)
            self.assertFalse(list(self.dest.iterdir()))

    def test_text(self):
        data = io.BytesIO()
        wire.send_data(data, "text", "한글\nHello!".encode())
        self.assertEqual(self.decode(data.getvalue()).data, "한글\nHello!".encode())
        truncated = data.getvalue()[:-36]
        with self.assertRaises(wire.ClipError):
            self.decode(truncated)

    def test_png_validation(self):
        with self.assertRaises(wire.ClipError):
            wire.send_data(io.BytesIO(), "png", b"not a PNG")

    def test_reject_untrusted_staging_base(self):
        name = self.base / f"ssh-clipboard-{os.getuid()}"
        with mock.patch.object(tempfile, "gettempdir", return_value=str(self.base)):
            name.symlink_to(self.dest)
            with self.assertRaises(wire.ClipError):
                wire.private_folder()
            name.unlink()
            name.mkdir()
            name.chmod(0o777)
            with self.assertRaises(wire.ClipError):
                wire.private_folder()
