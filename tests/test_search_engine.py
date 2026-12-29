"""Project search engine, go-to-line parsing and branch lookup (headless)."""

import pytest

from thor.gotoline import parse_position
from thor.search.engine import Query, search, search_text
from thor.statusbar import git_branch


def _search(root, text, **options):
    return {r.relpath: [(m.line, m.column) for m in r.matches]
            for r in search(str(root), Query(text, **options))}


def test_search_files(tmp_path):
    (tmp_path / "a.txt").write_text("Foo\r\nfoobar foo\r\n")
    (tmp_path / "bin").write_bytes(b"foo\0")
    (tmp_path / "latin").write_bytes(b"\xe9 foo")
    assert _search(tmp_path, "foo") == {"a.txt": [(0, 0), (1, 0), (1, 7)], "latin": [(0, 2)]}
    assert _search(tmp_path, "foo", case_sensitive=True)["a.txt"] == [(1, 0), (1, 7)]
    assert _search(tmp_path, "foo", whole_word=True)["a.txt"] == [(0, 0), (1, 7)]
    assert _search(tmp_path, r"o+b", regex=True) == {"a.txt": [(1, 1)]}
    assert _search(tmp_path, "o+b") == {}


def test_unsaved_text_wins_and_cancel_stops(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("old")
    query = Query("new")
    assert len(list(search(str(tmp_path), query, {str(path): "new"}))) == 1
    assert list(search(str(tmp_path), query, {str(path): "new"}, lambda: True)) == []


def test_preview_marks_the_match_in_long_and_indented_lines():
    for line in ("    indented needle", "x" * 5000 + "needle" + "y" * 5000):
        [match] = search_text(line, Query("needle").compile(), 10)
        assert match.preview[match.start:match.end] == "needle"
        assert len(match.preview) <= 200


@pytest.mark.parametrize("text, expected", [
    ("12", (11, 0)), (" 3:4 ", (2, 3)), ("0", (0, 0)), ("", None), ("a", None), ("1:", None),
])
def test_parse_position(text, expected):
    assert parse_position(text) == expected


def test_git_branch(tmp_path):
    assert git_branch(None) is None
    (tmp_path / ".git").mkdir()
    head = tmp_path / ".git" / "HEAD"
    head.write_text("ref: refs/heads/feature/x\n")
    (tmp_path / "sub").mkdir()
    assert git_branch(str(tmp_path / "sub")) == "feature/x"
    head.write_text("0123456789abcdef\n")
    assert git_branch(str(tmp_path)) == "01234567"
