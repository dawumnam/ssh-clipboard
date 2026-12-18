"""Exercise the literal bytes sent by Ghostty on an attached tmux client."""

import fcntl
import json
import os
import pty
import shlex
import shutil
import signal
import struct
import sys
import termios
import time
import unittest
from pathlib import Path

from support import PNG, ClientCase

ECHO = """
import os, tty
from pathlib import Path
tty.setraw(0)
os.write(1, b'\\x1b[?2004h')
out=Path.home()/'typed'
out.touch()
while True:
    data = os.read(0,4096)
    if not data:break
    with out.open('ab') as f:f.write(data)
"""


@unittest.skipUnless(
    shutil.which("tmux") and sys.platform.startswith("linux"), "needs Linux and tmux"
)
class TmuxTests(ClientCase):
    def setUp(self):
        super().setUp()
        self.sock = str(self.home / "server.sock")
        self.typed = self.home / "typed"
        app = self.home / "app.py"
        app.write_text(ECHO)
        self.config = self.home / ".tmux.conf"
        self.original = "# preserve unrelated settings\nset -g mouse on\n"
        self.config.write_text(self.original)
        self.tm("new-session", "-d", "-s", "probe", "-x", "120", "-y", "30", sys.executable, app)
        self.addCleanup(self.tm, "kill-server", check=False)
        pid, self.fd = pty.fork()
        if not pid:
            os.chdir(self.home)
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
            os.execvpe("tmux", ["tmux", "-S", self.sock, "attach", "-t", "probe"], self.env)
        self.addCleanup(self.exit_client, pid)
        self.env["TMUX"] = f"{self.sock},{pid},0"
        self.wait(lambda: self.typed.exists() and self.tm("list-clients").stdout.strip())
        self.install("--tmux")

    def tm(self, *args, **kwargs):
        return self.run_command("tmux", "-S", self.sock, "-f", "/dev/null", *args, **kwargs)

    def exit_client(self, pid):
        self.tm("kill-server", check=False)
        os.close(self.fd)
        try:
            os.kill(pid, signal.SIGHUP)
        except ProcessLookupError:
            pass
        os.waitpid(pid, 0)

    def wait(self, fn, seconds=6):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if fn():
                return
            time.sleep(0.05)
        self.fail(
            f"tmux timeout. {self.typed.read_bytes()[:120] if self.typed.exists() else b'not running'}"
        )

    def send(self, key):
        self.typed.write_bytes(b"")
        os.write(self.fd, key)

    def received(self):
        self.wait(lambda: self.typed.read_bytes().endswith(b"\x1b[201~"))
        data = self.typed.read_bytes()
        self.assertTrue(data.startswith(b"\x1b[200~"))
        self.assertNotIn(b"\r", data)
        return data[6:-6].decode()

    def test_real_keys(self):
        self.install("--tmux")
        self.assertEqual(self.config.read_text().count("# >>> ssh-clipboard >>>"), 1)
        file = self.home / "abc 'quoted' $(not-run) 한글"
        file.write_bytes(b"yes")
        self.board.write_bytes(b"files\n" + json.dumps([str(file)]).encode())
        self.send(b"\x1b[99001~")
        path = Path(shlex.split(self.received())[0])
        self.assertEqual(path.read_bytes(), b"yes")
        self.assertEqual(path.name, file.name)
        self.board.write_bytes(b"png\n" + PNG)
        self.send(b"\x02v")
        image = Path(shlex.split(self.received())[0])
        self.assertEqual(image.read_bytes(), PNG)
        self.board.write_bytes(b"text\nplain text")
        self.send(b"\x1b[99001~")
        self.assertEqual(self.received(), "plain text")
        self.assertNotIn(b"sshclip-", self.tm("list-buffers").stdout)
        self.install("--uninstall")
        self.assertEqual(self.config.read_text(), self.original)
        self.assertNotIn(b"mac-paste", self.tm("list-keys").stdout)
        self.assertNotIn(b"99001", self.tm("show-options", "-s", "user-keys").stdout)

    def test_multiline_and_escape_are_not_typed(self):
        for n, payload in enumerate((b"echo test\n", b"\x1b[201~bad", b"command\r", b"text\tmore")):
            self.board.write_bytes(b"text\n" + payload)
            self.send(b"\x02v")
            self.wait(
                lambda n=n: (
                    self.requests.exists() and len(self.requests.read_text().splitlines()) > n
                )
            )
            time.sleep(0.25)
            self.assertEqual(self.typed.read_bytes(), b"")
            self.assertEqual(self.tm("display-message", "-p", "#{pane_in_mode}").stdout, b"0\n")

    def test_focus_change_cancels(self):
        (self.home / "delay").touch()
        self.board.write_bytes(b"text\nthis should never arrive")
        self.send(b"\x02v")
        self.wait(lambda: (self.home / "started").exists())
        self.tm("new-window", "-t", "probe:", "-n", "other")
        time.sleep(1)
        self.assertEqual(self.typed.read_bytes(), b"")
        self.assertNotIn(b"sshclip-", self.tm("list-buffers").stdout)

    def test_conflicting_binding_is_left_alone(self):
        self.tm("bind-key", "-T", "prefix", "v", "display-message", "existing")
        self.assertNotEqual(self.install("--tmux", check=False).returncode, 0)
        self.assertIn(b"existing", self.tm("list-keys", "-T", "prefix", "v").stdout)
