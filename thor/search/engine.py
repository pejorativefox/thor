# -*- coding: utf-8 -*-
"""Project-wide text search (GTK-free, runs on a worker thread)."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from .. import fileio
from ..fuzzy.files import list_project_files

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_MATCHES = 5000
#: Long lines (minified files) are shown as a window around the match.
_PREVIEW_CHARS = 200


@dataclass(frozen=True)
class Query:
    text: str
    case_sensitive: bool = False
    whole_word: bool = False
    regex: bool = False

    def compile(self) -> re.Pattern:
        """Raises ``re.error`` for an invalid expression."""
        pattern = self.text if self.regex else re.escape(self.text)
        if self.whole_word:
            pattern = rf"(?<!\w)(?:{pattern})(?!\w)"
        return re.compile(pattern, 0 if self.case_sensitive else re.IGNORECASE)


@dataclass(frozen=True)
class Match:
    line: int  # 0-based
    column: int  # 0-based
    preview: str
    start: int  # match position within preview
    end: int


@dataclass
class FileMatches:
    path: str
    relpath: str
    matches: list[Match] = field(default_factory=list)


def _match(line_number: int, line: str, start: int, end: int) -> Match:
    offset = max(0, start - _PREVIEW_CHARS // 3) if len(line) > _PREVIEW_CHARS else 0
    preview = line[offset:offset + _PREVIEW_CHARS]
    if offset == 0:
        stripped = preview.lstrip()
        offset, preview = len(preview) - len(stripped), stripped
    return Match(line_number, start, preview,
                 max(0, start - offset), max(0, min(end - offset, len(preview))))


def search_text(text: str, pattern: re.Pattern, limit: int) -> list[Match]:
    found: list[Match] = []
    # Same line breaks as GtkTextBuffer, so line numbers agree.
    for number, line in enumerate(re.split(r"\r\n|[\n\r\u2029]", text)):
        for hit in pattern.finditer(line):
            if hit.end() > hit.start():
                found.append(_match(number, line, *hit.span()))
                if len(found) >= limit:
                    return found
    return found


def _read(path: str) -> str | None:
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            return None
        return fileio.read_text(path)[0]
    except (OSError, fileio.FileLoadError):
        return None


def search(root: str, query: Query, open_documents: dict[str, str] | None = None,
           cancelled: Callable[[], bool] = lambda: False) -> Iterator[FileMatches]:
    """Yield matches file by file, at most ``MAX_MATCHES`` in total.

    *open_documents* maps paths to unsaved text that replaces the file's.
    """
    pattern = query.compile()
    unsaved = open_documents or {}
    remaining = MAX_MATCHES
    for path in list_project_files(root):
        if cancelled() or remaining <= 0:
            return
        text = unsaved[path] if path in unsaved else _read(path)
        matches = search_text(text, pattern, remaining) if text else []
        if matches:
            remaining -= len(matches)
            yield FileMatches(path, os.path.relpath(path, root), matches)
