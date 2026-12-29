# -*- coding: utf-8 -*-
"""Go to definition, find references and hover help.

Part of ``CSharpManager``, which owns all the state used here.
"""

from __future__ import annotations

import logging
import os

from .common import (
    GLib,
    Gio,
    buffer_text,
    intel,
)

logger = logging.getLogger(__name__)


class NavigationMixin:
    # -- navigation / hover ------------------------------------------
    def _jump_to(self, path: str, line0: int, char0: int = 0) -> None:
        try:
            location = Gio.File.new_for_path(path)
        except Exception as e:
            logger.debug(f"jump: bad path {path}: {e!r}")
            return
        existing = None
        try:
            existing = self.window.get_tab_from_location(location)
        except Exception:
            existing = None
        try:
            if existing is not None:
                self.window.set_active_tab(existing)
            else:
                # ThorWindow signature: (location, encoding=None,
                # line_pos=-1, col_pos=-1, create=True, jump_to=True).
                self.window.create_tab_from_location(
                    location,
                    encoding=None,
                    line_pos=max(0, line0),
                    col_pos=max(0, char0),
                    create=True,
                    jump_to=True,
                )
        except Exception as e:
            logger.debug(f"jump open failed: {e!r}")
            if self.output is not None:
                self.output.append(f"Cannot open {path}: {e}\n")
            return

        def _go() -> bool:
            doc = self._find_doc(path)
            if doc is None:
                return False
            try:
                text = buffer_text(doc)
                off = intel.position_to_offset(text, max(0, line0), max(0, char0))
            except Exception:
                off = -1
            try:
                if off >= 0:
                    doc.place_cursor(doc.get_iter_at_offset(off))
                else:
                    doc.goto_line(max(0, line0))
            except Exception:
                try:
                    doc.place_cursor(doc.get_iter_at_line(max(0, line0)))
                except Exception:
                    return False
            try:
                view = self.window.get_active_view()
                if view is not None:
                    view.scroll_to_cursor()
                    view.grab_focus()
            except Exception:
                pass
            return False

        try:
            GLib.idle_add(_go)
        except Exception:
            _go()

    def _open_file(self, path: str) -> None:
        self._jump_to(path, 0, 0)

    def _on_goto_definition(self, _tracker, path: str, line: int, char: int) -> None:
        if not self._roslyn_ready():
            self._warn_completion_once(
                f"nav-not-ready-{getattr(self.roslyn, 'state', '?')}",
                f"Roslyn server is {getattr(self.roslyn, 'state', '?')!r}; go-to-definition skipped for {path}.",
                "Roslyn not ready — definition unavailable yet.",
            )
            return
        self._flush_completion_doc(path)
        self.roslyn.request(
            "textDocument/definition",
            intel.position_params(path, line, char),
            self._on_definition_response,
        )

    def _on_definition_response(self, message: dict) -> None:
        targets = intel.parse_locations(message)
        if not targets:
            if self.output is not None:
                self.output.set_status("No definition found.")
            return
        first = targets[0]
        self._jump_to(first.path, first.line, first.character)
        if len(targets) > 1 and self.output is not None:
            self.output.set_problems(
                [("definition", os.path.basename(t.path), t.line + 1, self._problems_message(t.path), t.path) for t in targets]
            )
            self.output.show_problems()

    def _on_find_references(self, _tracker, path: str, line: int, char: int) -> None:
        if not self._roslyn_ready():
            self._warn_completion_once(
                f"nav-not-ready-{getattr(self.roslyn, 'state', '?')}",
                f"Roslyn server is {getattr(self.roslyn, 'state', '?')!r}; find-references skipped for {path}.",
                "Roslyn not ready — references unavailable yet.",
            )
            return
        self._flush_completion_doc(path)
        params = intel.position_params(path, line, char)
        params["context"] = {"includeDeclaration": True}
        self.roslyn.request("textDocument/references", params, self._on_references_response)

    def _on_references_response(self, message: dict) -> None:
        targets = intel.parse_locations(message)
        if self.output is None:
            return
        if not targets:
            self.output.set_status("No references found.")
            return
        self.output.set_problems(
            [("reference", os.path.basename(t.path), t.line + 1, self._problems_message(t.path), t.path) for t in targets]
        )
        self.output.show_problems()
        self.output.set_status(f"{len(targets)} reference(s).")

    def _on_hover_request(self, _tracker, path: str, line: int, char: int) -> None:
        if not self._roslyn_ready() or self.tracker is None:
            return
        self._flush_completion_doc(path)
        try:
            seq = self.tracker.last_hover_seq()
        except Exception:
            seq = None
        self.roslyn.request(
            "textDocument/hover",
            intel.position_params(path, line, char),
            lambda message: self._on_hover_response(message, seq),
        )

    def _on_hover_response(self, message: dict, seq) -> None:
        tracker = self.tracker
        if tracker is None:
            return
        try:
            text = intel.parse_hover(message)
        except Exception as e:
            logger.debug(f"hover parse failed: {e!r}")
            return
        try:
            tracker.show_hover_text(text, seq)
        except TypeError:
            # Older/test doubles with show_hover_text(text): retry unpaired.
            try:
                tracker.show_hover_text(text)
            except Exception as e:
                logger.debug(f"hover deliver failed: {e!r}")
        except Exception as e:
            logger.debug(f"hover deliver failed: {e!r}")
