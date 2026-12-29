# -*- coding: utf-8 -*-
"""ThorWindow — layout, tabs, appearance and key routing.

File handling is in ``window_files``, persistence in ``window_state``.
"""

from __future__ import annotations

import logging
import os

from .closed_tabs import (  # noqa: F401  (part of this module's API)
    CLOSED_HISTORY_LIMIT,
    closed_entry_from_tab,
    pop_closed_entry,
    push_closed_entry,
    reopen_next_entry,
)

logger = logging.getLogger(__name__)

try:
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("GtkSource", "4")
    from gi.repository import GLib, GObject, Gdk, Gio, Gtk, GtkSource  # type: ignore  # noqa: F401
except (ImportError, ValueError):  # headless
    Gtk = None  # type: ignore

if Gtk is None:
    ThorWindow = None  # type: ignore
else:
    from . import settings, theme
    from .document import ThorDocument, ThorTab
    from .host import detach_builtin_features
    from .keys import decode_key_event
    from .panel import ThorPanel
    from .project import session
    from .window_files import WindowFilesMixin
    from .window_state import WindowStateMixin

    class ThorWindow(WindowFilesMixin, WindowStateMixin, Gtk.ApplicationWindow):  # type: ignore[misc,no-redef]
        __gtype_name__ = "ThorWindow"

        __gsignals__ = {
            "tab-added": (GObject.SignalFlags.RUN_LAST, None, (GObject.TYPE_PYOBJECT,)),
            "tab-removed": (GObject.SignalFlags.RUN_LAST, None, (GObject.TYPE_PYOBJECT,)),
            "tabs-reordered": (GObject.SignalFlags.RUN_LAST, None, ()),
            "active-tab-changed": (GObject.SignalFlags.RUN_LAST, None, (GObject.TYPE_PYOBJECT,)),
            "active-tab-state-changed": (GObject.SignalFlags.RUN_LAST, None, (GObject.TYPE_PYOBJECT,)),
            "settings-changed": (GObject.SignalFlags.RUN_LAST, None, ()),
        }

        def __init__(self, app, initial_folder: str | None = None) -> None:
            super().__init__(application=app, title="Thor")
            self._app = app
            self._initial_folder = initial_folder
            self._close_confirmed = False
            self._destroyed = False
            self._tabs: list[ThorTab] = []  # always in notebook order
            self._closed_docs: list = []
            self._key_handlers: list = []
            self._searchbar = None  # set by the find feature
            self._css_provider = None
            self._load_window_state()
            wrap = settings.current().explicit("editor", "word_wrap")
            self._word_wrap = self._panel_state["word_wrap"] if wrap is None else wrap
            self.set_icon_name("dev.thor.Editor")

            self._build_layout()
            self._connect_window_state()
            self.connect("key-press-event", self._on_key_press)
            self.connect("delete-event", self._on_delete_event)
            self.connect("destroy", self._on_destroy)
            self._apply_theme()
            self.show_all()  # panels opt out with no-show-all
            GLib.idle_add(self._finish_startup)

        def _build_layout(self) -> None:
            # Window decorations come from the window manager (no HeaderBar).
            self._vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self._hpaned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
            self._vpaned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)

            # Panels sit directly in the panes so hiding one frees its space.
            self._side_panel = ThorPanel(orientation=Gtk.Orientation.VERTICAL)
            self._side_panel.set_target_visible(self._panel_state["side_panel_visible"])
            self._side_panel.set_size_request(self._side_size(), -1)
            self._bottom_panel = ThorPanel(orientation=Gtk.Orientation.HORIZONTAL)
            self._bottom_panel.set_target_visible(self._panel_state["bottom_panel_visible"])
            self._bottom_panel.set_size_request(-1, self._bottom_size())

            self._notebook = Gtk.Notebook(scrollable=True, show_border=False)
            self._notebook.connect("switch-page", self._on_switch_page)
            self._notebook.connect("page-removed", self._on_page_removed)
            self._notebook.connect("page-reordered", self._on_page_reordered)

            self._hpaned.pack1(self._side_panel, False, True)
            self._hpaned.pack2(self._vpaned, True, False)
            self._vpaned.pack1(self._notebook, True, False)
            self._vpaned.pack2(self._bottom_panel, False, True)
            self._vbox.pack_start(self._hpaned, True, True, 0)
            self.add(self._vbox)

        def _finish_startup(self) -> bool:
            # Pane positions need an allocation, hence idle.
            if not self._destroyed:
                self._restore_panel_state()
                self.focus_active_editor()
            return GLib.SOURCE_REMOVE

        # -- accessors --------------------------------------------------
        def get_side_panel(self):
            return self._side_panel

        def get_bottom_panel(self):
            return self._bottom_panel

        def get_searchbar(self):
            return self._searchbar

        def is_empty(self) -> bool:
            return self._notebook.get_n_pages() == 0

        def initial_folder(self) -> str | None:
            folder = self._initial_folder
            return os.path.abspath(folder) if folder and os.path.isdir(folder) else None

        def _project_root(self) -> str | None:
            return session.get_window_root(self)

        def get_active_tab(self):
            page = self._notebook.get_current_page()
            return self._notebook.get_nth_page(page) if page >= 0 else None

        def get_active_view(self):
            tab = self.get_active_tab()
            return tab.get_view() if tab is not None else None

        def get_active_document(self):
            tab = self.get_active_tab()
            return tab.get_document() if tab is not None else None

        def get_documents(self) -> list:
            return [tab.get_document() for tab in self._tabs]

        def get_views(self) -> list:
            return [tab.get_view() for tab in self._tabs]

        def get_tab_from_location(self, location):
            for tab in self._tabs:
                other = tab.get_document().get_location()
                if other is not None and location is not None and other.equal(location):
                    return tab
            return None

        # -- focus ------------------------------------------------------
        def focus_active_editor(self) -> None:
            """Focus the editor, unless the user is typing in the find bar.

            Returns None so it can be passed to ``GLib.idle_add`` directly.
            """
            bar = self._searchbar
            if bar is not None and bar.get_visible() and bar.has_entry_focus():
                return
            view = self.get_active_view()
            if view is not None:
                view.grab_focus()

        def _focus_editor_soon(self) -> None:
            # Deferred until a page switch has finished and the view is mapped.
            def focus() -> bool:
                if not self._destroyed:
                    self.focus_active_editor()
                return GLib.SOURCE_REMOVE

            GLib.idle_add(focus)

        # -- tabs -------------------------------------------------------
        def create_tab(self, jump_to: bool = True):
            tab = ThorTab(document=ThorDocument())
            self._add_tab(tab, jump_to=jump_to)
            return tab

        def create_tab_from_location(self, location, encoding=None, line_pos: int = -1,
                                     col_pos: int = -1, create: bool = True,
                                     jump_to: bool = True):
            """Open *location*, or switch to its tab. Positions are 0-based.

            A file that can't be read still gets a tab, which shows why.
            """
            tab = self.get_tab_from_location(location)
            if tab is None:
                if not create and not location.query_exists(None):
                    return None
                blank = self._blank_tab() if jump_to else None
                tab = ThorTab()
                tab.load_location(location)
                self._add_tab(tab, jump_to=jump_to)
                if blank is not None:
                    self.close_tab(blank)
            elif jump_to:
                self.set_active_tab(tab)
            if line_pos >= 0:
                self._jump_to_line(tab, line_pos, col=col_pos)
            return tab

        def _blank_tab(self):
            """The lone empty tab a window starts with, which a file replaces."""
            if len(self._tabs) != 1:
                return None
            document = self._tabs[0].get_document()
            blank = (document.is_untitled() and not document.get_modified()
                     and not document.text())
            return self._tabs[0] if blank else None

        def set_active_tab(self, tab) -> None:
            page = self._notebook.page_num(tab)
            if page >= 0:
                self._notebook.set_current_page(page)
                self._focus_editor_soon()

        def close_tab(self, tab) -> None:
            """Close without asking; see ``request_close_tab`` for user actions."""
            if tab is None:
                return
            push_closed_entry(self._closed_docs, closed_entry_from_tab(tab))
            page = self._notebook.page_num(tab)
            if page >= 0:
                self._notebook.remove_page(page)
            document = tab.get_document()
            for handler in getattr(tab, "_thor_document_handlers", ()):
                document.disconnect(handler)
            tab._thor_document_handlers = ()
            self.emit("tab-removed", tab)
            tab.destroy()
            self._focus_editor_soon()

        def close_tabs(self, tabs) -> None:
            for tab in list(tabs):
                self.close_tab(tab)

        def close_all_tabs(self) -> None:
            self.close_tabs(self._tabs)

        def reopen_last_closed(self):
            """Reopen the most recently closed file that still exists."""
            def open_existing(path: str, line: int, col: int):
                if not os.path.exists(path):
                    return None
                return self.open_file(path, line_pos=line, col_pos=col)

            return reopen_next_entry(self._closed_docs, open_existing)

        def _add_tab(self, tab, jump_to: bool = True) -> None:
            document = tab.get_document()
            label = Gtk.Label(label=document.get_short_name_for_display(), xalign=0.0)
            dot = Gtk.Label(label="•", no_show_all=True)
            close = Gtk.Button.new_from_icon_name("window-close", Gtk.IconSize.MENU)
            close.set_relief(Gtk.ReliefStyle.NONE)
            close.set_focus_on_click(False)
            close.set_tooltip_text("Close (Ctrl+W)")
            close.get_accessible().set_name("Close tab")
            close.connect("clicked", lambda *_: self.request_close_tab(tab))
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            box.pack_start(label, True, True, 0)
            box.pack_start(dot, False, False, 0)
            box.pack_start(close, False, False, 0)
            box.show_all()
            tab._thor_label, tab._thor_dot = label, dot
            tab._thor_document_handlers = (
                document.connect("modified-changed", lambda *_: self._update_tab_label(tab)),
                document.connect("changed", lambda *_: self._schedule_backup()),
            )
            self._apply_tab_settings(tab)
            document.set_style_scheme(theme.active_scheme())
            self._tabs.append(tab)
            page = self._notebook.append_page(tab, box)
            self._notebook.set_tab_reorderable(tab, True)
            tab.show()
            self._update_tab_label(tab)
            self.emit("tab-added", tab)
            if jump_to:
                self._notebook.set_current_page(page)
                self.emit("active-tab-changed", tab)
                self._focus_editor_soon()

        def _on_page_reordered(self, *_args) -> None:
            self._sync_tabs()
            self.emit("tabs-reordered")

        def _on_page_removed(self, *_args) -> None:
            self._sync_tabs()
            self._update_header()

        def _sync_tabs(self) -> None:
            self._tabs = [self._notebook.get_nth_page(i)
                          for i in range(self._notebook.get_n_pages())]

        def _on_switch_page(self, *_args) -> None:
            # The signal fires before the switch completes.
            def switched() -> bool:
                if not self._destroyed:
                    self.emit("active-tab-changed", self.get_active_tab())
                    self._update_header()
                    self.focus_active_editor()
                return GLib.SOURCE_REMOVE

            GLib.idle_add(switched)

        def _update_tab_label(self, tab) -> None:
            document = tab.get_document()
            tab._thor_dot.set_visible(document.get_modified())
            tab._thor_label.set_tooltip_text(document.get_path())
            self._update_header()

        def _update_header(self) -> None:
            document = self.get_active_document()
            if document is None:
                self.set_title("Thor")
                return
            dot = " •" if document.get_modified() else ""
            root = self._project_root()
            project = f" — {os.path.basename(root)}" if root else ""
            self.set_title(f"{document.get_short_name_for_display()}{dot}{project} — Thor")

        def _jump_to_line(self, tab, line: int, col: int = -1) -> None:
            document, view = tab.get_document(), tab.get_view()
            document.goto_line(line, max(0, col))

            def scroll() -> bool:
                # After layout, otherwise a freshly opened file stays at the top.
                if not self._destroyed and tab.get_parent() is not None:
                    view.scroll_to_mark(document.get_insert(), 0.1, False, 0, 0)
                return GLib.SOURCE_REMOVE

            GLib.idle_add(scroll)
            view.grab_focus()

        def go_to_line(self, line: int, col: int = 0) -> None:
            """Move the cursor in the active document (0-based)."""
            tab = self.get_active_tab()
            if tab is not None:
                self._jump_to_line(tab, line, col)

        # -- settings and appearance ------------------------------------
        def _editor_options(self, document, location=None) -> dict:
            location = location or document.get_location()
            language = document.get_language()
            return settings.current().editor_options(
                language.get_id() if language is not None else None,
                location.get_path() if location is not None else None)

        def _apply_tab_settings(self, tab) -> None:
            view = tab.get_view()
            view.apply_options(self._editor_options(tab.get_document()))
            view.set_wrap_mode(Gtk.WrapMode.WORD if self._word_wrap else Gtk.WrapMode.NONE)

        def apply_settings(self) -> None:
            """Re-read settings.toml and apply it to the whole window."""
            from . import fonts

            wrap = settings.current().explicit("editor", "word_wrap")
            if wrap is not None:
                self._word_wrap = wrap
            for tab in self._tabs:
                self._apply_tab_settings(tab)
            self._apply_theme()
            fonts.reload(self)
            self.emit("settings-changed")
            tab = self.get_active_tab()
            problems = settings.current().errors
            if problems and tab is not None:
                tab.show_message("Some settings were ignored.", " ".join(problems), error=False)

        def _apply_theme(self) -> None:
            scheme = theme.active_scheme()
            for document in self.get_documents():
                document.set_style_scheme(scheme)
            self._remove_css()
            css, screen = theme.editor_css(), Gdk.Screen.get_default()
            if css and screen is not None:
                self._css_provider = Gtk.CssProvider()
                self._css_provider.load_from_data(css)
                Gtk.StyleContext.add_provider_for_screen(
                    screen, self._css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        def _remove_css(self) -> None:
            provider, self._css_provider = self._css_provider, None
            screen = Gdk.Screen.get_default()
            if provider is not None and screen is not None:
                Gtk.StyleContext.remove_provider_for_screen(screen, provider)

        def set_theme(self, scheme_id: str) -> None:
            if settings.set_value("appearance", "theme", scheme_id):
                self.apply_settings()

        def toggle_statusbar(self) -> None:
            shown = settings.current().get("appearance", "statusbar")
            if settings.set_value("appearance", "statusbar", not shown):
                self.apply_settings()

        def toggle_word_wrap(self) -> bool:
            """Flip word wrap for all tabs and remember it; returns the new state."""
            self._word_wrap = not self._word_wrap
            settings.set_value("editor", "word_wrap", self._word_wrap)
            for tab in self._tabs:
                self._apply_tab_settings(tab)
            return self._word_wrap

        # -- keys -------------------------------------------------------
        def register_key_handler(self, fn) -> None:
            """Register ``fn(window, keyname, ctrl, shift, alt) -> bool``.

            Handlers run in registration order after the window's own
            shortcuts; the first to return True consumes the key. Use this
            rather than ``key-press-event`` so routing has a single owner.
            """
            if fn not in self._key_handlers:
                self._key_handlers.append(fn)

        def unregister_key_handler(self, fn) -> None:
            if fn in self._key_handlers:
                self._key_handlers.remove(fn)

        def _on_key_press(self, _widget, event) -> bool:
            parts = decode_key_event(event)
            return self.dispatch_key(*parts) if parts is not None else False

        def dispatch_key(self, keyname: str, ctrl: bool, shift: bool, alt: bool) -> bool:
            """Run the shortcut for a key; False when nothing handles it."""
            if ctrl and not alt and self._window_shortcut(keyname.lower(), shift):
                return True
            for fn in list(self._key_handlers):
                try:
                    if fn(self, keyname, ctrl, shift, alt):
                        return True
                except Exception:  # a broken feature must not block the others
                    logger.exception("key handler %r failed", fn)
            return False

        def _window_shortcut(self, key: str, shift: bool) -> bool:
            action = {
                ("s", False): self.save_active_tab,
                ("s", True): lambda: self.save_active_tab(save_as=True),
                ("o", False): self.prompt_open_file,
                ("o", True): self._app._prompt_open_folder
                if hasattr(self._app, "_prompt_open_folder") else None,
                ("n", False): self.create_tab,
                # Same path as the window manager's close button.
                ("q", False): self.close,
            }.get((key, shift))
            if action is None and (key, shift) == ("r", False):
                from .terminal import focus_in_panel

                if focus_in_panel(self):
                    return False  # the shell's history search
                action = self.toggle_word_wrap
            if action is None:
                return False
            action()
            return True

        # -- lifecycle --------------------------------------------------
        def _on_delete_event(self, *_args) -> bool:
            """True keeps the window open."""
            self._cancel_state_timers()
            self.save_panel_state()
            return not self._confirm_close_window()

        def _on_destroy(self, *_args) -> None:
            if self._destroyed:
                return
            self._destroyed = True  # pending idles check this
            self._cancel_state_timers()
            save_error = None
            try:
                self.save_panel_state()
                self.save_session_now()
            except Exception as e:  # teardown below must still run
                save_error = e
            detach_builtin_features(self)
            self._remove_css()
            if save_error is not None:
                logger.error("saving state on close failed", exc_info=save_error)
