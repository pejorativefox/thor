# -*- coding: utf-8 -*-
"""Text file loading and saving (GTK-free).

This is the only place that turns bytes on disk into editor text and back.
The rule it enforces: *a file that Thor opened and saved without edits must
be byte-for-byte identical*, and a file Thor could not read faithfully must
never be written.

- Encoding: BOM, then UTF-8, then Windows-1252/Latin-1. The encoding found
  on load is the one used on save.
- Line endings: text is kept exactly as read. When a file is consistently
  CRLF, lines typed in the editor are converted to CRLF on save.
- Writes are atomic (temp file + rename) and follow symlinks, keep mode,
  ownership and extended attributes, and respect the umask for new files.
"""

from __future__ import annotations

import codecs
import errno
import logging
import os
import re
import stat
import tempfile
from dataclasses import dataclass

logger = logging.getLogger(__name__)

#: Largest file Thor opens. Loading is synchronous and GtkTextBuffer gets
#: sluggish well before this.
MAX_LOAD_BYTES = 20 * 1024 * 1024

LF, CRLF, CR = "\n", "\r\n", "\r"
NEWLINE_NAMES = {LF: "LF", CRLF: "CRLF", CR: "CR"}

# UTF-32-LE starts with the UTF-16-LE BOM, so it has to be tried first.
_BOMS = (
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)
_BARE_LF = re.compile(r"(?<!\r)\n")


class FileLoadError(Exception):
    """The file cannot be shown faithfully. ``str()`` is user-facing."""


class FileSaveError(Exception):
    """The file was not written. ``str()`` is user-facing."""

    #: True when saving as UTF-8 instead would succeed.
    encoding_problem = False


class EncodingSaveError(FileSaveError):
    encoding_problem = True


@dataclass(frozen=True)
class TextFormat:
    """How a document's text maps to bytes."""

    encoding: str = "utf-8"
    bom: bytes = b""
    newline: str = LF

    @property
    def label(self) -> str:
        name = {"cp1252": "Windows-1252", "latin-1": "ISO-8859-1"}.get(
            self.encoding, self.encoding.upper())
        return f"{name} BOM" if self.bom and self.encoding == "utf-8" else name


def _decode(data: bytes) -> tuple[str, str, bytes]:
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            try:
                text = data[len(bom):].decode(encoding)
            except UnicodeDecodeError as e:
                raise FileLoadError(f"The file is not valid {encoding.upper()}.") from e
            if "\0" in text:
                raise FileLoadError("This looks like a binary file.")
            return text, encoding, bom
    if b"\0" in data:
        raise FileLoadError("This looks like a binary file.")
    for encoding in ("utf-8", "cp1252"):
        try:
            return data.decode(encoding), encoding, b""
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1"), "latin-1", b""  # total: never fails


def detect_newline(text: str) -> str:
    """The file's line ending; LF for mixed files so save leaves them alone."""
    crlf = text.count(CRLF)
    lf = text.count(LF) - crlf
    cr = text.count(CR) - crlf
    if crlf and not lf and not cr:
        return CRLF
    if cr and not lf and not crlf:
        return CR
    return LF


def decode_text(data: bytes) -> tuple[str, TextFormat]:
    """Decode file bytes. Raises :class:`FileLoadError` for binary data."""
    if len(data) > MAX_LOAD_BYTES:
        raise FileLoadError(too_large_message(len(data)))
    text, encoding, bom = _decode(data)
    return text, TextFormat(encoding, bom, detect_newline(text))


def encode_text(text: str, fmt: TextFormat) -> bytes:
    """Encode editor text for disk. Raises :class:`EncodingSaveError`."""
    if fmt.newline == CRLF:
        text = _BARE_LF.sub(CRLF, text)
    elif fmt.newline == CR:
        text = text.replace(CRLF, CR).replace(LF, CR)
    try:
        return fmt.bom + text.encode(fmt.encoding)
    except UnicodeEncodeError as e:
        char = text[e.start]
        raise EncodingSaveError(
            f"“{char}” cannot be written in this file's encoding ({fmt.label})."
        ) from e


def too_large_message(size: int) -> str:
    return (f"The file is {size / 1048576:.0f} MB; "
            f"Thor opens files up to {MAX_LOAD_BYTES // 1048576} MB.")


def _reason(e: OSError) -> str:
    return e.strerror or str(e)


def read_text(path: str) -> tuple[str, TextFormat]:
    """Read *path*. A missing file is an empty new document.

    Raises :class:`FileLoadError` when the content can't be represented.
    """
    try:
        with open(path, "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise FileLoadError("Not a regular file.")
            if info.st_size > MAX_LOAD_BYTES:
                raise FileLoadError(too_large_message(info.st_size))
            data = f.read(MAX_LOAD_BYTES + 1)
    except FileNotFoundError:
        return "", TextFormat()
    except OSError as e:
        raise FileLoadError(f"{_reason(e)}.") from e
    return decode_text(data)


# -- writing ----------------------------------------------------------------

def _fsync_dir(directory: str) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        logger.debug("dir fsync failed for %s", directory, exc_info=True)
    finally:
        os.close(fd)


def _copy_metadata(fd: int, target: str, info: os.stat_result) -> bool:
    """Copy owner, xattrs (ACLs included) and mode; False if owner can't be kept."""
    made = os.fstat(fd)
    if (made.st_uid, made.st_gid) != (info.st_uid, info.st_gid):
        try:
            os.fchown(fd, info.st_uid, info.st_gid)
        except OSError:
            return False
    try:
        for name in os.listxattr(target):
            try:
                os.setxattr(fd, name, os.getxattr(target, name))
            except OSError:
                logger.debug("xattr %s not copied for %s", name, target, exc_info=True)
    except OSError:
        logger.debug("xattrs unavailable for %s", target, exc_info=True)
    os.fchmod(fd, stat.S_IMODE(info.st_mode))
    return True


def _write_in_place(target: str, data: bytes) -> None:
    with open(target, "r+b") as f:
        f.write(data)
        f.truncate()
        f.flush()
        os.fsync(f.fileno())


def write_atomic(path: str, data: bytes, *, mode: int | None = None,
                 fsync: bool = True) -> None:
    """Write *data* to *path*, following symlinks. Raises ``OSError``.

    ``mode`` sets permissions explicitly (private state files); by default
    an existing file keeps its own and a new one follows the umask.

    Files with several hard links, an owner we cannot reproduce, or a
    directory we cannot create files in are rewritten in place, because a
    rename would detach the links or change the owner.
    """
    target = os.path.realpath(path)
    try:
        info = os.stat(target)
    except FileNotFoundError:
        info = None
    if info is not None:
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "Not a regular file", target)
        # rename() ignores the file's own permissions, so check explicitly.
        if not os.access(target, os.W_OK):
            raise PermissionError(errno.EACCES, "The file is read-only", target)
        if info.st_nlink > 1:
            _write_in_place(target, data)
            return
    directory = os.path.dirname(target)
    tmp = os.path.join(directory, f".{os.path.basename(target)[:64]}.{os.getpid()}.thor-tmp")
    try:
        # os.open (unlike mkstemp) lets the umask decide a new file's mode.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC,
                     0o666 if mode is None else mode)
    except FileExistsError:
        # Left over from a crashed process that had our pid.
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".thor-", suffix=".thor-tmp")
        if info is None and mode is None:
            os.fchmod(fd, 0o644)
    except PermissionError:
        if info is None:
            raise
        _write_in_place(target, data)
        return
    try:
        with os.fdopen(fd, "wb") as f:
            keep = True
            if info is not None and mode is None:
                keep = _copy_metadata(f.fileno(), target, info)
            if keep:
                f.write(data)
                f.flush()
                if fsync:
                    os.fsync(f.fileno())
        if keep:
            os.replace(tmp, target)
        else:
            os.unlink(tmp)
            _write_in_place(target, data)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    if fsync:
        _fsync_dir(directory)


def write_text(path: str, text: str, fmt: TextFormat) -> None:
    """Encode and write. Raises :class:`FileSaveError`; the file is untouched."""
    data = encode_text(text, fmt)
    try:
        write_atomic(path, data)
    except OSError as e:
        raise FileSaveError(f"{_reason(e)}.") from e


__all__ = [
    "CR", "CRLF", "LF", "MAX_LOAD_BYTES", "NEWLINE_NAMES",
    "EncodingSaveError", "FileLoadError", "FileSaveError", "TextFormat",
    "decode_text", "detect_newline", "encode_text", "read_text",
    "write_atomic", "write_text",
]
