#!/usr/bin/env -S python3 -I
"""Copy through one existing SSH route. No persistent clipboard process."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

import terminal
import wire
from wire import ClipError

VERSION = "1.0.0"
REMOTE = 'exec /usr/bin/python3 -I "$HOME/.local/share/ssh-clipboard/current/bridge.py"'
OK = b"ssh-clipboard/1 ok\n"
SSH_OPTIONS = [
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=7",
    "-o",
    "ServerAliveInterval=15",
    "-o",
    "ServerAliveCountMax=2",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "ClearAllForwardings=yes",
    "-o",
    "ForwardAgent=no",
    "-o",
    "ForwardX11=no",
    "-o",
    "PermitLocalCommand=no",
]


def clean_error(text):
    return "".join(ch if ch.isprintable() else " " for ch in text).strip()[:360]


def host_name(host=None):
    if not host:
        host = os.environ.get("SSH_CLIPBOARD_HOST")
    if not host:
        file = ROOT.parent.parent / "host"
        host = file.read_text().strip() if file.is_file() else "mac"
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", host):
        raise ClipError("Use an SSH host alias, for example mac.")
    return host


def native(operation, data=b""):
    result = subprocess.run(
        [ROOT / "pasteboard", operation],
        input=data,
        capture_output=True,
        timeout=25,
        check=False,
    )
    if result.returncode:
        reason = result.stderr.decode(errors="replace").strip().splitlines()
        raise ClipError(
            reason[-1].removeprefix("clipboard: ") if reason else "Mac clipboard unavailable."
        )
    return result.stdout


def write_and_verify(item):
    """After the writer exits, confirm the same clipboard generation on the Mac."""
    paths = [str(p) for p in item.paths]
    data = json.dumps(paths).encode() if paths else item.data
    generation = native(item.kind, data)
    if not generation.isdigit():
        raise ClipError("Missing Mac clipboard generation. Check the installation.")
    kind, sep, result = native("verify", generation).partition(b"\n")
    if sep and kind == item.kind.encode():
        if item.kind == "files":
            # Finder and APFS may decompose Unicode file names.
            actual = [unicodedata.normalize("NFC", p) for p in json.loads(result)]
            if actual == [unicodedata.normalize("NFC", p) for p in paths]:
                return
        elif result == data:
            return
    raise ClipError("Could not confirm the Mac clipboard contents.")


def serve(operation):
    if operation == "check":
        if native("check") != b"ssh-clipboard/1\n":
            raise ClipError("Incompatible Mac clipboard adapter.")
    elif operation == "read":
        kind, sep, value = native("read").partition(b"\n")
        if not sep:
            raise ClipError("Missing Mac clipboard type.")
        if kind == b"files":
            paths = json.loads(value)
            if not isinstance(paths, list) or not all(
                isinstance(p, str) and p.startswith("/") for p in paths
            ):
                raise ClipError("Invalid clipboard file paths.")
            wire.send_files(sys.stdout.buffer, paths)
        else:
            wire.send_data(sys.stdout.buffer, kind.decode(), value)
        return
    elif operation == "write":
        item = wire.receive(sys.stdin.buffer)
        try:
            write_and_verify(item)
        except BaseException:
            item.discard()
            raise
    else:
        raise ClipError("Invalid operation.")
    sys.stdout.buffer.write(OK)
    sys.stdout.buffer.flush()


def exchange(host, operation, send=None, destination=None):
    """Keep file names and clipboard bytes out of the remote shell command."""
    if operation not in ("read", "write", "check"):
        raise ClipError("Invalid remote operation.")
    argv = ["ssh", *SSH_OPTIONS, "--", host_name(host), REMOTE + " " + operation]
    result = None
    with (
        tempfile.TemporaryFile() as errors,
        subprocess.Popen(
            argv,
            stdin=subprocess.PIPE if send else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=errors,
        ) as proc,
    ):
        # OpenSSH detects transport failure. Also cap a stuck peer that is
        # answering keepalives but not making progress on the clipboard.
        timeout = threading.Timer(1800, proc.kill)
        timeout.daemon = True
        timeout.start()
        try:
            try:
                if send:
                    with proc.stdin:
                        send(proc.stdin)
                if operation == "read":
                    result = wire.receive(proc.stdout, destination)
                elif proc.stdout.read(len(OK) + 1) != OK:
                    raise ClipError("The Mac did not confirm the operation.")
                if proc.wait(timeout=10) != 0:
                    raise ClipError("The SSH session failed.")
                return result
            except (ClipError, BrokenPipeError) as exc:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=0.3)
                errors.seek(0)
                lines = errors.read(4096).decode(errors="replace").strip().splitlines()
                if proc.returncode == 255:
                    raise ClipError(
                        f"Cannot connect to {host}. Check 'ssh {host}' and the reverse connection."
                    ) from exc
                if proc.returncode and lines:
                    raise ClipError(lines[-1].removeprefix("ssh-clipboard: ")) from exc
                if isinstance(exc, BrokenPipeError):
                    raise ClipError("The Mac closed the transfer.") from exc
                raise
        except BaseException:
            if result is not None:
                result.discard()
            raise
        finally:
            timeout.cancel()
            if proc.poll() is None:
                proc.kill()


def copy(args):
    if args.image:
        if args.paths or args.text:
            raise ClipError("--image takes one PNG and no other input.")
        data = wire.read_image(Path(args.image))
        exchange(args.host, "write", lambda out: wire.send_data(out, "png", data))
    elif args.paths:
        if args.text:
            raise ClipError("Choose files or piped text.")
        exchange(args.host, "write", lambda out: wire.send_files(out, args.paths))
    else:
        if sys.stdin.isatty():
            raise ClipError("Specify files or folders, or pipe UTF-8 text to mac-copy.")
        data = sys.stdin.buffer.read(wire.MAX_TEXT + 1)
        if len(data) > wire.MAX_TEXT:
            raise ClipError("Text exceeds 4 MiB.")
        if not data or b"\0" in data:
            raise ClipError("Expected non-empty UTF-8 text on stdin.")
        wire.check_data("text", data)
        exchange(args.host, "write", lambda out: wire.send_data(out, "text", data))


def paste(args):
    name = args.name
    if not name.lower().endswith(".png"):
        name += ".png"
    wire.clean_component(name)
    if args.into:
        wire.private_base(args.into)
    target = terminal.reserve(args.tmux_pane) if args.tmux_pane else contextlib.nullcontext()
    with target as before:
        item = exchange(args.host, "read", destination=args.into)
        try:
            if item.kind == "png":
                item.folder = wire.private_folder(args.into)
                image = item.folder / name
                with image.open("xb") as f:
                    f.write(item.data)
                item.paths = (image,)
            paths = [str(path) for path in item.paths]
            text = item.data.decode() if item.kind == "text" else shlex.join(paths)
            if args.tmux_pane:
                terminal.paste(args.tmux_pane, before, text)
            elif args.json:
                print(
                    json.dumps(
                        {"kind": item.kind, "paths": paths, "text": text if not paths else None}
                    )
                )
            elif paths:
                print(text)
            else:
                if sys.stdout.isatty() and any(
                    (ord(c) < 32 and c not in "\r\n\t") or 127 <= ord(c) <= 159 for c in text
                ):
                    raise ClipError(
                        "Use --json or redirect output for text with control characters."
                    )
                sys.stdout.buffer.write(item.data)
            sys.stdout.flush()
        except BaseException:
            item.discard()
            raise


def main():
    os.umask(0o077)
    prog = Path(sys.argv[0]).name
    if prog == "bridge.py" and len(sys.argv) == 2:
        serve(sys.argv[1])
        return
    if prog not in ("mac-copy", "mac-paste"):
        raise ClipError("Use the installed mac-copy or mac-paste command.")
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Put server files, folders, a PNG or piped text on the Mac clipboard."
            if prog == "mac-copy"
            else "Fetch the Mac clipboard. Print quoted local paths or the original text."
        ),
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    parser.add_argument("--host", help="SSH alias for the Mac")
    parser.add_argument(
        "--check", action="store_true", help="check the route without reading the clipboard"
    )
    if prog == "mac-paste":
        parser.add_argument(
            "--into", type=Path, metavar="DIR", help="create a private transfer folder inside DIR"
        )
        parser.add_argument(
            "--name", default="screenshot.png", help="file name for a clipboard image"
        )
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--json", action="store_true", help="return structured data")
        mode.add_argument("--tmux-pane", help=argparse.SUPPRESS)
    else:
        parser.add_argument(
            "--image", metavar="IMAGE.png", help="copy image pixels instead of a file"
        )
        parser.add_argument(
            "--text", action="store_true", help="read UTF-8 from stdin (default without paths)"
        )
        parser.add_argument("paths", nargs="*", help="files or directories to copy")
    args = parser.parse_args()
    args.host = host_name(args.host)
    try:
        if args.check:
            exchange(args.host, "check")
            print(f"SSH clipboard ready on {args.host}.")
        elif prog == "mac-paste":
            paste(args)
        else:
            copy(args)
    except (ClipError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        if getattr(args, "tmux_pane", None):
            terminal.message(args.tmux_pane, clean_error(str(exc)))
            # tmux run-shell enters view mode on a non-zero exit. The status
            # message above is the entire response to an interactive binding.
            return 0
        raise


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ClipError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print("ssh-clipboard: " + clean_error(str(exc)), file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
