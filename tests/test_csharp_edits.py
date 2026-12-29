"""Workspace edits, quick-fix requests and hover in a real window (display)."""

import types

import pytest

from conftest import pump
from thor import csharp
from thor.csharp import intelligence as intel
from thor.csharp.roslyn import file_uri


def _insert(line, char, text):
    at = {"line": line, "character": char}
    return {"range": {"start": at, "end": at}, "newText": text}


def _edit(path, *edits):
    return {"textDocument": {"uri": file_uri(str(path))}, "edits": list(edits)}


@pytest.fixture
def manager(gtk, make_window, tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "A.cs").write_bytes(b"one\r\ntwo\r\n")
    (folder / "B.cs").write_text("class B\n{\n}\n")
    window = make_window(folder)
    window.open_file(str(folder / "B.cs"))
    manager = csharp.CSharpManager(window=window, initial_folder=str(folder))
    manager.output = types.SimpleNamespace(
        set_status=lambda text: setattr(manager, "status", text))
    manager.folder = folder
    return manager


def _text(manager, name):
    return next(d for d in manager.window.get_documents()
                if d.get_path() == str(manager.folder / name)).text()


def test_edit_of_unopened_file_lands_in_the_right_place(manager):
    path = manager.folder / "A.cs"
    assert manager._apply_workspace_edit({"documentChanges": [_edit(path, _insert(1, 0, "X"))]})
    assert _text(manager, "A.cs") == "one\r\nXtwo\r\n"
    assert path.read_bytes() == b"one\r\ntwo\r\n"  # the user decides about saving
    assert manager.window.get_unsaved_documents()


def test_several_edits_to_one_file(manager):
    path = manager.folder / "B.cs"
    edit = {"documentChanges": [_edit(path, _insert(0, 7, "1")), _edit(path, _insert(2, 0, "2"))]}
    assert manager._apply_workspace_edit(edit)
    assert _text(manager, "B.cs") == "class B1\n{\n2}\n"


def test_edit_can_create_a_file(manager):
    path = manager.folder / "New.cs"
    create = {"kind": "create", "uri": file_uri(str(path))}
    assert manager._apply_workspace_edit(
        {"documentChanges": [create, _edit(path, _insert(0, 0, "class New;"))]})
    assert _text(manager, "New.cs") == "class New;"


@pytest.mark.parametrize("first", [
    {"kind": "delete", "uri": "file:///x.cs"},
    {"textDocument": {"uri": "file:///missing/x.cs"}, "edits": []},
])
def test_edit_that_cannot_be_completed_changes_nothing(manager, first):
    edit = {"documentChanges": [first, _edit(manager.folder / "B.cs", _insert(0, 0, "X"))]}
    assert manager._apply_workspace_edit(edit) is False
    assert _text(manager, "B.cs") == "class B\n{\n}\n"
    assert "Not applied" in manager.status


def test_create_never_replaces_a_file(manager):
    path = manager.folder / "A.cs"
    assert not manager._apply_workspace_edit(
        {"documentChanges": [{"kind": "create", "uri": file_uri(str(path))}]})
    assert path.read_bytes() == b"one\r\ntwo\r\n"


def test_unknown_text_yields_no_offsets():
    edit = {"changes": {"file:///a.cs": [_insert(3, 0, "X")]}}
    assert intel.workspace_edit_to_ops(edit, {}) == {}


def test_quick_fix_request_carries_a_range(manager, monkeypatch):
    sent = []
    monkeypatch.setattr(manager, "_roslyn_ready", lambda: True)
    monkeypatch.setattr(manager.roslyn, "request", lambda method, params, _cb: sent.append(params))
    path = str(manager.folder / "B.cs")
    manager._on_code_action_request(None, path, 0, 6)
    at = {"line": 0, "character": 6}
    assert sent[0]["range"] == {"start": at, "end": at}
    document = manager._find_doc(path)
    document.select_range(document.get_start_iter(), document.get_iter_at_line(1))
    manager._on_code_action_request(None, path, 1, 0)
    assert sent[1]["range"] == {"start": {"line": 0, "character": 0},
                                "end": {"line": 1, "character": 0}}


def test_hover_asks_once_per_word_then_shows_the_answer(gtk, manager):
    from thor.csharp.views import ViewTracker

    pump(gtk, 0.1)
    view, asked = manager.window.get_active_view(), []
    document = view.get_buffer()
    tracker = ViewTracker()
    tracker.connect("hover-request", lambda _t, _path, line, char: asked.append((line, char)))
    tip = types.SimpleNamespace(text=None)
    tip.set_text = lambda text: setattr(tip, "text", text)

    def query(offset):
        box = view.get_iter_location(document.get_iter_at_offset(offset))
        x, y = view.buffer_to_window_coords(gtk.TextWindowType.WIDGET, box.x + 1, box.y + 2)
        return tracker._on_query_tooltip(view, x, y, False, tip, document)

    assert query(2) is False and query(3) is False
    assert asked == [(0, 0)]
    tracker.show_hover_text("a class", tracker.last_hover_seq())
    assert query(3) is True and tip.text == "a class"
    assert query(5) is False  # the space between words
    query(6)
    tracker.show_hover_text("late", tracker.last_hover_seq() - 1)
    assert query(6) is False
