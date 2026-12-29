"""Loading and saving must never lose or alter data (headless)."""

import os
import stat

import pytest

from thor import fileio
from thor.fileio import FileLoadError, FileSaveError


def _roundtrip(path):
    text, fmt = fileio.read_text(str(path))
    fileio.write_text(str(path), text, fmt)
    return text, fmt


@pytest.mark.parametrize("data, encoding", [
    (b"plain\n", "utf-8"),
    ("caf\u00e9\n".encode(), "utf-8"),
    (b"\xef\xbb\xbfwith bom\r\n", "utf-8"),
    (b"caf\xe9\n", "cp1252"),
    (b"undefined in cp1252: \x81\n", "latin-1"),
    ("wide \u20ac\r\n".encode("utf-16"), "utf-16-le"),
    ("wide".encode("utf-32"), "utf-32-le"),
    (b"", "utf-8"),
    (b"no final newline", "utf-8"),
    (b"a\r\nb\r\n", "utf-8"),
    (b"mixed\r\nendings\n", "utf-8"),
    (b"old\rmac\r", "utf-8"),
])
def test_open_and_save_is_byte_identical(tmp_path, data, encoding):
    path = tmp_path / "f.txt"
    path.write_bytes(data)
    _text, fmt = _roundtrip(path)
    assert fmt.encoding == encoding
    assert path.read_bytes() == data


def test_typed_lines_follow_crlf_file():
    text, fmt = fileio.decode_text(b"a\r\nb\r\n")
    assert fileio.encode_text(text + "typed\n", fmt) == b"a\r\nb\r\ntyped\r\n"


@pytest.mark.parametrize("data", [b"\x7fELF\0\0", "x".encode("utf-16-le")])
def test_binary_refused(tmp_path, data):
    path = tmp_path / "bin"
    path.write_bytes(data)
    with pytest.raises(FileLoadError, match="binary"):
        fileio.read_text(str(path))


def test_too_large_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(fileio, "MAX_LOAD_BYTES", 10)
    path = tmp_path / "big"
    path.write_bytes(b"x" * 11)
    with pytest.raises(FileLoadError, match="MB"):
        fileio.read_text(str(path))


def test_missing_is_new_and_directory_refused(tmp_path):
    assert fileio.read_text(str(tmp_path / "new"))[0] == ""
    with pytest.raises(FileLoadError):
        fileio.read_text(str(tmp_path))


def test_unencodable_text_refused_and_file_kept(tmp_path):
    path = tmp_path / "latin"
    path.write_bytes(b"caf\xe9")
    text, fmt = fileio.read_text(str(path))
    with pytest.raises(FileSaveError) as info:
        fileio.write_text(str(path), text + "\u4e16", fmt)
    assert info.value.encoding_problem
    assert path.read_bytes() == b"caf\xe9"


def test_new_file_respects_umask(tmp_path):
    old = os.umask(0o027)
    try:
        fileio.write_atomic(str(tmp_path / "n"), b"x")
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / "n").stat().st_mode) == 0o640


def test_existing_mode_kept(tmp_path):
    path = tmp_path / "script"
    path.write_bytes(b"x")
    path.chmod(0o751)
    fileio.write_atomic(str(path), b"y")
    assert stat.S_IMODE(path.stat().st_mode) == 0o751
    assert path.read_bytes() == b"y"


def test_symlink_followed(tmp_path):
    real = tmp_path / "real"
    real.write_bytes(b"old")
    link = tmp_path / "link"
    link.symlink_to("real")
    fileio.write_atomic(str(link), b"new")
    assert link.is_symlink()
    assert real.read_bytes() == b"new"


def test_dangling_symlink_creates_target(tmp_path):
    link = tmp_path / "link"
    link.symlink_to("target")
    fileio.write_atomic(str(link), b"new")
    assert link.is_symlink() and (tmp_path / "target").read_bytes() == b"new"


def test_hard_links_stay_linked(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    one.write_bytes(b"a longer original")
    os.link(one, two)
    fileio.write_atomic(str(one), b"short")
    assert two.read_bytes() == b"short"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")
def test_read_only_file_refused(tmp_path):
    path = tmp_path / "ro"
    path.write_bytes(b"keep")
    path.chmod(0o444)
    with pytest.raises(FileSaveError, match="read-only"):
        fileio.write_text(str(path), "x", fileio.TextFormat())
    assert path.read_bytes() == b"keep"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")
def test_writable_file_in_read_only_directory(tmp_path):
    directory = tmp_path / "d"
    directory.mkdir()
    path = directory / "f"
    path.write_bytes(b"old")
    directory.chmod(0o555)
    try:
        fileio.write_atomic(str(path), b"new")
    finally:
        directory.chmod(0o755)
    assert path.read_bytes() == b"new"


def test_failed_write_leaves_original_and_no_temp(tmp_path, monkeypatch):
    path = tmp_path / "f"
    path.write_bytes(b"original")

    def fail(*_a):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(fileio.os, "replace", fail)
    with pytest.raises(FileSaveError, match="No space"):
        fileio.write_text(str(path), "new", fileio.TextFormat())
    assert path.read_bytes() == b"original"
    assert os.listdir(tmp_path) == ["f"]
