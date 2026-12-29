# -*- coding: utf-8 -*-
"""ThorDocument / ThorView / ThorTab — document, view and tab.

File handling lives in :class:`DocumentIO`, shared by the real GTK buffer
and the display-less stand-in used by headless tests, so both load and
save through exactly the same code (``thor.fileio``).
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import replace

from . import fileio
from .fileio import FileLoadError, FileSaveError, TextFormat

logger = logging.getLogger(__name__)

try:
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("GtkSource", "4")
    from gi.repository import Gio, GLib, Gtk, GtkSource  # type: ignore
except (ImportError, ValueError):  # headless
    Gio = GLib = Gtk = GtkSource = None  # type: ignore

#: What Gio raises; an empty tuple catches nothing when headless.
_GioError = GLib.Error if GLib is not None else ()

TAB_NORMAL = 0
TAB_SAVING = 3

_NEWLINE = re.compile(r"\r\n|\n|\r")
_TRAILING = re.compile(r"[ \t]+(?=[\r\n]|\Z)")
#: Above this many edits, replacing the whole text beats editing in place.
_MAX_INLINE_EDITS = 2000


class DocumentIO:
    """Location, format and load/save for a text buffer.

    Expects the buffer to provide ``get_bounds``, ``get_text``,
    ``set_text`` and ``set_modified``.
    """

    def _init_io(self, location) -> None:
        self._thor_location = location
        self._thor_untouched = True
        self.text_format = TextFormat()
        #: Why the file could not be shown. While set, saving is refused:
        #: the buffer does not hold the file's content.
        self.load_error: str | None = None
        self.save_error: FileSaveError | None = None

    # -- location -------------------------------------------------------
    def get_location(self):
        return self._thor_location

    def set_location(self, location) -> None:
        self._thor_location = location

    def get_path(self) -> str | None:
        """Local path, or None for untitled and remote documents."""
        return self._thor_location.get_path() if self._thor_location is not None else None

    def get_short_name_for_display(self) -> str:
        if self._thor_location is None:
            return "Untitled"
        return self._thor_location.get_basename() or "Untitled"

    def is_untitled(self) -> bool:
        return self._thor_location is None

    def is_untouched(self) -> bool:
        return self._thor_untouched

    # -- content --------------------------------------------------------
    def text(self) -> str:
        start, end = self.get_bounds()
        return self.get_text(start, end, True)

    def to_bytes(self) -> bytes:
        """The bytes a save would write. Raises ``EncodingSaveError``."""
        return fileio.encode_text(self.text(), self.text_format)

    def load(self, location, *, missing_ok: bool = True) -> None:
        """Replace the buffer with the file's content.

        Raises :class:`FileLoadError` and leaves the buffer alone when the
        file can't be read faithfully.
        """
        path = location.get_path()
        if path:
            if not missing_ok and not os.path.exists(path):
                raise FileLoadError("The file no longer exists.")
            text, text_format = fileio.read_text(path)
        else:
            text, text_format = self._load_remote(location)
        self._replace_text(text)
        self.text_format = text_format
        self.load_error = None
        self.set_modified(False)
        self._thor_untouched = False

    @staticmethod
    def _load_remote(location) -> tuple[str, TextFormat]:
        try:
            info = location.query_info("standard::size", Gio.FileQueryInfoFlags.NONE, None)
            if info.get_size() > fileio.MAX_LOAD_BYTES:
                raise FileLoadError(fileio.too_large_message(info.get_size()))
            _ok, data, _etag = location.load_contents(None)
        except _GioError as e:
            if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_FOUND):
                return "", TextFormat()
            raise FileLoadError(e.message) from e
        return fileio.decode_text(bytes(data))

    def _replace_text(self, text: str) -> None:
        self.set_text(text)

    def replace_ranges(self, edits: list[tuple[int, int, str]]) -> None:
        """Apply non-overlapping ``(start, end, new text)`` edits (undoable)."""
        text = self.text()
        for start, end, new in sorted(edits, reverse=True):
            text = text[:start] + new + text[end:]
        self.set_text(text)

    def convert_newlines(self, newline: str) -> None:
        """Use *newline* for every line, now and on save."""
        edits = [(m.start(), m.end(), newline)
                 for m in _NEWLINE.finditer(self.text()) if m[0] != newline]
        if edits:
            self.replace_ranges(edits)
        elif self.text_format.newline != newline:
            self.set_modified(True)
        self.text_format = replace(self.text_format, newline=newline)

    def set_encoding(self, encoding: str) -> None:
        """Encoding for the next save, without a byte order mark."""
        if (self.text_format.encoding, self.text_format.bom) != (encoding, b""):
            self.text_format = replace(self.text_format, encoding=encoding, bom=b"")
            self.set_modified(True)

    def apply_save_options(self, options: dict) -> None:
        """Whitespace and line-ending rules from settings / EditorConfig."""
        if options.get("newline"):
            self.convert_newlines(options["newline"])
        if options.get("trim_trailing_whitespace"):
            edits = [(m.start(), m.end(), "") for m in _TRAILING.finditer(self.text())]
            if edits:
                self.replace_ranges(edits)
        if options.get("insert_final_newline"):
            text = self.text()
            if text and not text.endswith(("\n", "\r")):
                self.replace_ranges([(len(text), len(text), self.text_format.newline)])

    def save_to(self, location) -> None:
        """Write to *location*; it becomes the document's location on success.

        Raises :class:`FileSaveError`, with neither file nor document changed.
        """
        if self.load_error is not None:
            raise FileSaveError("The file was never loaded, so saving would destroy its content.")
        path = location.get_path()
        if path:
            fileio.write_text(path, self.text(), self.text_format)
        else:
            try:
                location.replace_contents(
                    self.to_bytes(), None, False, Gio.FileCreateFlags.NONE, None)
            except _GioError as e:
                raise FileSaveError(e.message) from e
        self.set_location(location)
        self.set_modified(False)
        self._thor_untouched = False

    def save(self) -> bool:
        """Save in place. On failure returns False and sets ``save_error``."""
        self.save_error = None
        if self._thor_location is None:
            return False
        try:
            self.save_to(self._thor_location)
        except FileSaveError as e:
            logger.warning("save failed for %r: %s", self.get_path(), e)
            self.save_error = e
            return False
        return True


# ---------------------------------------------------------------------------
# Document
# ---------------------------------------------------------------------------
if GtkSource is not None:

    class ThorDocument(DocumentIO, GtkSource.Buffer):  # type: ignore[misc]
        __gtype_name__ = "ThorDocument"

        def __init__(self, location=None) -> None:
            super().__init__()
            self._thor_file = GtkSource.File()
            self._init_io(location)
            if location is not None:
                self._thor_file.set_location(location)
            # The buffer holds every newline of the file explicitly.
            self.set_implicit_trailing_newline(False)

        def set_location(self, location) -> None:
            super().set_location(location)
            self._thor_file.set_location(location)

        def get_file(self):
            return self._thor_file

        def set_text(self, text, *args) -> None:  # type: ignore[override]
            GtkSource.Buffer.set_text(self, text, *args)
            self._thor_untouched = False

        def _replace_text(self, text: str) -> None:
            self.begin_not_undoable_action()
            try:
                self.set_text(text)
            finally:
                self.end_not_undoable_action()
            self.place_cursor(self.get_start_iter())  # set_text leaves it at the end

        def replace_ranges(self, edits: list[tuple[int, int, str]]) -> None:
            cursor = self.get_iter_at_mark(self.get_insert())
            line, column = cursor.get_line(), cursor.get_line_offset()
            self.begin_user_action()
            try:
                if len(edits) > _MAX_INLINE_EDITS:
                    parts, position, text = [], 0, self.text()
                    for start, end, new in sorted(edits):
                        parts += [text[position:start], new]
                        position = end
                    self.set_text("".join(parts) + text[position:])
                    self.goto_line(line, column)
                    return
                for start, end, new in sorted(edits, reverse=True):
                    self.delete(self.get_iter_at_offset(start), self.get_iter_at_offset(end))
                    if new:
                        self.insert(self.get_iter_at_offset(start), new)
            finally:
                self.end_user_action()

        def goto_line(self, line: int, column: int = 0) -> None:
            """Move the cursor to a 0-based position, clamped to the document."""
            last = self.get_line_count() - 1
            position = self.get_iter_at_line(min(max(0, line), last))
            length = position.copy()
            if not length.ends_line():
                length.forward_to_line_end()
            position.forward_chars(min(max(0, column), length.get_line_offset()))
            self.place_cursor(position)

else:

    class ThorDocument(DocumentIO):  # type: ignore[no-redef]
        """Display-less stand-in with a plain string buffer."""

        def __init__(self, location=None):
            self._text = ""
            self._modified = False
            self._init_io(location)

        def get_file(self):
            return self

        def get_language(self):
            return None

        def set_language(self, lang) -> None:
            pass

        def get_bounds(self):
            return (None, None)

        def get_text(self, *_args):
            return self._text

        def set_text(self, text, *_args) -> None:
            self._text = text
            self._thor_untouched = False
            self._modified = True

        def get_modified(self) -> bool:
            return self._modified

        def set_modified(self, modified) -> None:
            self._modified = bool(modified)

        def goto_line(self, line: int, column: int = 0) -> None:
            pass


# ---------------------------------------------------------------------------
# View
# ---------------------------------------------------------------------------
if GtkSource is not None:

    class ThorView(GtkSource.View):  # type: ignore[misc]
        __gtype_name__ = "ThorView"

        @classmethod
        def new_with_buffer(cls, buf: ThorDocument) -> "ThorView":  # type: ignore[override]
            from .fonts import apply_to_view

            view = cls()
            view.set_buffer(buf)
            view.set_auto_indent(True)
            view.set_indent_on_tab(True)
            view.set_monospace(True)
            view.get_style_context().add_class("thor-editor")
            view.apply_options({})
            apply_to_view(view)
            return view

        def apply_options(self, options: dict) -> None:
            """Apply ``Settings.editor_options()``; missing keys use defaults."""
            from .settings import DEFAULTS

            options = {**DEFAULTS["editor"], **options}
            self.set_tab_width(options["tab_width"])
            self.set_insert_spaces_instead_of_tabs(options["insert_spaces"])
            self.set_show_line_numbers(options["line_numbers"])
            self.set_highlight_current_line(options["highlight_current_line"])
            margin = options["right_margin"]
            if margin:
                self.set_right_margin_position(margin)
            self.set_show_right_margin(bool(margin))

else:

    class ThorView:  # type: ignore[no-redef]
        def __init__(self, *a, **kw):
            pass

        @classmethod
        def new_with_buffer(cls, buf):
            return cls()

        def apply_options(self, options: dict) -> None:
            pass


# ---------------------------------------------------------------------------
# Tab
# ---------------------------------------------------------------------------
class TabState:
    """State and loading shared by the GTK tab and its headless stand-in."""

    _state = TAB_NORMAL
    def get_view(self):
        return self._view

    def get_document(self):
        return self._document

    def get_state(self) -> int:
        return self._state

    def set_state(self, state: int) -> None:
        self._state = state

    def save(self) -> bool:
        return self._document.save()

    def load_location(self, location) -> bool:
        """Load a file. On failure the tab says why and can't be edited."""
        doc = self._document
        doc.set_location(location)
        try:
            doc.load(location)
        except FileLoadError as e:
            logger.warning("cannot open %r: %s", location.get_path(), e)
            doc.load_error = str(e)
            self._show_load_error(str(e))
            return False
        self._guess_language(location)
        return True

    def _show_load_error(self, message: str) -> None:
        pass

    def _guess_language(self, location) -> None:
        pass


if GtkSource is not None:

    class ThorTab(TabState, Gtk.Box):  # type: ignore[misc]
        """Message bar (when needed) above a scrolled editor view."""

        __gtype_name__ = "ThorTab"

        def __init__(self, document: ThorDocument | None = None, location=None) -> None:
            super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self._document = document or ThorDocument(location=location)
            self._view = ThorView.new_with_buffer(self._document)
            self._infobar = None
            self._scrolled = Gtk.ScrolledWindow()
            self._scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            self._scrolled.add(self._view)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)  # room beside the scrollbar
            row.pack_start(self._scrolled, True, True, 0)
            self.pack_start(row, True, True, 0)
            self.show_all()

        def show_message(self, title: str, detail: str = "", *,
                         error: bool = True, actions=()) -> None:
            """Show a dismissible bar above the text, replacing any previous one.

            ``actions`` is a sequence of ``(label, callback)``.
            """
            self.clear_message()
            bar = Gtk.InfoBar(
                message_type=Gtk.MessageType.ERROR if error else Gtk.MessageType.WARNING)
            bar.set_show_close_button(True)
            label = Gtk.Label(xalign=0.0, wrap=True, selectable=True)
            label.set_markup(
                f"<b>{GLib.markup_escape_text(title)}</b>  {GLib.markup_escape_text(detail)}")
            bar.get_content_area().add(label)
            for index, (text, _callback) in enumerate(actions):
                bar.add_button(text, index)

            def on_response(_bar, response: int) -> None:
                self.clear_message()
                if 0 <= response < len(actions):
                    actions[response][1]()

            bar.connect("response", on_response)
            self._infobar = bar
            self.pack_start(bar, False, False, 0)
            self.reorder_child(bar, 0)
            bar.show_all()

        def clear_message(self) -> None:
            bar, self._infobar = self._infobar, None
            if bar is not None:
                bar.destroy()

        def get_message(self) -> str | None:
            """Text of the visible message bar, or None."""
            if self._infobar is None:
                return None
            return self._infobar.get_content_area().get_children()[0].get_text()

        def _show_load_error(self, message: str) -> None:
            self._view.set_editable(False)
            name = self._document.get_short_name_for_display()
            self.show_message(f"Can’t open {name}.", message)

        def _guess_language(self, location) -> None:
            from .theme import language_manager

            manager = language_manager()
            language = manager.guess_language(location.get_basename(), None)
            if language is not None and language.get_id() == "python":  # that is Python 2
                language = manager.get_language("python3") or language
            self._document.set_language(language)

else:

    class ThorTab(TabState):  # type: ignore[no-redef]
        def __init__(self, document=None, location=None):
            self._document = document or ThorDocument(location=location)
            self._view = None
