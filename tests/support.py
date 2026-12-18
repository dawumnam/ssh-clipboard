"""Test helpers with an isolated HOME, a local fake ssh and a disposable board."""

import base64
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)
SSH = """#!/bin/sh
set -eu
while [ "$1" != -- ]; do shift; done
shift
[ "$1" = testing ] || exit 255
shift
printf '%s\\n' "$1" >> "$HOME/requests"
case "$1" in
  *'bridge.py" read') op=read ;;
  *'bridge.py" write') op=write ;;
  *'bridge.py" check') op=check ;;
  *) exit 2 ;;
esac
exec python3 -I "$HOME/.local/share/ssh-clipboard/current/bridge.py" "$op"
"""
ADAPTER = """#!/usr/bin/env python3
import os, sys, time
from pathlib import Path
home=Path.home()
board=home/'sample'
if (home/'delay').exists():
    (home/'started').touch()
    time.sleep(.65)
if sys.argv[1]=='check':
    print("ssh-clipboard/1")
elif sys.argv[1] in ('read','verify'):
    if sys.argv[1]=='verify':
        assert sys.stdin.buffer.read()==b'1234'
        if (home/'lost-write').exists():
            sys.stdout.buffer.write(b'text\\nchanged')
            sys.exit(0)
    if not board.exists():
        sys.exit('clipboard: Copy something first.')
    sys.stdout.buffer.write(board.read_bytes())
else:
    board.write_bytes(sys.argv[1].encode()+b'\\n'+sys.stdin.buffer.read())
    sys.stdout.write('1234')
"""


class ClientCase(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="sc-")
        self.addCleanup(holder.cleanup)
        self.home = Path(holder.name).resolve()
        self.bin = self.home / ".local/bin"
        self.bin.mkdir(parents=True)
        self.env = {
            "HOME": str(self.home),
            "TMPDIR": str(self.home),
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "TERM": "xterm-256color",
            "LANG": "C.UTF-8",
            "SHELL": "/bin/sh",
        }
        self.board = self.home / "sample"
        self.requests = self.home / "requests"
        ssh = self.bin / "ssh"
        ssh.write_text(SSH)
        ssh.chmod(0o700)
        self.install()
        native = self.home / ".local/share/ssh-clipboard/current/pasteboard"
        native.write_text(ADAPTER)
        native.chmod(0o700)

    def run_command(self, *cmd, data=b"", check=True):
        p = subprocess.run(
            cmd,
            cwd=self.home,
            env=self.env,
            input=data,
            timeout=15,
            capture_output=True,
            check=False,
        )
        if check and p.returncode:
            self.fail(f"{cmd}: {p.stderr.decode()[:500]}")
        return p

    def install(self, *args, check=True):
        return self.run_command(
            sys.executable,
            "-I",
            REPO / "install.py",
            "--local-only",
            "--host",
            "testing",
            *args,
            check=check,
        )
