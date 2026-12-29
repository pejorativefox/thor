# -*- coding: utf-8 -*-
"""Find in Files (Ctrl+Shift+F): a bottom panel over ``search.engine``."""

from __future__ import annotations

import logging
import re
import threading

from ..project import session
from .engine import MAX_MATCHES, Query, search

logger = logging.getLogger(__name__)

try:
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk, Pango  # type: ignore
except (ImportError, ValueError):  # headless
    GLib = Gtk = Pango = None  # type: ignore

_COL_MARKUP, _COL_PATH, _COL_LINE, _COL_COLUMN = range(4)


def _markup(match) -> str:
    text = match.preview
    before, hit, after = text[:match.start], text[match.start:match.end], text[match.end:]
    escape = GLib.markup_escape_text
    return (f"<span alpha='55%'>{match.line + 1}</span>  "
            f"{escape(before)}<b>{escape(hit)}</b>{escape(after)}")


if Gtk is not None:

    class SearchPanel(Gtk.Box):
        def __init__(self, window) -> None:
            super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self._window = window
            self._cancel: threading.Event | None = None
            self._matches = self._files = 0

            self.entry = Gtk.SearchEntry(placeholder_text="Find in files", hexpand=True)
            self.case = self._toggle("Aa", "Match case")
            self.word = self._toggle("W", "Whole word")
            self.regex = self._toggle(".*", "Regular expression")
            self.status = Gtk.Label(xalign=1.0)
            self.entry.connect("activate", lambda *_: self.run())
            self.entry.connect("stop-search", lambda *_: window.focus_active_editor())
            bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, border_width=4)
            bar.pack_start(self.entry, True, True, 0)
            for widget in (self.case, self.word, self.regex, self.status):
                bar.pack_start(widget, False, False, 0)

            self.store = Gtk.TreeStore(str, str, int, int)
            self.tree = Gtk.TreeView(model=self.store, headers_visible=False)
            self.tree.get_accessible().set_name("Search results")
            cell = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END)
            self.tree.append_column(Gtk.TreeViewColumn("Result", cell, markup=_COL_MARKUP))
            self.tree.connect("row-activated", self._on_activated)
            scrolled = Gtk.ScrolledWindow()
            scrolled.add(self.tree)
            self.pack_start(bar, False, False, 0)
            self.pack_start(scrolled, True, True, 0)

        def _toggle(self, label: str, name: str):
            button = Gtk.ToggleButton(label=label, relief=Gtk.ReliefStyle.NONE)
            button.set_tooltip_text(name)
            button.get_accessible().set_name(name)
            button.connect("toggled", lambda *_: self.run())
            return button

        def query(self) -> Query:
            return Query(self.entry.get_text(), self.case.get_active(),
                         self.word.get_active(), self.regex.get_active())

        def run(self) -> None:
            self.stop()
            self.store.clear()
            self._matches = self._files = 0
            query, root = self.query(), session.get_window_root(self._window)
            if not query.text:
                self.status.set_text("")
                return
            if root is None:
                self.status.set_text("Open a folder to search in it")
                return
            try:
                query.compile()
            except re.error as e:
                self.status.set_text(f"Invalid expression: {e}")
                return
            unsaved = {document.get_path(): document.text()
                       for document in self._window.get_unsaved_documents()
                       if document.get_path()}
            self.status.set_text("Searching…")
            self._cancel = threading.Event()
            threading.Thread(target=self._work, args=(root, query, unsaved, self._cancel),
                             name="thor-search", daemon=True).start()

        def stop(self) -> None:
            if self._cancel is not None:
                self._cancel.set()
                self._cancel = None

        def _work(self, root, query, unsaved, cancel) -> None:
            batch: list = []
            try:
                for result in search(root, query, unsaved, cancel.is_set):
                    batch.append(result)
                    if len(batch) >= 20:
                        GLib.idle_add(self._append, batch, cancel)
                        batch = []
            except Exception:  # thread boundary: report instead of vanishing
                logger.exception("search failed")
                GLib.idle_add(self._finish, cancel, "Search failed; see the log")
                return
            GLib.idle_add(self._append, batch, cancel)
            GLib.idle_add(self._finish, cancel, None)

        def _append(self, results, cancel) -> bool:
            if not cancel.is_set():
                for result in results:
                    self._files += 1
                    self._matches += len(result.matches)
                    parent = self.store.append(None, [
                        f"<b>{GLib.markup_escape_text(result.relpath)}</b>  "
                        f"({len(result.matches)})", result.path, -1, -1])
                    for match in result.matches:
                        self.store.append(
                            parent, [_markup(match), result.path, match.line, match.column])
                    if self._matches <= 500:
                        self.tree.expand_row(self.store.get_path(parent), False)
            return GLib.SOURCE_REMOVE

        def _finish(self, cancel, error: str | None) -> bool:
            if not cancel.is_set():
                self._cancel = None
                if error is None:
                    error = f"{self._matches} in {self._files} files" if self._matches else "No results"
                    if self._matches >= MAX_MATCHES:
                        error = f"First {error}"
                self.status.set_text(error)
            return GLib.SOURCE_REMOVE

        def _on_activated(self, tree, path, _column) -> None:
            row = self.store[path]
            if row[_COL_LINE] >= 0:
                self._window.open_file(row[_COL_PATH], row[_COL_LINE], row[_COL_COLUMN])
            elif tree.row_expanded(path):
                tree.collapse_row(path)
            else:
                tree.expand_row(path, False)


def show(window) -> None:
    """Reveal the panel, searching for the editor's selection if there is one."""
    panel = window._thor_search_panel
    bottom = window.get_bottom_panel()
    bottom.set_target_visible(True)
    bottom.activate_item(panel)
    document = window.get_active_document()
    if document is not None and document.get_has_selection():
        text = document.get_text(*document.get_selection_bounds(), True)
        if "\n" not in text and "\r" not in text:
            panel.entry.set_text(text)
    panel.entry.grab_focus()


def _handle_key(window, keyname: str, ctrl: bool, shift: bool, alt: bool) -> bool:
    if ctrl and shift and not alt and keyname.lower() == "f":
        show(window)
        return True
    return False


def attach(window) -> None:
    if Gtk is None or getattr(window, "_thor_search_panel", None) is not None:
        return
    window._thor_search_panel = SearchPanel(window)
    window.get_bottom_panel().add_item(window._thor_search_panel, "Search", "edit-find")
    window.register_key_handler(_handle_key)


def detach(window) -> None:
    panel = getattr(window, "_thor_search_panel", None)
    if panel is None:
        return
    panel.stop()
    window.unregister_key_handler(_handle_key)
    window.get_bottom_panel().remove_item(panel)
    window._thor_search_panel = None


__all__ = ["attach", "detach", "show"]
