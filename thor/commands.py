# -*- coding: utf-8 -*-
"""Every user-facing command, as listed in the command palette.

A command with a ``key`` runs through the window's key router, so the
palette entry and the shortcut it shows can't drift apart.
"""

from __future__ import annotations

from . import settings, theme
from .gotoline import prompt_go_to_line


def _parse(shortcut: str) -> tuple[str, bool, bool, bool]:
    *modifiers, key = shortcut.split("+")
    names = {"PageUp": "Page_Up", "PageDown": "Page_Down", "`": "grave"}
    return names.get(key, key.lower()), "Ctrl" in modifiers, "Shift" in modifiers, "Alt" in modifiers


#: label, shortcut. These run whatever the shortcut runs.
SHORTCUTS = (
    ("New File", "Ctrl+N"),
    ("Open File…", "Ctrl+O"),
    ("Open Folder…", "Ctrl+Shift+O"),
    ("Save", "Ctrl+S"),
    ("Save As…", "Ctrl+Shift+S"),
    ("Reopen Closed Tab", "Ctrl+Shift+T"),
    ("Go to File…", "Ctrl+P"),
    ("Next Tab", "Ctrl+PageDown"),
    ("Previous Tab", "Ctrl+PageUp"),
    ("Find", "Ctrl+F"),
    ("Find and Replace", "Ctrl+H"),
    ("Find in Files", "Ctrl+Shift+F"),
    ("Toggle All Panels", "Ctrl+B"),
    ("Toggle Bottom Panel", "Ctrl+J"),
    ("Toggle Side Panel", "Ctrl+E"),
    ("Toggle Word Wrap", "Ctrl+R"),
    ("New Terminal", "Ctrl+Alt+T"),
    ("Close Terminal", "Ctrl+Shift+W"),
    ("Focus Terminal", "Ctrl+`"),
    ("Quit", "Ctrl+Q"),
)


def open_settings(window) -> None:
    window.open_file(settings.ensure_file(), jump_to=True)


def _document_commands(window) -> list[tuple]:
    tab = window.get_active_tab()
    if tab is None:
        return []
    document = tab.get_document()
    return [
        ("Close Tab", "Ctrl+W", lambda: window.request_close_tab(tab)),
        ("Go to Line…", "Ctrl+L", lambda: prompt_go_to_line(window)),
        ("Use LF Line Endings", "", lambda: document.convert_newlines("\n")),
        ("Use CRLF Line Endings", "", lambda: document.convert_newlines("\r\n")),
        ("Use UTF-8 Encoding", "", lambda: document.set_encoding("utf-8")),
    ]


def _csharp_commands(window) -> list[tuple]:
    manager = getattr(window, "_csharp_manager", None)
    if manager is None:
        return []
    commands = []
    if manager._model is not None:
        commands += [
            ("C#: Build Solution", "", manager._build_solution),
            ("C#: Run All Tests", "", manager._run_all_tests),
            ("C#: Restore Packages", "", manager._restore),
        ]
    document = window.get_active_document()
    path = document.get_path() if document is not None else None
    if path and path.endswith((".cs", ".csx")):
        commands.append(
            ("C#: Format Document", "Shift+Alt+F", lambda: manager._format_doc_path(path)))
    return commands


def get_commands(window) -> list[dict]:
    from .fonts import choose_all

    def shortcut(key: str):
        return lambda: window.dispatch_key(*_parse(key))

    commands = [(label, key, shortcut(key)) for label, key in SHORTCUTS]
    if hasattr(window, "get_active_tab"):
        commands += _document_commands(window)
        commands += _csharp_commands(window)
    commands += [
        ("Save All", "", lambda: window.save_all()),
        ("New Window", "", lambda: window._app._new_window()),
        ("Toggle Status Bar", "", lambda: window.toggle_statusbar()),
        ("Edit Settings file", "", lambda: open_settings(window)),
        ("Select Fonts", "", lambda: choose_all(window)),
        ("About Thor", "", lambda: window._app._show_about()),
    ]
    commands += [(f"Theme: {name}", "", lambda scheme=scheme: window.set_theme(scheme))
                 for scheme, name in theme.available()]
    commands.sort(key=lambda command: command[0].lower())
    return [{"label": label, "shortcut": key, "run": run} for label, key, run in commands]


__all__ = ["SHORTCUTS", "get_commands", "open_settings"]
