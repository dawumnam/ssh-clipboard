#!/usr/bin/env -S python3 -I
"""Install a matched Linux client and Mac helper through an existing SSH alias."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HOME = Path.home()
APP = HOME / ".local/share/ssh-clipboard"
BIN = HOME / ".local/bin"
MARK = "ssh-clipboard installation v1\n"
START = "# >>> ssh-clipboard >>>"
END = "# <<< ssh-clipboard <<<"
HOTKEY = "keybind = super+alt+v=csi:99001~"
TMUX = r"""set-option -s user-keys[238] "\e[99001~"
bind-key -n User238 run-shell -b '"$HOME/.local/bin/mac-paste" --tmux-pane "#{pane_id}"'
bind-key -T prefix v run-shell -b '"$HOME/.local/bin/mac-paste" --tmux-pane "#{pane_id}"'"""
COMMANDS = ("mac-copy", "mac-paste")
GHOST = Path("/Applications/Ghostty.app/Contents/MacOS/ghostty")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(args, **kwargs):
    return subprocess.run(args, check=True, timeout=90, **kwargs)


def managed():
    if not os.path.lexists(APP):
        return False
    marker = APP / ".managed"
    require(
        APP.is_dir()
        and not APP.is_symlink()
        and APP.stat().st_uid == os.getuid()
        and marker.is_file()
        and not marker.is_symlink()
        and marker.read_text() == MARK,
        f"Unmanaged directory at {APP}. Left untouched.",
    )
    return True


def check_removal():
    """Protect unrelated files even inside a previously managed installation."""
    allowed = {"host", "current", "releases", ".managed"}
    require(all(p.name in allowed for p in APP.iterdir()), f"Unrecognized files in {APP}.")
    for path in [APP / "host", APP / ".managed"]:
        require(not path.is_symlink() and not path.is_dir(), f"Unexpected file at {path}.")
    current = APP / "current"
    require(current.is_symlink() or not current.exists(), f"Unexpected file at {current}.")
    versions = APP / "releases"
    require(not versions.is_symlink(), f"Unexpected symlink at {versions}.")
    if versions.is_dir():
        known = {"bridge.py", "terminal.py", "wire.py", "pasteboard.m", "pasteboard"}
        for release in versions.iterdir():
            require(
                not release.is_symlink()
                and release.is_dir()
                and re.fullmatch("[0-9a-f]{20}", release.name)
                and all(
                    p.is_file() and not p.is_symlink() and p.name in known
                    for p in release.iterdir()
                ),
                f"Unrecognized release contents at {release}.",
            )


def owned_link(link):
    return link.is_symlink() and link.readlink() == APP / "current/bridge.py"


def update_text(path, old, new, check=None):
    """Replace via the same filesystem and preserve a symlink to a config."""
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    require(not path.exists() or path.stat().st_uid == os.getuid(), f"Not owned by you: {path}")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(new.encode())
        f.flush()
        os.fsync(f.fileno())
    try:
        if path.exists():
            os.chmod(tmp, stat.S_IMODE(path.stat().st_mode))
        if check:
            check(tmp)
        require(
            (path.read_bytes() if path.exists() else b"") == old.encode(), f"File changed: {path}"
        )
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def block(path, body, remove):
    old = path.read_bytes().decode() if path.exists() else ""
    section = f"{START}\n{body}\n{END}\n"
    joined = f"\n{START} (joined)\n{body}\n{END}\n"
    if START in old or END in old:
        marker = joined if joined in old else section
        require(
            old.count(START) == old.count(END) == 1 and marker in old,
            f"Edited clipboard block in {path}. Left untouched.",
        )
        return old, old.replace(marker, "") if remove else old
    if remove:
        return old, old
    return old, old + (section if not old or old.endswith("\n") else joined)


def config_path(kind):
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config"))
    if kind == "tmux":
        default = HOME / ".tmux.conf"
        alternate = xdg / "tmux/tmux.conf"
        return alternate if alternate.exists() and not default.exists() else default
    base = HOME / "Library/Application Support/com.mitchellh.ghostty"
    for folder in (base, xdg / "ghostty"):
        for name in ("config.ghostty", "config"):
            if (folder / name).exists():
                return folder / name
    return base / "config.ghostty"


def ghostty(remove, dry):
    file = config_path("ghostty")
    old, new = block(file, HOTKEY, remove)
    if old == new:
        return
    if not remove:
        require(GHOST.is_file(), "Ghostty not found in /Applications.")
        bindings = run([GHOST, "+list-keybinds"], capture_output=True, text=True).stdout
        require(
            not re.search(r"(?:super\+alt|alt\+super)\+v=", bindings),
            "Ghostty already has a binding for Command+Option+V.",
        )
    if not dry:
        check = None
        # Ghostty rejects a zero-byte file passed explicitly to +validate-config.
        if GHOST.is_file() and new.strip():

            def check(p):
                run([GHOST, "+validate-config", "--config-file=" + str(p)])

        update_text(file, old, new, check)
        print("Updated Ghostty. Reload its configuration with Command+Shift+comma.")


def tmux(remove, dry):
    file = config_path("tmux")
    old, new = block(file, TMUX, remove)
    if old == new and remove:
        return
    if not remove and old != new:
        occupied = re.search(
            r"""(?m)^\s*(?:bind(?:-key)?\s+(?:-T\s+prefix\s+)?['"]?v['"]?\s|"""
            r"""[^#\n]*(?:User238\b|user-keys\[238\]|99001~))""",
            old,
        )
        require(not occupied, "The tmux configuration already uses a clipboard shortcut.")
    if not shutil.which("tmux"):
        require(remove, "Install tmux or omit --tmux.")
        if not dry:
            update_text(file, old, new)
        return
    live = (
        subprocess.run(["tmux", "list-sessions"], capture_output=True, check=False).returncode == 0
    )
    if live:
        for table, key in [("root", "User238"), ("prefix", "v")]:
            value = subprocess.run(
                ["tmux", "list-keys", "-T", table, key], text=True, capture_output=True, check=False
            ).stdout
            require(
                not value or ".local/bin/mac-paste" in value,
                f"tmux already has a binding for {key}. Left untouched.",
            )
        current = subprocess.run(
            ["tmux", "show-options", "-sv", "user-keys[238]"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        require(not current.strip() or "99001~" in current, "tmux User238 is already assigned.")
    if dry:
        return
    if old != new:
        update_text(file, old, new)
    if live:
        commands = TMUX
        if remove:
            commands = (
                "unbind-key -n User238\nunbind-key -T prefix v\nset-option -su user-keys[238]"
            )
        run(["tmux", "source-file", "-"], input=commands + "\n", text=True)
    print("Updated tmux clipboard bindings.")


def deploy(bundle, mac):
    """Switch releases atomically. Never write over an unrelated installation."""
    if not managed():
        APP.mkdir(mode=0o700, parents=True)
        (APP / ".managed").write_text(MARK)
    releases = APP / "releases"
    releases.mkdir(exist_ok=True)
    require(not releases.is_symlink(), "Unexpected releases symlink.")
    digest = hashlib.sha256()
    for name, data in sorted(bundle.items()):
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    release = releases / digest.hexdigest()[:20]
    if not release.exists():
        temp = Path(tempfile.mkdtemp(dir=releases))
        try:
            for name, data in bundle.items():
                (temp / name).write_bytes(data)
            (temp / "bridge.py").chmod(0o700)
            if mac:
                run(
                    [
                        "/usr/bin/clang",
                        "-fobjc-arc",
                        "-O2",
                        "-Wall",
                        "-Wextra",
                        "-framework",
                        "AppKit",
                        temp / "pasteboard.m",
                        "-o",
                        temp / "pasteboard",
                    ]
                )
                run(["/usr/bin/python3", "-I", temp / "bridge.py", "check"], capture_output=True)
            temp.rename(release)
        finally:
            if temp.exists():
                shutil.rmtree(temp)
    require(
        not release.is_symlink()
        and all((release / k).read_bytes() == v for k, v in bundle.items()),
        "Installed files have been modified.",
    )
    current = APP / "current"
    require(current.is_symlink() or not current.exists(), "Unexpected current directory.")
    staging = APP / f".current-{os.getpid()}"
    staging.symlink_to(release.relative_to(APP))
    staging.replace(current)


def mac_install(bundle, remove, keys, dry):
    require(sys.platform == "darwin", "The SSH destination must be a Mac.")
    require(sys.version_info >= (3, 9), "Mac needs Python 3.9+.")
    os.umask(0o077)
    installed = managed()
    if remove and installed:
        check_removal()
    if not remove:
        require(Path("/usr/bin/clang").is_file(), "Mac needs the Xcode Command Line Tools.")
    if keys or remove:
        ghostty(remove, True)
    if dry:
        return
    if not remove:
        deploy(bundle, True)
    if keys or remove:
        ghostty(remove, False)
    if remove and installed:
        shutil.rmtree(APP)
    print("Mac helper removed." if remove else "Mac helper installed.")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", help="SSH alias for the Mac (default mac)")
    parser.add_argument(
        "--tmux", action="store_true", help="bind prefix v and the Ghostty sequence"
    )
    parser.add_argument("--ghostty", action="store_true", help="bind Command+Option+V on the Mac")
    parser.add_argument(
        "--uninstall", action="store_true", help="remove managed files and shortcuts"
    )
    parser.add_argument(
        "--local-only", action="store_true", help="skip the Mac, for example when shared"
    )
    args = parser.parse_args()
    require(sys.version_info >= (3, 9), "Python 3.9+ is required.")
    require(
        not args.ghostty or (args.tmux and not args.local_only),
        "--ghostty requires --tmux and Mac access.",
    )
    installed = managed()
    if installed:
        require(not (APP / "host").is_symlink(), "Unexpected host file symlink.")
        if args.uninstall:
            check_removal()
    root = Path(__file__).resolve().parent
    sys.path.insert(0, str(root / "src"))
    sys.dont_write_bytecode = True
    from bridge import SSH_OPTIONS, host_name

    host = host_name(
        args.host
        or ((APP / "host").read_text().strip() if installed and (APP / "host").exists() else "mac")
    )
    for name in COMMANDS:
        link = BIN / name
        require(
            not os.path.lexists(link) or owned_link(link),
            f"Unrelated command at {link}. Left untouched.",
        )
    if args.tmux or args.uninstall:
        tmux(args.uninstall, True)
    bundle = {k: (root / "src" / k).read_bytes() for k in ["bridge.py", "terminal.py", "wire.py"]}

    def remote(dry):
        if args.local_only:
            return
        # Send this installer and the four source files. Exclude all local state.
        payload = (
            {}
            if args.uninstall or dry
            else {**bundle, "pasteboard.m": (root / "src/pasteboard.m").read_bytes()}
        )
        invocation = (
            f"\ntry:\n    mac_install({payload!r}, {args.uninstall}, {args.ghostty}, {dry})\n"
            "except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:\n"
            "    sys.exit(f'Mac install: {exc}')\n"
        )
        program = Path(__file__).read_bytes() + invocation.encode()
        run(["ssh", *SSH_OPTIONS, "--", host, "exec /usr/bin/python3 -I -"], input=program)

    if args.uninstall:
        remote(False)
        tmux(True, False)
        for name in COMMANDS:
            if owned_link(BIN / name):
                (BIN / name).unlink()
        if installed:
            shutil.rmtree(APP)
        print("Local client removed. Previously transferred files were left intact.")
        return
    remote(True)
    remote(False)
    deploy(bundle, False)
    host_file = APP / "host"
    update_text(host_file, host_file.read_text() if host_file.exists() else "", host + "\n")
    BIN.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in COMMANDS:
        if not owned_link(BIN / name):
            (BIN / name).symlink_to(APP / "current/bridge.py")
    if not args.local_only:
        run([BIN / "mac-paste", "--host", host, "--check"])
    if args.tmux:
        tmux(False, False)
    print(f"Installed mac-paste and mac-copy in {BIN}.")


if __name__ == "__main__" and sys.argv[0] != "-":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"install: {exc}")
