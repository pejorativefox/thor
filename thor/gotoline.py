# -*- coding: utf-8 -*-
"""Go to Line (Ctrl+L)."""

from __future__ import annotations

import re


def parse_position(text: str) -> tuple[int, int] | None:
    """``"12"`` or ``"12:3"`` (1-based) as a 0-based ``(line, column)``."""
    match = re.fullmatch(r"\s*(\d{1,9})\s*(?:[:,]\s*(\d{1,9}))?\s*", text)
    if match is None:
        return None
    return max(0, int(match[1]) - 1), max(0, int(match[2] or 1) - 1)


def prompt_go_to_line(window) -> None:
    from gi.repository import Gtk  # type: ignore

    document = window.get_active_document()
    if document is None:
        return
    dialog = Gtk.Dialog(title="Go to Line", transient_for=window, modal=True)
    dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
    go = dialog.add_button("Go", Gtk.ResponseType.OK)
    dialog.set_default_response(Gtk.ResponseType.OK)
    line = document.get_iter_at_mark(document.get_insert()).get_line() + 1
    label = Gtk.Label(label=f"Line[:column], 1–{document.get_line_count()}", xalign=0.0)
    entry = Gtk.Entry(text=str(line), activates_default=True)
    label.set_mnemonic_widget(entry)
    entry.connect("changed", lambda *_: go.set_sensitive(parse_position(entry.get_text()) is not None))
    area = dialog.get_content_area()
    area.set_border_width(12)
    area.set_spacing(6)
    area.add(label)
    area.add(entry)
    area.show_all()
    try:
        position = parse_position(entry.get_text()) if dialog.run() == Gtk.ResponseType.OK else None
    finally:
        dialog.destroy()
    if position is not None:
        window.go_to_line(*position)


__all__ = ["parse_position", "prompt_go_to_line"]
