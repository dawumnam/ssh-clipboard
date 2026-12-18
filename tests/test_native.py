"""Native tests never read or change the Mac user's general clipboard."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

from support import PNG, REPO


@unittest.skipUnless(sys.platform == "darwin", "requires AppKit")
class PasteboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name).resolve()
        cls.native = cls.root / "adapter"
        subprocess.run(
            [
                "/usr/bin/clang",
                "-Werror",
                "-Wall",
                "-Wextra",
                "-fobjc-arc",
                "-DTEST_PASTEBOARD",
                "-framework",
                "AppKit",
                REPO / "src/pasteboard.m",
                "-o",
                cls.native,
            ],
            check=True,
        )

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.env = dict(os.environ, TEST_PASTEBOARD="ssh-clipboard-test-" + uuid.uuid4().hex)
        self.addCleanup(self.call, "release")

    def call(self, verb, data=b"", check=True):
        return subprocess.run(
            [self.native, verb],
            input=data,
            env=self.env,
            capture_output=True,
            check=check,
            timeout=10,
        )

    def test_files_and_folder(self):
        file = self.root / "sample's data"
        file.write_bytes(b"test")
        selected = [str(file), str(self.root)]
        self.call("files", json.dumps(selected).encode())
        output = self.call("read").stdout
        self.assertTrue(output.startswith(b"files\n"))
        self.assertEqual(json.loads(output[6:]), selected)

    def test_generation_is_verified_after_writer_exits(self):
        revision = self.call("text", b"original").stdout
        self.assertTrue(revision.isdigit())
        self.assertEqual(self.call("verify", revision).stdout, b"text\noriginal")
        self.call("text", b"new")
        self.assertNotEqual(self.call("verify", revision, check=False).returncode, 0)
        self.assertEqual(self.call("read").stdout, b"text\nnew")

    def test_png(self):
        self.call("png", PNG)
        self.assertEqual(self.call("read").stdout, b"png\n" + PNG)

    def test_text(self):
        self.call("text", "안녕하세요\n".encode())
        self.assertEqual(self.call("read").stdout, "text\n안녕하세요\n".encode())

    def test_rejected_input_keeps_previous_board(self):
        self.call("text", b"unchanged")
        for kind, bad in [("files", b'["/missing/file"]'), ("png", b"bad"), ("text", b"\xff")]:
            self.assertNotEqual(self.call(kind, bad, False).returncode, 0)
            self.assertEqual(self.call("read").stdout, b"text\nunchanged")
