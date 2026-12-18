import json
import shlex
from pathlib import Path

from support import PNG, ClientCase


class CommandTests(ClientCase):
    def test_check_does_not_read_clipboard(self):
        self.run_command("mac-paste", "--check")
        self.assertFalse(self.board.exists())
        self.assertEqual(len(self.requests.read_text().splitlines()), 1)

    def test_rejected_when_clipboard_readback_differs(self):
        (self.home / "lost-write").touch()
        p = self.run_command("mac-copy", data=b"before", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(b"confirm", p.stderr)
        self.assertEqual(len(self.requests.read_text().splitlines()), 1)

    def test_text_exact_round_trip(self):
        data = "A string\nwith multiple lines 😀\n".encode()
        self.run_command("mac-copy", data=data)
        self.assertEqual(self.run_command("mac-paste").stdout, data)
        obj = json.loads(self.run_command("mac-paste", "--json").stdout)
        self.assertEqual(obj, dict(kind="text", text=data.decode(), paths=[]))

    def test_empty_clipboard(self):
        p = self.run_command("mac-paste", check=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn(b"Copy something first", p.stderr)
        self.assertEqual(p.stdout, b"")

    def test_image_and_custom_name(self):
        p = self.home / "original.png"
        p.write_bytes(PNG)
        self.run_command("mac-copy", "--image", p)
        self.assertEqual(self.board.read_bytes(), b"png\n" + PNG)
        res = json.loads(self.run_command("mac-paste", "--name", "graph", "--json").stdout)
        image = Path(res["paths"][0])
        self.assertEqual(image.name, "graph.png")
        self.assertEqual(image.read_bytes(), PNG)
        self.assertEqual(image.stat().st_mode & 0o777, 0o600)

    def test_image_as_file(self):
        p = self.home / "the actual image.png"
        p.write_bytes(PNG)
        self.run_command("mac-copy", p)
        self.assertTrue(self.board.read_bytes().startswith(b"files\n"))
        self.assertEqual(Path(json.loads(self.board.read_bytes()[6:])[0]).read_bytes(), PNG)

    def test_bad_input_does_not_set_clipboard(self):
        self.board.write_bytes(b"text\nuntouched")
        file = self.home / "broken.png"
        file.write_bytes(b"bad")
        for args in [
            ("mac-copy", "--image", file),
            ("mac-paste", "--name", "../escape"),
            ("mac-copy", "missing"),
            ("mac-copy",),
        ]:
            p = self.run_command(*args, check=False)
            self.assertNotEqual(p.returncode, 0)
            self.assertNotIn(b"Traceback", p.stderr)
            self.assertEqual(self.board.read_bytes(), b"text\nuntouched")

    def test_file_and_folder_round_trip(self):
        name = "A 'quoted' 한글 $file; &%#(x) "
        p = self.home / name
        p.write_bytes(bytes(range(256)))
        folder = self.home / "nested files"
        folder.mkdir()
        (folder / "from mac").write_bytes(b"check")
        self.run_command("mac-copy", p, folder)
        macpaths = [Path(s) for s in json.loads(self.board.read_bytes()[6:])]
        self.assertEqual([p.name for p in macpaths], [name, folder.name])
        self.assertEqual(macpaths[0].read_bytes(), p.read_bytes())
        self.assertEqual((macpaths[1] / "from mac").read_bytes(), b"check")
        dest = self.home / "chosen directory"
        dest.mkdir()
        raw = self.run_command("mac-paste", "--into", dest).stdout.decode()
        a, b = map(Path, shlex.split(raw))
        self.assertEqual(a.parent.parent, dest)
        self.assertEqual(a.name, name)
        self.assertEqual((b / "from mac").read_bytes(), b"check")
        self.assertEqual(a.read_bytes(), p.read_bytes())
        requests = self.requests.read_text().splitlines()
        self.assertEqual(len(requests), 2)
        self.assertNotIn(name, str(requests))

    def test_no_shell_data_in_host(self):
        for host in ("-oAttack", "a;false", "a b", "/path", "a\nb"):
            p = self.run_command("mac-paste", "--host=" + host, check=False)
            self.assertNotEqual(p.returncode, 0)
        self.assertFalse(self.requests.exists())

    def test_ssh_failure(self):
        p = self.run_command("mac-paste", "--host", "unknown", check=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn(b"ssh unknown", p.stderr)
        self.assertNotIn(b"Traceback", p.stderr)

    def test_install_twice_then_uninstall(self):
        self.install()
        self.install()
        self.assertTrue((self.bin / "mac-paste").is_symlink())
        self.install("--uninstall")
        self.assertFalse((self.bin / "mac-paste").is_symlink())
        self.assertFalse((self.bin / "mac-copy").is_symlink())
        self.assertFalse((self.home / ".local/share/ssh-clipboard").exists())
        self.install("--uninstall")

    def test_unrelated_file_preserved(self):
        dest = self.bin / "mac-copy"
        dest.unlink()
        dest.write_text("unrelated")
        self.assertNotEqual(self.install(check=False).returncode, 0)
        self.assertEqual(dest.read_text(), "unrelated")
