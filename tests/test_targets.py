"""Turning command-line arguments into folders, files and positions."""

import os
import tempfile

import pytest

from thor.targets import _resolve_initial_target_with_lines


def test_resolve_initial_target_out_of_tree_with_client_cwd():
    with tempfile.TemporaryDirectory() as client_dir:
        out_file = os.path.join(client_dir, "out_of_tree.cs")
        with open(out_file, "w") as f:
            f.write("// out of tree")

        # Passing relative file path with client cwd
        folder, files, lines = _resolve_initial_target_with_lines(
            ["thor", "+15:3", "out_of_tree.cs"],
            cwd=client_dir,
        )
        assert folder is None
        assert files == [out_file]
        assert lines == {out_file: (15, 3)}

        # Passing file:line:col path
        folder, files, lines = _resolve_initial_target_with_lines(
            ["thor", f"{out_file}:35:5"],
            cwd="/some/other/cwd",
        )
        assert folder is None
        assert files == [out_file]
        assert lines == {out_file: (35, 5)}

        # Passing absolute file path without line
        folder, files, lines = _resolve_initial_target_with_lines(
            ["thor", out_file],
            cwd="/some/other/cwd",
        )
        assert folder is None
        assert files == [out_file]


def test_resolve_initial_target_non_existent_file_extension():
    folder, files, lines = _resolve_initial_target_with_lines(
        ["thor", "/tmp/non_existent_file.cs"]
    )
    assert folder is None
    assert files == [os.path.abspath("/tmp/non_existent_file.cs")]


@pytest.mark.parametrize("argument, position", [
    ("foo.cs", None), ("foo.cs:10", (10, None)), ("foo.cs:10:5", (10, 5)),
    ("foo.cs(10)", (10, None)), ("foo.cs(10,5)", (10, 5)), ("foo.cs(10:5)", (10, 5)),
])
def test_position_suffixes(tmp_path, argument, position):
    _folder, files, positions = _resolve_initial_target_with_lines(
        ["thor", argument], cwd=str(tmp_path))
    path = str(tmp_path / "foo.cs")
    assert files == [path]
    assert positions == ({path: position} if position else {})


def test_existing_name_with_colon_is_not_split(tmp_path):
    path = tmp_path / "log:12"
    path.write_text("")
    assert _resolve_initial_target_with_lines(["thor", str(path)]) == (None, [str(path)], {})


def test_new_file_needs_no_extension(tmp_path):
    folder, files, _ = _resolve_initial_target_with_lines(["thor", "Makefile"], cwd=str(tmp_path))
    assert (folder, files) == (None, [str(tmp_path / "Makefile")])
