# -*- coding: utf-8 -*-
"""Opening, saving and closing documents for ThorWindow."""

from __future__ import annotations

import logging
import os

from gi.repository import Gio, Gtk  # type: ignore

from . import autoreload, settings
from .document import TAB_NORMAL, TAB_SAVING
from .fileio import FileSaveError
from .project import session

logger = logging.getLogger(__name__)

CANCEL, DISCARD, SAVE = "cancel", "discard", "save"


class WindowFilesMixin:

    # -- dialogs --------------------------------------------------------
    def _ask(self, title: str, detail: str, choices, default: str) -> str:
        """Modal question. *choices* is ``(key, label)``; Escape is CANCEL."""
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.NONE, text=title)
        dialog.format_secondary_text(detail)
        for index, (key, label) in enumerate(choices):
            dialog.add_button(label, index)
            if key == default:
                dialog.set_default_response(index)
        try:
            response = dialog.run()
        finally:
            dialog.destroy()
        return choices[response][0] if 0 <= response < len(choices) else CANCEL

    def _choose_files(self, title: str, action, accept: str, *, multiple=False, setup=None):
        """Run a file chooser; the chosen ``Gio.File`` list (empty if cancelled)."""
        dialog = Gtk.FileChooserDialog(title=title, transient_for=self, action=action)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button(accept, Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        dialog.set_select_multiple(multiple)
        # Remote (GVFS) locations are supported throughout.
        dialog.set_local_only(False)
        root = self._project_root()
        if root:
            dialog.set_current_folder(root)
        if setup is not None:
            setup(dialog)
        try:
            return dialog.get_files() if dialog.run() == Gtk.ResponseType.OK else []
        finally:
            dialog.destroy()

    # -- opening --------------------------------------------------------
    def open_file(self, path: str, line_pos: int = -1, col_pos: int = -1, jump_to: bool = True):
        """Open *path* (0-based position) in a tab; a missing file is a new one."""
        if not path:
            return None
        location = Gio.File.new_for_path(os.path.abspath(os.path.expanduser(path)))
        return self.create_tab_from_location(
            location, line_pos=line_pos, col_pos=col_pos, create=True, jump_to=jump_to)

    def prompt_open_file(self) -> list[str]:
        opened = []
        for location in self._choose_files(
                "Open File", Gtk.FileChooserAction.OPEN, "Open", multiple=True):
            self.create_tab_from_location(location, create=True, jump_to=True)
            opened.append(location.get_path() or location.get_uri())
        return opened

    # -- saving ---------------------------------------------------------
    def save_active_tab(self, save_as: bool = False) -> bool:
        return self.save_tab(self.get_active_tab(), save_as=save_as)

    def save_all(self) -> bool:
        """Save every modified tab; stops and returns False at the first failure."""
        return all(self.save_tab(tab) for tab in self.get_unsaved_tabs())

    def save_tab(self, tab, save_as: bool = False) -> bool:
        """Save a tab, asking for a name or an overwrite when needed.

        False means nothing was written; if that was an error rather than
        the user's choice, the tab shows it.
        """
        if tab is None:
            return False
        document = tab.get_document()
        location = document.get_location()
        if location is None or save_as:
            location = self._ask_save_location(document)
            if location is None:
                return False
            other = self.get_tab_from_location(location)
            if other is not None and other is not tab:
                tab.show_message("Not saved.", f"{location.get_basename()} is open in another tab.")
                return False
        elif not self._confirm_overwrite(document):
            return False
        return self._write_tab(tab, location)

    def _ask_save_location(self, document):
        current = document.get_location()

        def setup(dialog) -> None:
            dialog.set_do_overwrite_confirmation(True)
            if current is not None:
                dialog.set_file(current)
            dialog.set_current_name(document.get_short_name_for_display())

        chosen = self._choose_files("Save File", Gtk.FileChooserAction.SAVE, "Save", setup=setup)
        return chosen[0] if chosen else None

    def _confirm_overwrite(self, document) -> bool:
        if not autoreload.has_save_conflict(self, document):
            return True
        return self._ask(
            f"{document.get_short_name_for_display()} changed on disk.",
            "Another program changed this file since you opened it. "
            "Saving replaces those changes with yours.",
            ((CANCEL, "Cancel"), (SAVE, "Overwrite")), default=CANCEL) == SAVE

    def _write_tab(self, tab, location) -> bool:
        document = tab.get_document()
        previous = document.get_location()
        moved = previous is None or not previous.equal(location)
        try:
            if document.load_error is None:
                document.apply_save_options(self._editor_options(document, location))
            document.save_to(location)
        except FileSaveError as e:
            logger.warning("save failed for %s: %s", location.get_uri(), e)
            self._show_save_error(tab, location, e)
            return False
        tab.clear_message()
        if moved:
            tab._guess_language(location)
            tab._thor_label.set_text(document.get_short_name_for_display())
        autoreload.note_saved(self, document)
        # Listeners (git gutter, language server) treat the transition
        # SAVING -> NORMAL as "the file on disk is new".
        self._emit_tab_state(tab, TAB_SAVING)
        self._emit_tab_state(tab, TAB_NORMAL)
        self._update_tab_label(tab)
        if location.get_path() == settings.settings_path():
            self.apply_settings()
        elif moved:
            self._apply_tab_settings(tab)
        return True

    def _show_save_error(self, tab, location, error: FileSaveError) -> None:
        actions = []
        if error.encoding_problem:
            def save_as_utf8() -> None:
                tab.get_document().set_encoding("utf-8")
                self._write_tab(tab, location)

            actions.append(("Save as UTF-8", save_as_utf8))
        elif tab.get_document().load_error is None:
            actions.append(("Save As…", lambda: self.save_tab(tab, save_as=True)))
        self.set_active_tab(tab)
        tab.show_message(f"Couldn’t save {location.get_basename()}.", str(error), actions=actions)

    def _emit_tab_state(self, tab, state: int) -> None:
        tab.set_state(state)
        self.emit("active-tab-state-changed", tab)

    # -- closing --------------------------------------------------------
    def get_unsaved_tabs(self) -> list:
        return [tab for tab in self._tabs if self._has_unsaved_work(tab.get_document())]

    def get_unsaved_documents(self) -> list:
        return [tab.get_document() for tab in self.get_unsaved_tabs()]

    @staticmethod
    def _has_unsaved_work(document) -> bool:
        if not document.get_modified():
            return False
        # An untitled document that was typed in and emptied again is nothing.
        return not document.is_untitled() or bool(document.text())

    def request_close_tab(self, tab) -> bool:
        """Close a tab on the user's behalf, offering to save. False if kept."""
        if tab is None:
            return False
        document = tab.get_document()
        if self._has_unsaved_work(document):
            self.set_active_tab(tab)
            answer = self._ask(
                f"Save changes to {document.get_short_name_for_display()} before closing?",
                "Your changes will be lost if you don’t save them.",
                ((DISCARD, "Close without Saving"), (CANCEL, "Cancel"), (SAVE, "Save")),
                default=SAVE)
            if answer == CANCEL or (answer == SAVE and not self.save_tab(tab)):
                return False
        self.close_tab(tab)
        return True

    def _confirm_close_window(self) -> bool:
        """True when the window may close."""
        self._close_confirmed = self._ask_about_unsaved()
        return self._close_confirmed

    def _ask_about_unsaved(self) -> bool:
        # Back up first: what the dialog promises depends on it.
        returns = self.save_session_now() and not session.is_loose(session.session_root(self))
        unsaved = self.get_unsaved_tabs()
        if not unsaved:
            return True
        names = ", ".join(t.get_document().get_short_name_for_display() for t in unsaved[:5])
        if len(unsaved) > 5:
            names += f" and {len(unsaved) - 5} more"
        detail = ("Without saving, they stay unsaved and come back when you reopen this folder."
                  if returns else "Changes you don’t save will be lost.")
        count = "1 file" if len(unsaved) == 1 else f"{len(unsaved)} files"
        answer = self._ask(
            f"Save changes to {count} before closing?", f"{names}\n\n{detail}",
            ((DISCARD, "Close without Saving"), (CANCEL, "Cancel"), (SAVE, "Save All")),
            default=SAVE)
        return answer == DISCARD or (answer == SAVE and self.save_all())
