# -*- coding: utf-8 -*-
"""One-line status display: position, language, encoding, indentation, branch.

Hidden with ``[appearance] statusbar = false``.
"""

from __future__ import annotations

import os

from . import settings
from .fileio import NEWLINE_NAMES

try:
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk  # type: ignore
except (ImportError, ValueError):  # headless
    Gtk = None  # type: ignore


def git_branch(folder: str | None) -> str | None:
    """Branch checked out in *folder*'s repository (short hash if detached).

    Reads ``HEAD`` directly: cheap enough to call on every tab switch.
    """
    while folder:
        dot_git = os.path.join(folder, ".git")
        try:
            if os.path.isfile(dot_git):  # worktree or submodule
                with open(dot_git, encoding="utf-8") as f:
                    target = f.read().strip().removeprefix("gitdir:").strip()
                dot_git = os.path.join(folder, target)
            with open(os.path.join(dot_git, "HEAD"), encoding="utf-8") as f:
                head = f.read().strip()
        except (OSError, UnicodeDecodeError):
            parent = os.path.dirname(folder)
            folder = parent if parent != folder else None
            continue
        if head.startswith("ref:"):
            return head[4:].strip().removeprefix("refs/heads/")
        return head[:8] or None
    return None


if Gtk is not None:

    class StatusBar(Gtk.Box):
        FIELDS = ("position", "branch", "indent", "encoding", "newline", "language")

        def __init__(self, window) -> None:
            super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=18, border_width=3)
            self.set_margin_start(6)
            self.set_margin_end(6)
            self.set_no_show_all(True)
            self._window = window
            self._document = None
            self._document_ids: list[int] = []
            self.labels = {name: Gtk.Label(visible=True) for name in self.FIELDS}
            for name, label in self.labels.items():
                pack = self.pack_start if name in ("position", "branch") else self.pack_end
                pack(label, False, False, 0)
            self._window_ids = [
                window.connect("active-tab-changed", lambda *_: self._track()),
                window.connect("tab-removed", lambda *_: self._track()),
                window.connect("active-tab-state-changed", lambda *_: self.refresh()),
                window.connect("settings-changed", lambda *_: self.refresh()),
                # Coming back from another program: the branch may have changed.
                window.connect("focus-in-event", lambda *_: self.refresh() and False),
            ]
            self._track()

        def _track(self) -> None:
            document = self._window.get_active_document()
            if document is not self._document:
                self._untrack()
                self._document = document
                if document is not None:
                    self._document_ids = [
                        document.connect("notify::cursor-position", lambda *_: self._position()),
                        document.connect("notify::has-selection", lambda *_: self._position()),
                        document.connect("notify::language", lambda *_: self.refresh()),
                        document.connect("modified-changed", lambda *_: self.refresh()),
                    ]
            self.refresh()

        def _untrack(self) -> None:
            for handler in self._document_ids:
                self._document.disconnect(handler)
            self._document_ids = []
            self._document = None

        def _position(self) -> None:
            document = self._document
            cursor = document.get_iter_at_mark(document.get_insert())
            text = f"Ln {cursor.get_line() + 1}, Col {cursor.get_line_offset() + 1}"
            if document.get_has_selection():
                start, end = document.get_selection_bounds()
                text += f"  ({end.get_offset() - start.get_offset()} selected)"
            self.labels["position"].set_text(text)

        def refresh(self) -> None:
            shown = settings.current().get("appearance", "statusbar")
            document = self._document
            self.set_visible(shown and document is not None)
            if not shown or document is None:
                return
            self._position()
            view = self._window.get_active_view()
            language = document.get_language()
            path = document.get_path()
            folder = os.path.dirname(path) if path else self._window.initial_folder()
            branch = git_branch(folder)
            kind = "Spaces" if view.get_insert_spaces_instead_of_tabs() else "Tabs"
            values = {
                "branch": f"⎇ {branch}" if branch else "",
                "indent": f"{kind}: {view.get_tab_width()}",
                "encoding": document.text_format.label,
                "newline": NEWLINE_NAMES[document.text_format.newline],
                "language": language.get_name() if language is not None else "Plain Text",
            }
            for name, value in values.items():
                self.labels[name].set_text(value)
                self.labels[name].set_visible(bool(value))

        def cleanup(self) -> None:
            self._untrack()
            for handler in self._window_ids:
                self._window.disconnect(handler)
            self._window_ids = []


def attach(window) -> None:
    if Gtk is None or getattr(window, "_thor_statusbar", None) is not None:
        return
    bar = window._thor_statusbar = StatusBar(window)
    window._vbox.pack_end(bar, False, False, 0)
    bar.refresh()


def detach(window) -> None:
    bar = getattr(window, "_thor_statusbar", None)
    if bar is not None:
        bar.cleanup()
        window._thor_statusbar = None


__all__ = ["attach", "detach", "git_branch"]
