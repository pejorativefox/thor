# -*- coding: utf-8 -*-
"""Turning command-line arguments into a folder, files and positions."""

from __future__ import annotations

import os
import re


def _split_location_arg(arg: str) -> tuple[str, int | None, int | None]:
    """Return (path_without_line, line_or_None, col_or_None) for file:line[:col] / file(line[,col]) forms."""
    if os.path.exists(os.path.expanduser(arg)):
        return arg, None, None  # the name itself contains a colon or parentheses
    m = re.match(r"^(.*?)\((\d+)(?:[,:](\d+))?\)\s*$", arg)
    if m:
        try:
            line = max(1, int(m.group(2)))
            col = max(1, int(m.group(3))) if m.group(3) else None
            return m.group(1).strip(), line, col
        except (TypeError, ValueError):
            return arg, None, None
    m = re.match(r"^(.*?):(\d+)(?::(\d+))?\s*$", arg)
    if m:
        cand = m.group(1).strip()
        if cand:
            # Treat as line suffix when it looks like a path; avoids splitting
            # option-like strings while still handling `file.cs:10`, `a/b:10:5`.
            looks_like_path = os.path.exists(cand) or os.path.isfile(cand) or "." in os.path.basename(cand) or "/" in cand
            # Accept either obvious path shape or any non-option cand — covers
            # new files that don't exist yet.
            if looks_like_path or not cand.startswith("-"):
                try:
                    line = max(1, int(m.group(2)))
                    col = max(1, int(m.group(3))) if m.group(3) else None
                    return cand, line, col
                except (TypeError, ValueError):
                    pass
    return arg, None, None


def _resolve_initial_target(args: list[str], cwd: str | None = None) -> tuple[str | None, list[str]]:
    """First non-option arg is file/folder target; rest are extra files.

    Returns (folder, files). For callers needing line numbers use
    _resolve_initial_target_with_lines().
    """
    folder, files, _lines = _resolve_initial_target_with_lines(args, cwd=cwd)
    return folder, files


def _resolve_initial_target_with_lines(
    args: list[str], cwd: str | None = None
) -> tuple[str | None, list[str], dict[str, tuple[int, int | None]]]:
    """Like _resolve_initial_target but also returns {abspath: (line, col)} for +N[:M] / file:line[:col]."""
    folder: str | None = None
    files: list[str] = []
    file_locs: dict[str, tuple[int, int | None]] = {}
    pending_loc: tuple[int, int | None] | None = None
    for a in args[1:]:
        if a in ("--help", "-h", "--version", "-v", "--new-window", "-n"):
            continue
        if a.startswith("+"):
            parts = a[1:].split(":")
            if parts[0].isdigit():
                try:
                    line = max(1, int(parts[0]))
                    col = max(1, int(parts[1])) if len(parts) > 1 and parts[1].isdigit() else None
                    pending_loc = (line, col)
                except (TypeError, ValueError):
                    pending_loc = None
                continue
        if a.startswith("-"):
            continue
        path_part, line_from_suffix, col_from_suffix = _split_location_arg(a)
        if line_from_suffix is not None:
            loc = (line_from_suffix, col_from_suffix)
        else:
            loc = pending_loc
        pending_loc = None

        if cwd and not os.path.isabs(os.path.expanduser(path_part)):
            p = os.path.abspath(os.path.join(cwd, os.path.expanduser(path_part)))
        else:
            p = os.path.abspath(os.path.expanduser(path_part))

        if loc is not None:
            files.append(p)
            file_locs[p] = loc
        elif os.path.isdir(p) and folder is None:
            folder = p
        elif os.path.isfile(p) or os.path.exists(p):
            files.append(p)
        elif path_part.endswith("/"):
            if folder is None:
                folder = p
        else:
            files.append(p)  # a new file, with or without an extension
    if folder is None and not files:
        # default to cwd (like `thor .`)
        folder = cwd or os.getcwd()
    return folder, files, file_locs


def _argv_has_path_arg(args: list[str]) -> bool:
    """True when argv carries at least one file/folder target arg.

    Skips help/version/new-window flags, other `-x` options, and lone
    `+line` markers. A defaulted cwd folder (bare `thor`) yields False;
    an explicit `thor .` yields True.
    """
    for a in args[1:]:
        if a in ("--help", "-h", "--version", "-v", "--new-window", "-n"):
            continue
        if a.startswith("-"):
            continue
        if a.startswith("+"):
            parts = a[1:].split(":")
            if parts and parts[0] and parts[0].isdigit():
                continue
        return True
    return False
