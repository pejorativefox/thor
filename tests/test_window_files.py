"""Saving, closing and recovering documents in a real window (display)."""

import os

import pytest

from conftest import pump, pump_until
from thor import autoreload, fileio
from thor.project import session
from thor.window_files import CANCEL, DISCARD, SAVE


def _type(tab, text):
    tab.get_document().insert_at_cursor(text)


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "a.txt").write_text("one\ntwo\nthree\n")
    return folder


def test_close_modified_tab_asks(gtk, make_window, project):
    window = make_window(project)
    path = project / "a.txt"
    tab = window.open_file(str(path))
    _type(tab, "X")
    window.answers = [CANCEL]
    assert window.request_close_tab(tab) is False
    assert window.get_active_tab() is tab
    window.answers = [SAVE]
    assert window.request_close_tab(tab) is True
    assert path.read_text() == "Xone\ntwo\nthree\n"

    tab = window.open_file(str(path))
    _type(tab, "Y")
    window.answers = [DISCARD]
    assert window.request_close_tab(tab) is True
    assert path.read_text() == "Xone\ntwo\nthree\n"


def test_close_clean_or_emptied_untitled_does_not_ask(gtk, make_window, project):
    window = make_window(project)
    assert window.request_close_tab(window.open_file(str(project / "a.txt")))
    tab = window.create_tab()
    _type(tab, "x")
    tab.get_document().set_text("")
    assert window.request_close_tab(tab)
    assert window.asked == []


def test_failed_save_is_shown_and_keeps_tab_open(gtk, make_window, project, monkeypatch):
    window = make_window(project)
    tab = window.open_file(str(project / "a.txt"))
    _type(tab, "X")

    def full(*_a, **_k):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(fileio, "write_atomic", full)
        window.answers = [SAVE]
        assert window.request_close_tab(tab) is False
    assert "No space left" in tab.get_message()
    assert tab.get_document().get_modified()
    assert window.save_tab(tab) is True
    assert tab.get_message() is None


def test_unreadable_file_cannot_be_saved_over(gtk, make_window, project):
    path = project / "data.bin"
    path.write_bytes(b"\0\1\2")
    window = make_window(project)
    tab = window.open_file(str(path))
    assert "binary" in tab.get_message()
    assert tab.get_view().get_editable() is False
    assert window.save_tab(tab) is False
    assert path.read_bytes() == b"\0\1\2"


def test_unencodable_character_offers_utf8(gtk, make_window, project):
    path = project / "latin.txt"
    path.write_bytes(b"caf\xe9\n")
    window = make_window(project)
    tab = window.open_file(str(path))
    _type(tab, "\u4e16")
    assert window.save_tab(tab) is False
    assert path.read_bytes() == b"caf\xe9\n"
    tab._infobar.response(0)
    assert path.read_text("utf-8") == "\u4e16caf\u00e9\n"


def test_switching_tabs_does_not_invent_a_conflict(gtk, make_window, project):
    (project / "b.txt").write_text("b")
    window = make_window(project)
    tab = window.open_file(str(project / "a.txt"))
    other = window.open_file(str(project / "b.txt"))
    _type(tab, "X")
    for active in (tab, other, tab):
        window.set_active_tab(active)
        pump(gtk)
    assert window.save_tab(tab) is True
    assert window.asked == []


def test_real_conflict_asks_before_overwriting(gtk, make_window, project):
    path = project / "a.txt"
    window = make_window(project)
    tab = window.open_file(str(path))
    _type(tab, "X")
    path.write_text("changed elsewhere")
    os.utime(path, (1, 1))
    window.answers = [CANCEL]
    assert window.save_tab(tab) is False
    assert path.read_text() == "changed elsewhere"
    window.answers = [SAVE]
    assert window.save_tab(tab) is True


def test_external_change_reloads_clean_tab_exactly(gtk, make_window, project):
    path = project / "a.txt"
    window = make_window(project)
    tab = window.open_file(str(path))
    pump(gtk, 0.1)
    path.write_bytes(b"new\r\ncontent\r\n")
    document = tab.get_document()
    pump_until(gtk, lambda: document.text() == "new\r\ncontent\r\n")
    _type(tab, "")
    document.set_modified(True)
    assert window.save_tab(tab)
    assert path.read_bytes() == b"new\r\ncontent\r\n"


def test_typing_is_backed_up_and_survives_a_crash(gtk, make_window, project, monkeypatch):
    monkeypatch.setattr("thor.window_state.BACKUP_INTERVAL_MS", 50)
    window = make_window(project)
    tab = window.open_file(str(project / "a.txt"))
    pump(gtk, 0.7)  # let the session save from opening the tab pass
    tab.get_document().goto_line(2, 3)
    _type(tab, "UNSAVED")
    pump_until(gtk, lambda: session.all_backed_up(str(project), window))

    # No close handler has run: this is what a crash leaves behind.
    recovered = make_window(project)
    assert session.restore_into_window(recovered, str(project))
    document = recovered.get_active_document()
    assert document.text() == "one\ntwo\nthrUNSAVEDee\n"
    assert document.get_modified()
    cursor = document.get_iter_at_mark(document.get_insert())
    assert (cursor.get_line(), cursor.get_line_offset()) == (2, 10)
    assert (project / "a.txt").read_text() == "one\ntwo\nthree\n"


def test_restored_edit_does_not_silently_overwrite_newer_file(gtk, make_window, project):
    path = project / "a.txt"
    window = make_window(project)
    _type(window.open_file(str(path)), "X")
    window.save_session_now()
    path.write_text("newer")
    os.utime(path, (5, 5))
    autoreload._baselines.clear()
    recovered = make_window(project)
    session.restore_into_window(recovered, str(project))
    recovered.answers = [CANCEL]
    assert recovered.save_active_tab() is False
    assert path.read_text() == "newer"


def test_window_close_prompt_tells_the_truth(gtk, make_window, project):
    window = make_window(project)
    _type(window.open_file(str(project / "a.txt")), "X")
    window.answers = [CANCEL]
    assert window._on_delete_event() is True
    assert "come back when you reopen" in window.asked[0]

    loose = make_window()  # no folder: nothing is backed up
    _type(loose.open_file(str(project / "a.txt")), "X")
    loose.answers = [CANCEL, SAVE]
    assert loose._on_delete_event() is True
    assert "will be lost" in loose.asked[0]
    assert loose._on_delete_event() is False
    assert (project / "a.txt").read_text().startswith("X")


def test_backups_are_private(gtk, make_window, project):
    window = make_window(project)
    _type(window.open_file(str(project / "a.txt")), "secret")
    window.save_session_now()
    folder = session.unsaved_dir_for_root(str(project))
    [name] = os.listdir(folder)
    assert os.stat(os.path.join(folder, name)).st_mode & 0o077 == 0


def test_editorconfig_applies_on_save(gtk, make_window, project):
    (project / ".editorconfig").write_text(
        "root = true\n[*]\ntrim_trailing_whitespace = true\ninsert_final_newline = true\n"
        "end_of_line = crlf\nindent_style = tab\ntab_width = 3\n")
    path = project / "c.txt"
    path.write_text("a  \nb\t\nc")
    window = make_window(project)
    tab = window.open_file(str(path))
    assert tab.get_view().get_tab_width() == 3
    assert not tab.get_view().get_insert_spaces_instead_of_tabs()
    assert window.save_tab(tab)
    assert path.read_bytes() == b"a\r\nb\r\nc\r\n"


def test_replace_all_is_one_undo_step(gtk, make_window, project):
    window = make_window(project)
    tab = window.open_file(str(project / "a.txt"))
    document = tab.get_document()
    finder = window._thor_find_mgr
    finder.show("t", replace=True)
    finder.bar.replace_entry.set_text("TT")
    assert finder.replace_all() == 2
    assert document.text() == "one\nTTwo\nTThree\n"
    document.undo()
    assert document.text() == "one\ntwo\nthree\n"
    finder._on_query_changed()
    finder.replace_current()
    assert document.text() == "one\nTTwo\nthree\n"


def test_replace_beyond_display_limits(gtk, make_window, project):
    (project / "many.txt").write_text("x\n" * 6000)
    window = make_window(project)
    tab = window.open_file(str(project / "many.txt"))
    finder = window._thor_find_mgr
    finder.show("x", replace=True)
    finder.bar.replace_entry.set_text("yy")
    assert finder.replace_all() == 6000
    assert tab.get_document().text() == "yy\n" * 6000
    tab.get_document().undo()
    assert tab.get_document().text() == "x\n" * 6000


def test_statusbar_and_live_settings(gtk, make_window, project):
    from thor import settings

    window = make_window(project)
    tab = window.open_file(str(project / "a.txt"))
    pump(gtk)
    labels = window._thor_statusbar.labels
    assert labels["position"].get_text() == "Ln 1, Col 1"
    tab.get_document().goto_line(1, 2)
    assert labels["position"].get_text() == "Ln 2, Col 3"
    assert labels["encoding"].get_text() == "UTF-8"

    prefs = window.open_file(settings.ensure_file())
    prefs.get_document().set_text('[editor]\ntab_width = 7\n[appearance]\ntheme = "atom-one-light"\n')
    assert window.save_tab(prefs)
    assert tab.get_view().get_tab_width() == 7
    assert tab.get_document().get_style_scheme().get_id() == "atom-one-light"
    window.toggle_statusbar()
    assert not window._thor_statusbar.get_visible()


def test_find_in_files_panel(gtk, make_window, project):
    window = make_window(project)
    _type(window.open_file(str(project / "a.txt")), "needle ")
    panel = window._thor_search_panel
    panel.entry.set_text("NEEDLE")
    panel.run()
    pump_until(gtk, lambda: panel.status.get_text() == "1 in 1 files")
    panel.case.set_active(True)
    pump_until(gtk, lambda: panel.status.get_text() == "No results")


def test_every_palette_command_resolves(gtk, make_window, project):
    from thor import commands
    from thor.keys import Gdk

    window = make_window(project)
    window.open_file(str(project / "a.txt"))
    listed = commands.get_commands(window)
    labels = [c["label"] for c in listed]
    assert len(labels) == len(set(labels))
    assert {"Go to Line…", "Theme: Atom One Light", "Find and Replace"} <= set(labels)
    for _label, shortcut in commands.SHORTCUTS:
        assert Gdk.keyval_from_name(commands._parse(shortcut)[0]) != Gdk.KEY_VoidSymbol


def test_theme_change_recolours_existing_highlights(gtk, make_window, project):
    from thor import theme

    window = make_window(project)
    tab = window.open_file(str(project / "a.txt"))
    window._thor_find_mgr.show("two")
    pump(gtk, 0.6)
    table = tab.get_document().get_tag_table()
    before = table.lookup("thor-find-match").get_property("background-rgba").to_string()
    window.set_theme("atom-one-light")
    after = table.lookup("thor-find-match").get_property("background-rgba").to_string()
    assert theme.colors() is theme.LIGHT
    assert before != after


def test_word_ticks_sit_beside_the_scrollbar(gtk, make_window, project):
    window = make_window(project)
    tab = window.open_file(str(project / "a.txt"))
    [record] = [r for r in window._thor_occurrences_manager._tracked.values()
                if r["doc"] is tab.get_document()]
    assert record["strip"].get_parent() is tab._scrolled.get_parent()


def test_python_files_use_python_3(gtk, make_window, project):
    (project / "x.py").write_text("print(1)\n")
    window = make_window(project)
    document = window.open_file(str(project / "x.py")).get_document()
    assert document.get_language().get_id() == "python3"


def test_crashed_window_without_folder_comes_back(gtk, make_window, project, monkeypatch):
    window = make_window()
    _type(window.open_file(str(project / "a.txt")), "X")
    _type(window.create_tab(), "note")
    with monkeypatch.context() as patch:
        patch.setattr(os, "getpid", lambda: 2**22 + 1)  # no such process
        assert window.save_session_now()
    root = session.claim_crashed()
    assert session.claim_crashed() == root  # still ours until dealt with
    recovered = make_window()
    assert session.restore_into_window(recovered, root)
    assert [d.text() for d in recovered.get_documents()] == ["Xone\ntwo\nthree\n", "note"]
    recovered.answers = [DISCARD]
    assert recovered._on_delete_event() is False
    recovered.save_session_now()  # teardown saves again
    window._close_confirmed = True
    assert session.claim_crashed() is None


def test_running_window_is_not_claimed(gtk, make_window, project, monkeypatch):
    window = make_window()
    _type(window.open_file(str(project / "a.txt")), "X")
    window.save_session_now()
    monkeypatch.setattr(session, "_is_running", lambda _pid: True)
    assert session.claim_crashed() is None


def test_saving_everything_removes_the_loose_backup(gtk, make_window, project):
    window = make_window()
    tab = window.open_file(str(project / "a.txt"))
    _type(tab, "X")
    window.save_session_now()
    assert window.save_tab(tab)
    window.save_session_now()
    assert session.claim_crashed() is None


def test_opening_a_file_replaces_the_blank_tab(gtk, make_window, project):
    window = make_window(project)
    window.create_tab()
    window.open_file(str(project / "a.txt"))
    assert [d.is_untitled() for d in window.get_documents()] == [False]
    typed = window.create_tab()
    _type(typed, "x")
    (project / "b.txt").write_text("b")
    window.open_file(str(project / "b.txt"))
    assert len(window.get_documents()) == 3
