# -*- coding: utf-8 -*-
"""Document find — Ctrl+F bar for the active Thor tab.

Headless logic lives in ``thor.find.search``; this module owns the GTK
bar, highlights, and key handling.  Attach is soft-only: if GTK or
GtkSource are unavailable the window is untouched.

Bar: entry + 1/12 label + Prev / Next + Aa (case) + Close + Esc, with a
second row for replacing (Ctrl+H).
Highlights: TAG_MATCH for all hits, TAG_CURRENT for the current hit.
Search is plain substring (case-insensitive by default).
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

try:
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gtk, Gdk, GLib  # type: ignore

    try:
        gi.require_version("GtkSource", "4")
        from gi.repository import GtkSource  # type: ignore

        _GTKSOURCE_AVAILABLE = True
    except Exception:
        GtkSource = None  # type: ignore
        _GTKSOURCE_AVAILABLE = False
except Exception:  # headless
    Gtk = Gdk = GLib = GtkSource = None  # type: ignore
    _GTKSOURCE_AVAILABLE = False

from .search import current_index, find_all, next_index, prev_index, replacements
from .. import theme
from ..keys import decode_key_event

TAG_MATCH = "thor-find-match"
TAG_CURRENT = "thor-find-current"
#: Debounce for buffer edits while the bar is open. Each re-scan is a full
#: document snapshot + regex + up to 1000 tag operations (measured ~27 ms on
#: a 450k-char buffer), so a typing burst must coalesce into one scan.
_BUFFER_CHANGE_DEBOUNCE_MS = 150
#: Larger documents are not searched as you type.
MAX_SEARCH_CHARS = 500_000


def _get_active_doc_view(window):
    try:
        tab = window.get_active_tab()  # type: ignore[attr-defined]
        if tab is None:
            return None, None, None
        doc = tab.get_document()  # type: ignore[attr-defined]
        view = tab.get_view()  # type: ignore[attr-defined]
        return tab, doc, view
    except Exception:
        return None, None, None


def _buffer_text(doc) -> str:
    try:
        s, e = doc.get_bounds()  # type: ignore[attr-defined]
        return doc.get_text(s, e, True)  # type: ignore[attr-defined]
    except Exception:
        try:
            # headless fake
            return doc.get_text()  # type: ignore
        except Exception:
            return ""


def _cursor_offset(doc) -> int:
    try:
        it = doc.get_iter_at_mark(doc.get_insert())  # type: ignore[attr-defined]
        return it.get_offset()  # type: ignore[attr-defined]
    except Exception:
        return 0


def _selection_text(doc) -> str | None:
    try:
        if not doc.get_has_selection():  # type: ignore[attr-defined]
            return None
        b, e = doc.get_selection_bounds()  # type: ignore[attr-defined]
        return doc.get_text(b, e, True)  # type: ignore[attr-defined]
    except Exception:
        return None


def _word_at_cursor(doc):
    """Best-effort word under cursor for initial query (alnum+underscore)."""
    try:
        text = _buffer_text(doc)
        off = _cursor_offset(doc)
        if not text or off < 0 or off >= len(text):
            # try offset 0 fallback
            pass
        # find word boundaries around off
        # If cursor is on word char, expand; else return None
        if off < len(text) and (text[off].isalnum() or text[off] == "_"):
            pass
        elif off > 0 and off <= len(text) and (text[off - 1].isalnum() or text[off - 1] == "_"):
            off -= 1
        else:
            return None
        # expand
        s = off
        while s > 0 and (text[s - 1].isalnum() or text[s - 1] == "_"):
            s -= 1
        e = off
        while e < len(text) and (text[e].isalnum() or text[e] == "_"):
            e += 1
        w = text[s:e]
        if len(w) >= 2:
            return w
        return None
    except Exception:
        return None


def _ensure_tags(doc) -> None:
    colors = theme.colors()
    table = doc.get_tag_table()
    for name, properties in (
        (TAG_MATCH, {"background": colors.match}),
        (TAG_CURRENT, {"background": colors.match_current,
                       "foreground": colors.match_current_text}),
    ):
        tag = table.lookup(name) or doc.create_tag(name)
        for key, value in properties.items():  # always: the theme may have changed
            tag.set_property(key, value)


def _clear_tags(doc) -> None:
    if doc.get_tag_table().lookup(TAG_MATCH) is None:
        return  # never searched
    try:
        s, e = doc.get_bounds()  # type: ignore[attr-defined]
        doc.remove_tag_by_name(TAG_MATCH, s, e)  # type: ignore[attr-defined]
    except Exception as e:
        logger.debug("find clear match tags failed: %r", e, exc_info=True)
    try:
        s, e = doc.get_bounds()  # type: ignore[attr-defined]
        doc.remove_tag_by_name(TAG_CURRENT, s, e)  # type: ignore[attr-defined]
    except Exception as e:
        logger.debug("find clear current tag failed: %r", e, exc_info=True)


#: Max highlighted hits per buffer. Tag application is O(hits) GTK work;
#: beyond this the bar still counts all hits but only tags the first N.
MAX_HIGHLIGHT_TAGS = 1000


def _apply_highlights(doc, hits: list[tuple[int, int]], current_idx: int | None) -> None:
    _ensure_tags(doc)
    _clear_tags(doc)
    if not hits:
        return
    if len(hits) > MAX_HIGHLIGHT_TAGS:
        logger.debug("find: capping %d hits to %d tags", len(hits), MAX_HIGHLIGHT_TAGS)
    for idx, (s, e) in enumerate(hits[:MAX_HIGHLIGHT_TAGS]):
        try:
            si = doc.get_iter_at_offset(s)  # type: ignore[attr-defined]
            ei = doc.get_iter_at_offset(e)  # type: ignore[attr-defined]
            if idx == current_idx:
                doc.apply_tag_by_name(TAG_CURRENT, si, ei)  # type: ignore[attr-defined]
            else:
                doc.apply_tag_by_name(TAG_MATCH, si, ei)  # type: ignore[attr-defined]
        except Exception as e:
            logger.debug("find highlight #%d failed: %r", idx, e, exc_info=True)
            continue


class FindBar(Gtk.Box if Gtk is not None else object):  # type: ignore[misc]
    """Horizontal find bar shown above the editor."""

    def __init__(self, manager: "FindManager"):
        if Gtk is None:
            return
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        find_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.replace_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.manager = manager
        self.set_border_width(4)
        # subtle background to distinguish from editor
        try:
            self.get_style_context().add_class("thor-find-bar")
        except Exception:
            pass

        # Close button on left (like VS Code) — actually put on right for familiarity
        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("Find")
        self.entry.set_hexpand(True)
        self.entry.set_width_chars(30)
        try:
            self.entry.set_icon_from_icon_name(Gtk.EntryIconPosition.PRIMARY, "edit-find")
        except Exception:
            pass

        self.count_label = Gtk.Label(label="")
        self.count_label.set_xalign(0.0)
        # fixed width to avoid jump
        self.count_label.set_width_chars(7)

        self.prev_btn = Gtk.Button.new_from_icon_name("go-up", Gtk.IconSize.MENU)
        self.prev_btn.set_tooltip_text("Previous (Shift+Enter, Shift+F3)")
        self.prev_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.prev_btn.set_focus_on_click(False)

        self.next_btn = Gtk.Button.new_from_icon_name("go-down", Gtk.IconSize.MENU)
        self.next_btn.set_tooltip_text("Next (Enter, F3)")
        self.next_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.next_btn.set_focus_on_click(False)

        self.case_btn = Gtk.ToggleButton(label="Aa")
        self.case_btn.set_tooltip_text("Match case")
        self.case_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.case_btn.set_focus_on_click(False)

        self.close_btn = Gtk.Button.new_from_icon_name("window-close", Gtk.IconSize.MENU)
        self.close_btn.set_tooltip_text("Close (Escape)")
        self.close_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.close_btn.set_focus_on_click(False)

        for button, name in ((self.prev_btn, "Previous match"), (self.next_btn, "Next match"),
                             (self.case_btn, "Match case"), (self.close_btn, "Close find bar")):
            button.get_accessible().set_name(name)

        self.replace_entry = Gtk.Entry(placeholder_text="Replace with", hexpand=True)
        self.replace_btn = Gtk.Button(label="Replace")
        self.replace_btn.set_tooltip_text("Replace this match and go to the next (Enter)")
        self.replace_all_btn = Gtk.Button(label="Replace All")
        for button in (self.replace_btn, self.replace_all_btn):
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_focus_on_click(False)

        labels = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        for row, text, entry in ((find_row, "Find:", self.entry),
                                 (self.replace_row, "Replace:", self.replace_entry)):
            label = Gtk.Label(label=text, xalign=0.0)
            label.set_mnemonic_widget(entry)
            labels.add_widget(label)
            row.pack_start(label, False, False, 0)
            row.pack_start(entry, True, True, 0)
        for widget in (self.count_label, self.prev_btn, self.next_btn, self.case_btn,
                       self.close_btn):
            find_row.pack_start(widget, False, False, 0)
        self.replace_row.pack_start(self.replace_btn, False, False, 0)
        self.replace_row.pack_start(self.replace_all_btn, False, False, 0)
        self.pack_start(find_row, False, False, 0)
        self.pack_start(self.replace_row, False, False, 0)

        # signals
        self.entry.connect("changed", lambda *_: self.manager._on_query_changed())
        self.entry.connect("activate", lambda *_: self.manager._go_next())
        self.entry.connect("key-press-event", self._on_entry_key)
        self.prev_btn.connect("clicked", lambda *_: self.manager._go_prev())
        self.next_btn.connect("clicked", lambda *_: self.manager._go_next())
        self.case_btn.connect("toggled", lambda *_: self.manager._on_query_changed())
        self.close_btn.connect("clicked", lambda *_: self.manager.hide())
        self.replace_entry.connect("activate", lambda *_: self.manager.replace_current())
        self.replace_entry.connect("key-press-event", self._on_replace_key)
        self.replace_btn.connect("clicked", lambda *_: self.manager.replace_current())
        self.replace_all_btn.connect("clicked", lambda *_: self.manager.replace_all())

        self.show_all()
        self.replace_row.hide()
        self.hide()

    def has_entry_focus(self) -> bool:
        return self.entry.is_focus() or self.replace_entry.is_focus()

    def _on_replace_key(self, _w, event) -> bool:
        parts = decode_key_event(event)
        if parts is not None and parts[0] == "Escape":
            self.manager.hide()
            return True
        return False

    def _on_entry_key(self, _w, event) -> bool:
        parts = decode_key_event(event)
        if parts is None:
            return False
        key, _ctrl, shift, _alt = parts
        if key == "Escape":
            self.manager.hide()
            return True
        if key in ("Return", "KP_Enter"):
            if shift:
                self.manager._go_prev()
            else:
                self.manager._go_next()
            return True
        return False


class FindManager:
    """Per-window find controller."""

    def __init__(self, window):
        self.window = window
        self.bar: FindBar | None = None
        self._hits: list[tuple[int, int]] = []
        self._current: int | None = None
        self._query: str = ""
        self._case_sensitive: bool = False
        self._tab_handler: int | None = None
        self._buffer_handler: int | None = None
        self._pending_change_source: int | None = None
        self._current_doc = None

        if Gtk is None or window is None:
            return

        # locate vbox to pack bar
        vbox = getattr(window, "_vbox", None)
        if vbox is None:
            try:
                vbox = window.get_child()  # type: ignore[attr-defined]
            except Exception:
                vbox = None
        if vbox is None:
            logger.debug("find: no vbox to pack bar")
            return

        self.bar = FindBar(self)
        try:
            # pack at top of vbox above hpaned; publish to the window so
            # get_searchbar() has an owner-pushed reference
            window._searchbar = self.bar
            vbox.pack_start(self.bar, False, False, 0)
            try:
                vbox.reorder_child(self.bar, 0)
            except Exception:
                pass
            # FindBar already did show_all()+hide(); don't show_all on vbox
            # (would re-show hidden side/bottom panels). Just ensure bar stays hidden.
            self.bar.hide()
            try:
                vbox.queue_resize()
            except Exception:
                pass
        except Exception as e:
            logger.debug(f"find pack failed: {e!r}")
            self.bar = None
            return

        # key handling — register with the window router (runs after the
        # window's own shortcuts) so we can intercept Ctrl+F
        try:
            window.register_key_handler(self._handle_key)
        except Exception as e:
            logger.debug(f"find key register failed: {e!r}")

        # tab switch → re-apply for new doc
        try:
            window.connect("settings-changed", lambda *_: self._retheme())
            self._tab_handler = window.connect("active-tab-changed", lambda *_: self._on_active_tab_changed())
        except Exception:
            pass

        # expose for tests / window integration
        try:
            window._thor_find_mgr = self  # type: ignore[attr-defined]
        except Exception:
            pass
        logger.debug("find attached")

    # -- public ---------------------------------------------------------

    def show(self, initial_query: str | None = None, replace: bool = False) -> None:
        if self.bar is None:
            return
        self.bar.replace_row.set_visible(replace)
        # decide initial query if not given
        if initial_query is None:
            _, doc, _ = _get_active_doc_view(self.window)
            if doc is not None:
                sel = _selection_text(doc)
                if sel and "\n" not in sel and len(sel) < 200:
                    initial_query = sel
                else:
                    w = _word_at_cursor(doc)
                    if w:
                        initial_query = w
        if initial_query is not None:
            try:
                # avoid recursive changed spam — set text will trigger _on_query_changed
                self.bar.entry.set_text(initial_query)
                self.bar.entry.select_region(0, -1)
            except Exception:
                pass
        else:
            try:
                self.bar.entry.select_region(0, -1)
            except Exception:
                pass
        self.bar.show()
        try:
            self.bar.entry.grab_focus()
        except Exception:
            pass
        # ensure we are tracking the active buffer's changes
        self._track_buffer()
        self._on_query_changed()

    def hide(self) -> None:
        self._cancel_pending_change()
        if self.bar is None:
            return
        # clear highlights in active doc (or last doc)
        try:
            _, doc, view = _get_active_doc_view(self.window)
            target = doc if doc is not None else self._current_doc
            if target is not None:
                _clear_tags(target)
        except Exception:
            pass
        self._hits = []
        self._current = None
        self._update_label()
        try:
            self.bar.hide()
        except Exception:
            pass
        # return focus to editor
        try:
            _, _, view = _get_active_doc_view(self.window)
            if view is not None:
                view.grab_focus()
        except Exception:
            pass

    def _retheme(self) -> None:
        for doc in self.window.get_documents():
            _ensure_tags(doc)

    def replace_current(self) -> None:
        """Replace the current match and move to the next one."""
        self._flush_pending_change()
        _, doc, view = _get_active_doc_view(self.window)
        if doc is None or self._current is None or not view.get_editable():
            return
        start, end = self._hits[self._current]
        new = self.bar.replace_entry.get_text()
        doc.replace_ranges([(start, end, new)])
        doc.place_cursor(doc.get_iter_at_offset(start + len(new)))
        self._cancel_pending_change()
        self._on_query_changed()

    def replace_all(self) -> int:
        """Replace every match as one undoable step; returns how many."""
        self._flush_pending_change()
        _, doc, view = _get_active_doc_view(self.window)
        if doc is None or not view.get_editable():
            return 0
        edits = replacements(_buffer_text(doc), self.bar.entry.get_text(),
                             self.bar.replace_entry.get_text(), self.bar.case_btn.get_active())
        if edits:
            doc.replace_ranges(edits)
            self._cancel_pending_change()
            self._on_query_changed(select=False)
        self.bar.count_label.set_text(f"{len(edits)} replaced")
        return len(edits)

    def is_visible(self) -> bool:
        try:
            return bool(self.bar and self.bar.get_visible())
        except Exception:
            return False

    # -- internals ------------------------------------------------------

    def _track_buffer(self) -> None:
        self._cancel_pending_change()
        old_doc = self._current_doc
        # disconnect old
        if self._buffer_handler and old_doc is not None:
            try:
                old_doc.disconnect(self._buffer_handler)  # type: ignore[attr-defined]
            except Exception as e:
                logger.debug("find buffer disconnect failed: %r", e, exc_info=True)
            self._buffer_handler = None
        _, doc, _ = _get_active_doc_view(self.window)
        # Drop highlights left on the previous buffer so a doc switch never
        # leaves stale amber tags behind in a background document.
        if old_doc is not None and old_doc is not doc:
            try:
                _clear_tags(old_doc)
            except Exception as e:
                logger.debug("find stale clear failed: %r", e, exc_info=True)
        self._current_doc = doc
        if doc is None:
            return
        try:
            self._buffer_handler = doc.connect("changed", lambda *_: self._on_buffer_changed())
        except Exception as e:
            logger.debug("find buffer watch failed: %r", e, exc_info=True)
            self._buffer_handler = None

    def _on_active_tab_changed(self) -> None:
        if not self.is_visible():
            # if hidden, just retrack for next show
            self._track_buffer()
            return
        self._track_buffer()
        self._on_query_changed(select=True)

    def _on_buffer_changed(self) -> None:
        if not self.is_visible():
            return
        # buffer edited → recompute hits but keep current query.
        # Debounced so a typing burst costs one scan instead of one per
        # keystroke (each is a full snapshot + regex + up to 1000 tags).
        if GLib is None:
            self._on_query_changed(select=False)
            return
        try:
            if self._pending_change_source is not None:
                GLib.source_remove(self._pending_change_source)
            self._pending_change_source = GLib.timeout_add(
                _BUFFER_CHANGE_DEBOUNCE_MS, self._fire_buffer_change
            )
        except Exception as e:
            logger.debug("find change debounce failed: %r", e, exc_info=True)
            self._on_query_changed(select=False)

    def _fire_buffer_change(self) -> bool:
        self._pending_change_source = None
        if self.is_visible():
            self._on_query_changed(select=False)
        return False

    def _cancel_pending_change(self) -> None:
        src, self._pending_change_source = self._pending_change_source, None
        if src is not None and GLib is not None:
            try:
                GLib.source_remove(src)
            except Exception:
                logger.debug("find pending change remove failed", exc_info=True)

    def _on_query_changed(self, select: bool = True) -> None:
        if self.bar is None:
            return
        try:
            q = self.bar.entry.get_text()  # type: ignore[attr-defined]
        except Exception:
            q = ""
        try:
            cs = bool(self.bar.case_btn.get_active())  # type: ignore[attr-defined]
        except Exception:
            cs = False
        self._query = q
        self._case_sensitive = cs

        _, doc, view = _get_active_doc_view(self.window)
        if doc is None:
            self._hits = []
            self._current = None
            self._update_label()
            return
        _ensure_tags(doc)
        if not q:
            _clear_tags(doc)
            self._hits = []
            self._current = None
            self._update_label()
            return
        text = _buffer_text(doc)
        if len(text) > MAX_SEARCH_CHARS:
            _clear_tags(doc)
            self._hits = []
            self._current = None
            self.bar.count_label.set_text("File too large")
            return
        hits = find_all(text, q, case_sensitive=cs)
        self._hits = hits
        if not hits:
            _clear_tags(doc)
            self._current = None
            self._update_label()
            return
        # decide current: if cursor inside a hit, keep it; else next after cursor
        off = _cursor_offset(doc)
        try:
            keep = current_index(hits, off)
        except Exception:
            keep = None
        if keep is not None:
            nxt = keep
        else:
            nxt = next_index(hits, off - 1 if off > 0 else -1, wrap=True)
        cur = nxt if nxt is not None else 0
        self._current = cur
        _apply_highlights(doc, hits, cur)
        self._update_label()
        if select and cur is not None and view is not None:
            self._select_hit(doc, view, hits[cur])

    def _update_label(self) -> None:
        if self.bar is None:
            return
        try:
            if not self._query:
                self.bar.count_label.set_text("")
            elif not self._hits:
                self.bar.count_label.set_text("No results")
            else:
                cur = (self._current + 1) if self._current is not None else 0
                self.bar.count_label.set_text(f"{cur}/{len(self._hits)}")
        except Exception:
            pass

    def _select_hit(self, doc, view, rng: tuple[int, int]) -> None:
        try:
            s, e = rng
            si = doc.get_iter_at_offset(s)  # type: ignore[attr-defined]
            ei = doc.get_iter_at_offset(e)  # type: ignore[attr-defined]
            # use select_range to highlight selection, or place cursor
            try:
                doc.select_range(si, ei)  # type: ignore[attr-defined]
            except Exception:
                try:
                    doc.place_cursor(ei)  # type: ignore[attr-defined]
                    view.scroll_to_iter(si, 0.0, False, 0, 0)  # type: ignore[attr-defined]
                    return
                except Exception:
                    pass
            try:
                view.scroll_to_iter(si, 0.1, False, 0, 0)  # type: ignore[attr-defined]
                # Focus stays in the bar while stepping through matches.
                if self.bar and not self.bar.replace_entry.is_focus():
                    self.bar.entry.grab_focus()
            except Exception:
                pass
        except Exception as e:
            logger.debug(f"select_hit failed: {e!r}")

    def _go_next(self) -> None:
        self._flush_pending_change()
        if not self._hits:
            return
        _, doc, view = _get_active_doc_view(self.window)
        if doc is None or view is None:
            return
        off = _cursor_offset(doc)
        # cursor may be at start of current selection; we want next after current
        # use next_index with current offset
        nxt = next_index(self._hits, off, wrap=True)
        if nxt is None:
            return
        self._current = nxt
        _apply_highlights(doc, self._hits, nxt)
        self._update_label()
        self._select_hit(doc, view, self._hits[nxt])

    def _flush_pending_change(self) -> None:
        """Apply a debounced buffer edit now.

        Navigation must act on current hits, so F3/Enter after an edit must
        not read a match list that is up to one debounce interval stale.
        """
        if self._pending_change_source is None:
            return
        self._cancel_pending_change()
        if self.is_visible():
            self._on_query_changed(select=False)

    def _go_prev(self) -> None:
        self._flush_pending_change()
        if not self._hits:
            return
        _, doc, view = _get_active_doc_view(self.window)
        if doc is None or view is None:
            return
        off = _cursor_offset(doc)
        prv = prev_index(self._hits, off, wrap=True)
        if prv is None:
            return
        self._current = prv
        _apply_highlights(doc, self._hits, prv)
        self._update_label()
        self._select_hit(doc, view, self._hits[prv])

    def _handle_key(self, window, keyname: str, ctrl: bool, shift: bool, alt: bool) -> bool:
        try:
            lower = keyname.lower()

            # Escape hides bar when visible (even if entry not focused)
            if lower == "escape" and self.is_visible():
                self.hide()
                return True

            # Ctrl+F — show find (always, even when already visible → refocus)
            if ctrl and not shift and not alt and lower == "f":
                self.show()
                return True

            # Ctrl+H — find and replace, except in the terminal (backspace there)
            if ctrl and not shift and not alt and lower == "h":
                from ..terminal import focus_in_panel

                if focus_in_panel(window):
                    return False
                self.show(replace=True)
                return True

            # F3 / Ctrl+G for next, Shift+F3 / Shift+Ctrl+G for prev — when bar visible
            is_f3 = lower in ("f3", "kp_f3")
            is_g = ctrl and not alt and lower == "g"
            if (is_f3 or is_g) and self.is_visible():
                if shift:
                    self._go_prev()
                else:
                    self._go_next()
                return True
            # With the bar hidden, F3 repeats the last search.
            if (is_f3 or is_g) and not self.is_visible() and self._query:
                # if we have a previous query, show bar with it and go next
                self.show(self._query)
                if shift:
                    self._go_prev()
                else:
                    self._go_next()
                return True
        except Exception as e:
            logger.debug("find key handler failed: %r", e, exc_info=True)
        return False


def attach(window) -> FindManager | None:
    """Attach find bar to *window*. Returns manager or None (headless)."""
    if Gtk is None or window is None:
        logger.debug("Gtk not available, attach no-op")
        return None
    if getattr(window, "_thor_find_mgr", None) is not None:
        logger.debug("find already attached")
        return window._thor_find_mgr  # type: ignore[attr-defined]
    try:
        mgr = FindManager(window)
        # if bar creation failed, mgr.bar is None — treat as no-op
        if mgr.bar is None:
            logger.debug("find bar creation failed, not attached")
            return None
        return mgr
    except Exception as e:
        logger.debug(f"find attach failed: {e!r}")
        return None


def detach(window) -> None:
    """Detach find bar from *window*."""
    if window is None or Gtk is None:
        return
    mgr = getattr(window, "_thor_find_mgr", None)
    if mgr is None:
        return
    try:
        try:
            window.unregister_key_handler(mgr._handle_key)
        except Exception:
            pass
        if mgr._tab_handler is not None:
            try:
                window.disconnect(mgr._tab_handler)
            except Exception:
                pass
        if mgr._buffer_handler and mgr._current_doc:
            try:
                mgr._current_doc.disconnect(mgr._buffer_handler)
            except Exception:
                pass
        try:
            mgr._cancel_pending_change()
        except Exception:
            pass
        try:
            if getattr(window, "_searchbar", None) is mgr.bar:
                window._searchbar = None
        except Exception:
            pass
        if mgr.bar is not None:
            try:
                parent = mgr.bar.get_parent()
                if parent is not None:
                    parent.remove(mgr.bar)
                mgr.bar.destroy()
            except Exception:
                pass
    except Exception:
        pass
    try:
        delattr(window, "_thor_find_mgr")
    except Exception:
        try:
            window._thor_find_mgr = None  # type: ignore[attr-defined]
        except Exception:
            pass


__all__ = ["FindManager", "FindBar", "attach", "detach", "TAG_MATCH", "TAG_CURRENT"]
