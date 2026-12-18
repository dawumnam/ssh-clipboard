"""Deliver text to exactly the tmux pane that requested it."""

from __future__ import annotations

import contextlib
import fcntl
import re
import secrets
import subprocess
import unicodedata
from pathlib import Path

from wire import ClipError, private_base


def tmux(*args, data=None):
    result = subprocess.run(
        ["tmux", *args],
        input=data,
        capture_output=True,
        timeout=5,
        check=False,
    )
    if result.returncode:
        raise ClipError("Could not access the original tmux pane.")
    return result.stdout.decode().rstrip("\n")


def message(pane, text):
    # The message is a tmux format. Keep shell syntax, clipboard data and
    # format expansions out of the status line.
    if not re.fullmatch(r"%[0-9]+", pane):
        return
    text = "".join(ch if ch.isprintable() else " " for ch in text)[:180]
    with contextlib.suppress(ClipError, OSError, subprocess.TimeoutExpired):
        tmux("display-message", "-t", pane, "-d", "3200", "Clipboard: " + text.replace("#", "##"))


def identity(pane):
    if not re.fullmatch(r"%[0-9]+", pane):
        raise ClipError("Invalid pane ID.")
    state = tmux(
        "display-message",
        "-p",
        "-t",
        pane,
        "#{pane_id}|#{pane_active}|#{window_active}|#{?session_attached,1,0}|"
        "#{pane_in_mode}|#{pane_input_off}|#{pane_dead}|#{pane_pid}|#{pane_current_command}",
    )
    expected = pane + "|1|1|1|0|0|0|"
    if not state.startswith(expected):
        raise ClipError("The target pane is no longer active.")
    pid = state[len(expected) :].split("|", 1)[0]
    # A shell can keep the same PID while switching foreground processes.
    group = ""
    if pid.isdecimal() and Path("/proc/self/stat").exists():
        group = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[5]
    return state, group


@contextlib.contextmanager
def reserve(pane):
    before = identity(pane)
    lock = private_base() / ("pane-" + pane[1:] + ".lock")
    with lock.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ClipError("Already pasting in this pane.") from None
        yield before


def paste(pane, before, value):
    if not value:
        raise ClipError("The clipboard is empty.")
    # A pane may be running a shell without bracketed paste. Never feed it
    # Enter, control keys, or escape sequences, even from the text clipboard.
    if any(unicodedata.category(ch) == "Cc" for ch in value):
        raise ClipError("Use normal paste for multiline text or tabs.")
    name = "sshclip-" + secrets.token_hex(12)
    try:
        tmux("load-buffer", "-b", name, "-", data=value.encode())
        if before != identity(pane):
            raise ClipError("Pane or foreground application changed. Paste canceled.")
        tmux("paste-buffer", "-p", "-d", "-b", name, "-t", pane)
    finally:
        with contextlib.suppress(ClipError, OSError, subprocess.TimeoutExpired):
            tmux("delete-buffer", "-b", name)
