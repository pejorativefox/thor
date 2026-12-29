# -*- coding: utf-8 -*-
"""Window geometry, panel layout and session persistence for ThorWindow."""

from __future__ import annotations

import logging

from gi.repository import Gdk, GLib  # type: ignore

from .project import session
from .state import load_state, save_state

logger = logging.getLogger(__name__)

#: Dragging a pane emits ~60 position changes a second and every save is an
#: fsync'd rewrite, so saves are coalesced.
STATE_SAVE_DEBOUNCE_MS = 200
#: Unsaved text is backed up at most this often while typing.
BACKUP_INTERVAL_MS = 3000

MIN_SIDE, MIN_BOTTOM = 100, 80


class WindowStateMixin:
    """Expects ``_side_panel``, ``_bottom_panel``, ``_hpaned``, ``_vpaned``."""

    def _load_window_state(self) -> None:
        self._panel_state = load_state()
        self._save_state_timeout_id: int | None = None
        self._session_save_timeout_id: int | None = None
        self._backup_timeout_id: int | None = None
        self._saving_panel_state = False
        state = self._panel_state
        self.set_default_size(max(400, state["window_width"]), max(300, state["window_height"]))
        if state["window_x"] is not None and state["window_y"] is not None:
            self.move(state["window_x"], state["window_y"])
        if state["window_maximized"]:
            self.maximize()

    def _side_size(self) -> int:
        return max(MIN_SIDE, self._panel_state["side_panel_size"])

    def _bottom_size(self) -> int:
        return max(MIN_BOTTOM, self._panel_state["bottom_panel_size"])

    def _content_height(self) -> int:
        height = self._vpaned.get_allocated_height()
        return height if height > 1 else self.get_size()[1]

    def _connect_window_state(self) -> None:
        self._side_panel.connect("notify::visible", self._on_side_visible)
        self._bottom_panel.connect("notify::visible", self._on_bottom_visible)
        self._hpaned.connect("notify::position", self._on_side_resized)
        self._vpaned.connect("notify::position", self._on_bottom_resized)
        self._side_panel._notebook.connect(
            "switch-page", self._on_panel_page, "side_panel_active_page")
        self._bottom_panel._notebook.connect(
            "switch-page", self._on_panel_page, "bottom_panel_active_page")
        self.connect("configure-event", self._on_configure)
        self.connect("window-state-event", self._on_window_state)
        self.connect("unmap", lambda *_: self.save_panel_state())

    # -- panels ---------------------------------------------------------
    def _on_side_visible(self, panel, _pspec) -> None:
        shown = panel.get_visible()
        if shown and panel.get_n_items() == 0:
            panel.hide()  # never show an empty panel
            return
        panel.set_size_request(self._side_size() if shown else 0, -1)
        if not shown:
            self._hpaned.set_position(0)
        elif self._hpaned.get_position() == 0:
            self._hpaned.set_position(self._side_size())
        self._remember_visibility(panel, "side_panel_visible")

    def _on_bottom_visible(self, panel, _pspec) -> None:
        shown = panel.get_visible()
        if shown and panel.get_n_items() == 0:
            panel.hide()
            return
        size = self._bottom_size() if shown else 0
        panel.set_size_request(-1, size)
        self._vpaned.set_position(max(100, self._content_height() - size))
        self._remember_visibility(panel, "bottom_panel_visible")

    def _remember_visibility(self, panel, key: str) -> None:
        self.queue_resize()
        if panel.get_n_items() > 0:
            self._panel_state[key] = panel.get_visible()
            self.save_panel_state()

    def _on_side_resized(self, paned, _pspec) -> None:
        if self._side_panel.get_visible() and self._side_panel.get_n_items() > 0:
            position = paned.get_position()
            if position > 80:
                self._panel_state["side_panel_size"] = position
                self._schedule_state_save()

    def _on_bottom_resized(self, paned, _pspec) -> None:
        if self._bottom_panel.get_visible() and self._bottom_panel.get_n_items() > 0:
            size = self._content_height() - paned.get_position()
            if size > 50:
                self._panel_state["bottom_panel_size"] = size
                self._schedule_state_save()

    def _on_panel_page(self, _notebook, _page, number: int, key: str) -> None:
        self._panel_state[key] = number
        self._schedule_state_save()

    def _restore_panel_state(self) -> None:
        """Apply saved visibility, active pages and sizes to the panels."""
        state = self._panel_state
        panels = ((self._side_panel, "side"), (self._bottom_panel, "bottom"))
        # Read before set_target_visible(): showing a panel saves state.
        wanted = [(p, state[f"{n}_panel_visible"], state[f"{n}_panel_active_page"])
                  for p, n in panels]
        for panel, visible, page in wanted:
            panel.set_target_visible(visible)
            if 0 <= page < panel.get_n_items():
                panel._notebook.set_current_page(page)
        self._hpaned.set_position(self._side_size() if self._side_panel.get_visible() else 0)
        bottom = self._bottom_size() if self._bottom_panel.get_visible() else 0
        self._vpaned.set_position(max(100, self._content_height() - bottom))

    # -- geometry -------------------------------------------------------
    def _on_configure(self, _window, _event) -> bool:
        self._remember_geometry()
        self._schedule_state_save()
        return False

    def _on_window_state(self, _window, event) -> bool:
        self._panel_state["window_maximized"] = bool(
            event.new_window_state & Gdk.WindowState.MAXIMIZED)
        self._schedule_state_save()
        return False

    def _remember_geometry(self) -> None:
        state = self._panel_state
        state["window_maximized"] = self.is_maximized()
        if state["window_maximized"]:
            return
        width, height = self.get_size()
        if width > 100 and height > 100:
            state["window_width"], state["window_height"] = width, height
            state["window_x"], state["window_y"] = self.get_position()

    # -- saving ---------------------------------------------------------
    def save_panel_state(self) -> None:
        # Panel notifications can call back in here mid-save.
        if self._saving_panel_state:
            return
        self._saving_panel_state = True
        try:
            if self.get_mapped():
                self._remember_geometry()
            save_state(self._panel_state)
        finally:
            self._saving_panel_state = False

    def _schedule_state_save(self) -> None:
        self._save_state_timeout_id = self._restart_timer(
            self._save_state_timeout_id, STATE_SAVE_DEBOUNCE_MS, self._fire_state_save)

    def _fire_state_save(self) -> bool:
        self._save_state_timeout_id = None
        self.save_panel_state()
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _restart_timer(source: int | None, delay_ms: int, callback) -> int:
        if source is not None:
            GLib.source_remove(source)
        return GLib.timeout_add(delay_ms, callback)

    def _schedule_session_save(self) -> None:
        """Save open tabs soon (tabs opened, closed, moved or switched)."""
        if not self._destroyed:
            self._session_save_timeout_id = self._restart_timer(
                self._session_save_timeout_id, session.SESSION_SAVE_DEBOUNCE_MS,
                self._fire_session_save)

    def _fire_session_save(self) -> bool:
        self._session_save_timeout_id = None
        self.save_session_now()
        return GLib.SOURCE_REMOVE

    def _schedule_backup(self) -> None:
        """Back up unsaved text within a few seconds of an edit.

        The timer is deliberately not restarted by further edits, so
        continuous typing cannot postpone the backup forever.
        """
        if self._backup_timeout_id is None and not self._destroyed:
            self._backup_timeout_id = GLib.timeout_add(BACKUP_INTERVAL_MS, self._fire_backup)

    def _fire_backup(self) -> bool:
        self._backup_timeout_id = None
        self.save_session_now()
        return GLib.SOURCE_REMOVE

    def save_session_now(self) -> bool:
        """Persist open tabs and unsaved text.

        True when every unsaved document is safely backed up.
        """
        root = session.session_root(self)
        if session.is_loose(root) and self._close_confirmed:
            # The user has decided about every edit; only crashes come back.
            session.discard(root)
            return False
        if session.save_for_root(root, self) is None:
            return False
        return session.all_backed_up(root, self)

    def _cancel_state_timers(self) -> None:
        for name in ("_save_state_timeout_id", "_session_save_timeout_id", "_backup_timeout_id"):
            source = getattr(self, name)
            if source is not None:
                GLib.source_remove(source)
                setattr(self, name, None)
