"""Versioned, bounded clipboard streams. The receiver never extracts an archive."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

MAGIC = b"ssh-clipboard/1\n"
END = b"done\n"
MAX_MANIFEST = 4 * 1024**2
MAX_BYTES = 8 * 1024**3
MAX_TEXT = 4 * 1024**2
MAX_IMAGE = 64 * 1024**2
MAX_ENTRIES = 20_000
MAX_ROOTS = 256
MAX_DEPTH = 64
CHUNK = 256 * 1024
PNG = b"\x89PNG\r\n\x1a\n"


class ClipError(Exception):
    """An error safe to present without a traceback."""


@dataclass
class Payload:
    kind: str
    data: bytes = b""
    paths: tuple[Path, ...] = ()
    folder: Path | None = None

    def discard(self):
        if self.folder is not None:
            shutil.rmtree(self.folder)
            self.folder = None


def clean_component(name: str):
    if not name or name in (".", "..") or "/" in name or len(name.encode()) > 255:
        raise ClipError("Invalid or overlong file name.")
    if any(unicodedata.category(ch) in {"Cc", "Cs"} for ch in name):
        raise ClipError("File names with control characters are unsupported.")


def validate(entries):
    if not isinstance(entries, list) or not 0 < len(entries) <= MAX_ENTRIES:
        raise ClipError("Empty transfer or too many entries.")
    seen = {}
    total = roots = 0
    for item in entries:
        if not isinstance(item, list) or len(item) != 3:
            raise ClipError("Invalid transfer entry.")
        kind, name, size = item
        if type(size) is not int or size < 0 or not isinstance(name, str):
            raise ClipError("Invalid entry size or name.")
        if kind in ("text", "png"):
            limit = MAX_TEXT if kind == "text" else MAX_IMAGE
            if name or len(entries) != 1 or size > limit:
                raise ClipError("Invalid or oversized clipboard data.")
            return
        if kind not in ("file", "dir") or (kind == "dir" and size != 0):
            raise ClipError("Unsupported entry type.")
        parts = name.split("/")
        if len(parts) > MAX_DEPTH or len(name.encode()) > 3072:
            raise ClipError("Directory nesting or path length exceeded.")
        for part in parts:
            clean_component(part)
        parent = name.rpartition("/")[0]
        if name in seen or (parent and seen.get(parent) != "dir"):
            raise ClipError("Duplicate entry or missing parent directory.")
        if not parent:
            roots += 1
        total += size
        if roots > MAX_ROOTS or total > MAX_BYTES:
            raise ClipError("Too many selected items or too many bytes.")
        seen[name] = kind


def _unique_name(original, used):
    stem, suffix = os.path.splitext(original)
    candidate = original
    i = 1
    while unicodedata.normalize("NFC", candidate).casefold() in used:
        i += 1
        candidate = f"{stem} ({i}){suffix}"
    used.add(unicodedata.normalize("NFC", candidate).casefold())
    return candidate


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _collect(paths):
    """Collect through directory descriptors, refusing links even inside folders."""
    entries, files, names = [], [], set()
    if len(paths) > MAX_ROOTS:
        raise ClipError("Too many selected items.")

    def visit(parent, base, relative, label, depth):
        if len(entries) >= MAX_ENTRIES or depth > MAX_DEPTH:
            raise ClipError("Folder contains too many entries or levels.")
        leaf = relative[-1]
        clean_component(leaf)
        info = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
        if stat.S_ISREG(info.st_mode):
            entries.append(["file", label, info.st_size])
            files.append((base, relative, _stamp(info)))
        elif stat.S_ISDIR(info.st_mode):
            fd = os.open(leaf, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            try:
                if _stamp(os.fstat(fd)) != _stamp(info):
                    raise ClipError("A selected folder changed during transfer.")
                entries.append(["dir", label, 0])
                with os.scandir(fd) as children:
                    for child in children:
                        visit(
                            fd, base, relative + (child.name,), label + "/" + child.name, depth + 1
                        )
                if _stamp(os.fstat(fd)) != _stamp(info):
                    raise ClipError("A selected folder changed during transfer.")
            finally:
                os.close(fd)
        else:
            raise ClipError("Symlinks and special files cannot be copied.")

    for file in paths:
        p = Path(file).absolute()
        clean_component(p.name)
        base = p.parent.resolve(strict=True)
        fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            visit(fd, base, (p.name,), _unique_name(p.name, names), 1)
        finally:
            os.close(fd)
    return entries, files


def _open_source(base, relative, expected):
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in relative[:-1]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        file = os.open(relative[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)
    current = os.fstat(file)
    if not stat.S_ISREG(current.st_mode) or _stamp(current) != expected:
        os.close(file)
        raise ClipError("A selected file changed before it could be read.")
    return os.fdopen(file, "rb")


def _transfer(source, dest, size):
    digest = hashlib.sha256()
    while size:
        part = source.read(min(CHUNK, size))
        if not part:
            raise ClipError("Incomplete transfer.")
        digest.update(part)
        dest.write(part)
        size -= len(part)
    return digest.digest()


def _header(stream, entries):
    validate(entries)
    line = json.dumps(entries, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    if len(line) > MAX_MANIFEST:
        raise ClipError("Too much file metadata.")
    stream.write(MAGIC + line)


def send_files(stream, paths):
    entries, files = _collect(paths)
    _header(stream, entries)
    for base, relative, expected in files:
        with _open_source(base, relative, expected) as source:
            digest = _transfer(source, stream, expected[2])
            if _stamp(os.fstat(source.fileno())) != expected:
                raise ClipError("A selected file changed during transfer.")
            stream.write(digest)
    stream.write(END)
    stream.flush()


def check_data(kind, data):
    if kind == "text":
        data.decode("utf-8")
    elif kind == "png":
        if not data.startswith(PNG) or not data.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82"):
            raise ClipError("Expected a PNG image.")
    else:
        raise ClipError("Unknown clipboard type.")


def read_image(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ClipError("Expected a regular PNG file.")
    if info.st_size > MAX_IMAGE:
        raise ClipError("Image exceeds 64 MiB.")
    with _open_source(path.parent.resolve(strict=True), (path.name,), _stamp(info)) as f:
        data = f.read(MAX_IMAGE + 1)
        if _stamp(os.fstat(f.fileno())) != _stamp(info):
            raise ClipError("Image changed during transfer.")
    check_data("png", data)
    return data


def send_data(stream, kind, data):
    check_data(kind, data)
    _header(stream, [[kind, "", len(data)]])
    stream.write(data)
    stream.write(hashlib.sha256(data).digest() + END)
    stream.flush()


def private_base(destination=None):
    if destination is None:
        base = Path(tempfile.gettempdir()).resolve() / f"ssh-clipboard-{os.getuid()}"
        base.mkdir(mode=0o700, exist_ok=True)
        info = base.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ClipError("The clipboard staging directory is not private.")
    else:
        base = Path(destination).resolve(strict=True)
        if not base.is_dir():
            raise ClipError("The destination must be an existing folder.")
    return base


def private_folder(destination=None):
    """Never reuse a transfer directory. Publish its name only after verification."""
    return Path(tempfile.mkdtemp(dir=private_base(destination), prefix="clip-"))


def _end(stream):
    if stream.read(len(END)) != END or stream.read(1):
        raise ClipError("Missing end marker or unexpected trailing data.")


def receive(stream, destination=None):
    if stream.read(len(MAGIC)) != MAGIC:
        raise ClipError("No compatible response. Check SSH and the Mac installation.")
    header = stream.readline(MAX_MANIFEST + 1)
    if len(header) > MAX_MANIFEST or not header.endswith(b"\n"):
        raise ClipError("Invalid transfer header.")
    try:
        entries = json.loads(header.decode("utf-8"))
        validate(entries)
    except (ValueError, RecursionError) as exc:
        raise ClipError("Invalid transfer metadata.") from exc
    kind, _, size = entries[0]
    if kind in ("png", "text"):
        data = stream.read(size)
        if len(data) != size or stream.read(32) != hashlib.sha256(data).digest():
            raise ClipError("Invalid clipboard data checksum.")
        _end(stream)
        check_data(kind, data)
        return Payload(kind, data)

    folder = private_folder(destination)
    roots = []
    try:
        for entry, name, size in entries:
            path = folder / PurePosixPath(name)
            if "/" not in name:
                roots.append(path)
            if entry == "dir":
                path.mkdir(mode=0o700)
                continue
            with path.open("xb") as dest:
                os.fchmod(dest.fileno(), 0o600)
                digest = _transfer(stream, dest, size)
            if stream.read(32) != digest:
                raise ClipError("File checksum mismatch.")
        _end(stream)
        return Payload("files", paths=tuple(roots), folder=folder)
    except BaseException:
        shutil.rmtree(folder)
        raise
