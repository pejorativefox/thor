# -*- coding: utf-8 -*-
"""History of closed file tabs, for Ctrl+Shift+T (GTK-free).

Entries are ``(path, line, col)`` with 0-based positions, -1 meaning
"unknown". Untitled tabs are not remembered: there is no file to reopen.
"""

from __future__ import annotations

from .util import doc_path

#: Max entries kept per window.
CLOSED_HISTORY_LIMIT = 25


def closed_entry_from_tab(tab) -> tuple[str, int, int] | None:
    path = doc_path(tab.get_document())
    if not path:
        return None
    view = tab.get_view()
    if view is None:
        return path, -1, -1
    buffer = view.get_buffer()
    cursor = buffer.get_iter_at_mark(buffer.get_insert())
    return path, cursor.get_line(), cursor.get_line_offset()


def push_closed_entry(stack: list, entry: tuple | None) -> None:
    if entry is not None:
        stack.append(entry)
        del stack[:-CLOSED_HISTORY_LIMIT]


def pop_closed_entry(stack: list) -> tuple | None:
    return stack.pop() if stack else None


def reopen_next_entry(stack: list, open_fn):
    """Pop entries until ``open_fn(path, line, col)`` returns a tab."""
    while stack:
        entry = stack.pop()
        if len(entry) == 3 and entry[0]:
            tab = open_fn(*entry)
            if tab is not None:
                return tab
    return None
