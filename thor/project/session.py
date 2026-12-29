# -*- coding: utf-8 -*-
"""Per-project-root session persistence (open tabs + cursor + unsaved content).

Saved per open project root under the XDG state dir (not the cache: these
files can hold the only copy of unsaved work)::

    $XDG_STATE_HOME/thor/sessions/<sha256(root)[:32]>.json
    $XDG_STATE_HOME/thor/sessions/<sha256(root)[:32]>-unsaved/<backup>.bak

A window without a project uses the root ``loose:<pid>``. Its session exists
only while it holds unsaved edits, so one left by a dead process means a crash.

Headless-safe: no GTK import. All window/tab access is duck-typed so unit
tests can use FakeWindow/FakeDoc stand-ins. GTK-specific work (opening tabs,
cursor placement) degrades gracefully when the window lacks those methods.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil

from thor import fileio, xdg

logger = logging.getLogger(__name__)

SESSION_VERSION = 1
SESSION_SAVE_DEBOUNCE_MS = 500
MAX_TABS = 100
#: Matches the largest file Thor opens, with room for UTF-8 growth.
MAX_BACKUP_BYTES = 2 * fileio.MAX_LOAD_BYTES
MAX_TOTAL_BACKUP_BYTES = 100 * 1024 * 1024
_LOOSE = "loose:"


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

def canonical_root(root: str | None) -> str | None:
    """Normalized absolute realpath of a project root, or None when empty."""
    if not root or not isinstance(root, str):
        return None
    if root.startswith(_LOOSE):
        return root
    try:
        return os.path.realpath(os.path.abspath(os.path.expanduser(root)))
    except (OSError, ValueError):
        logger.debug("session canonical root failed for %r", root, exc_info=True)
        return None


def session_key(root: str) -> str:
    """Stable 32-char hex key for a project root."""
    canon = canonical_root(root) or str(root)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:32]


def _sessions_base(base: str | None = None) -> str:
    if base:
        return os.path.join(os.path.abspath(base), "thor", "sessions")
    current = os.path.join(xdg.state_home(), "thor", "sessions")
    legacy = os.path.join(xdg.cache_home(), "thor", "sessions")
    if not os.path.exists(current) and os.path.isdir(legacy):
        # Older versions kept sessions in the cache. Copied, not moved, so
        # an older Thor still finds its own.
        try:
            shutil.copytree(legacy, current)
        except OSError:
            logger.warning("could not migrate sessions from %s", legacy, exc_info=True)
    return current


def session_path_for_root(root: str, base: str | None = None) -> str:
    return os.path.join(_sessions_base(base), session_key(root) + ".json")


def unsaved_dir_for_root(root: str, base: str | None = None) -> str:
    return os.path.join(_sessions_base(base), session_key(root) + "-unsaved")


def _is_unsafe_root(root: str) -> bool:
    from . import is_unsafe_root

    return bool(is_unsafe_root(root))


# ---------------------------------------------------------------------------
# Window introspection (duck-typed)
# ---------------------------------------------------------------------------

def get_window_root(window) -> str | None:
    """Project root currently associated with window, or None.

    Prefers the attached project browser's live root, falls back to the
    window's initial folder. Returns the canonical path.
    """
    if window is None:
        return None
    browser = getattr(window, "_thor_project_browser", None)
    for root in (getattr(browser, "_root_dir", None), getattr(window, "_initial_folder", None)):
        if isinstance(root, str) and root and os.path.isdir(root):
            return canonical_root(root)
    return None


def session_root(window) -> str:
    """The root to save *window*'s session under."""
    root = get_window_root(window)
    return root if root and not _is_unsafe_root(root) else f"{_LOOSE}{os.getpid()}"


def is_loose(root: str) -> bool:
    return root.startswith(_LOOSE)


def discard(root: str, base: str | None = None) -> None:
    """Delete the saved session of *root* and its backups."""
    shutil.rmtree(unsaved_dir_for_root(root, base=base), ignore_errors=True)
    try:
        os.unlink(session_path_for_root(root, base=base))
    except FileNotFoundError:
        pass


def _is_running(pid: int) -> bool:
    """Whether *pid* is a Thor process (pids are reused after a reboot)."""
    if pid == os.getpid():
        return False  # asked at startup: an earlier process had this pid
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return b"thor" in f.read()
    except FileNotFoundError:
        return False
    except OSError:
        return True


def claim_crashed(base: str | None = None) -> str | None:
    """Take over the session of a crashed window without a project, if any."""
    own = f"{_LOOSE}{os.getpid()}"
    folder = _sessions_base(base)
    try:
        names = [name for name in os.listdir(folder) if name.endswith(".json")]
    except OSError:
        return None
    for name in names:
        path = os.path.join(folder, name)
        try:
            with open(path, encoding="utf-8") as f:
                root = json.load(f).get("root")
            if not isinstance(root, str) or not is_loose(root):
                continue
            if _is_running(int(root[len(_LOOSE):])):
                continue
            if root != own:
                # The first rename decides between two windows starting at once.
                os.rename(path, session_path_for_root(own, base=base))
                os.rename(path[:-len(".json")] + "-unsaved", unsaved_dir_for_root(own, base=base))
            return own
        except (OSError, ValueError, AttributeError):
            logger.debug("cannot claim session %s", path, exc_info=True)
    return None


def _doc_location_path(doc) -> str | None:
    location = doc.get_location()
    path = location.get_path() if location is not None else None
    return os.path.abspath(path) if path else None


def _doc_cursor(doc) -> tuple[int, int]:
    """0-based (line, col) of the cursor."""
    cursor = doc.get_iter_at_mark(doc.get_insert())
    return cursor.get_line(), cursor.get_line_offset()


def _doc_text(doc) -> str:
    return doc.get_text(*doc.get_bounds(), True)


def _active_index(window, tabs: list) -> int:
    active = window.get_active_tab() if hasattr(window, "get_active_tab") else None
    for i, tab in enumerate(tabs):
        if tab is active:
            return i
    return 0


def _window_tabs(window) -> list:
    return list(getattr(window, "_tabs", None) or window.get_documents() or [])


def collect_tabs(window) -> tuple[list[dict], int]:
    """Collect saveable tab entries + active index from window.

    Entries: {path: str|None, line: int, col: int, modified: bool, text: str|None}.
    Untitled unmodified tabs are skipped (no path, nothing to restore).
    """
    tabs = _window_tabs(window)
    # _tabs may hold ThorTab objects or bare docs in tests; normalize.
    entries: list[dict] = []
    for tab in tabs[:MAX_TABS]:
        doc = tab.get_document() if hasattr(tab, "get_document") else tab
        if doc is None:
            continue
        path = _doc_location_path(doc)
        modified = bool(doc.get_modified())
        line, col = _doc_cursor(doc)
        text = _doc_text(doc) if modified else None
        if path is None and (not modified or not text):
            continue
        entries.append(
            {"path": path, "line": int(line), "col": int(col),
             "modified": bool(modified), "text": text}
        )
    return entries, _active_index(window, tabs[:MAX_TABS])


# ---------------------------------------------------------------------------
# Save / load
# ---------------------------------------------------------------------------

def _write_private(path: str, data: bytes, fsync: bool = True) -> bool:
    try:
        fileio.write_atomic(path, data, mode=0o600, fsync=fsync)
    except OSError:
        logger.warning("session write failed for %s", path, exc_info=True)
        return False
    return True


def _sanitize_backup_name(index: int, path: str | None) -> str:
    base = os.path.basename(path) if path else "untitled"
    safe = "".join(c if (c.isalnum() or c in (".", "-", "_")) else "_" for c in base)[:40] or "file"
    # Pid-suffixed so two processes sharing a root (e.g. --new-window
    # duplicates) never collide on 000-name.bak names.
    return f"{index:03d}-{os.getpid()}-{safe}.bak"


def save_for_root(root: str, window, base: str | None = None) -> str | None:
    """Collect window tabs and persist them for root. Returns path or None."""
    canon = canonical_root(root)
    if not canon or window is None:
        return None
    if not is_loose(canon) and (not os.path.isdir(canon) or _is_unsafe_root(canon)):
        logger.debug("session save: refusing root %r", canon)
        return None
    entries, active = collect_tabs(window)
    if is_loose(canon) and not any(entry["modified"] for entry in entries):
        discard(canon, base=base)
        return None
    session_path = session_path_for_root(canon, base=base)
    unsaved_dir = unsaved_dir_for_root(canon, base=base)
    files: list[dict] = []
    valid_backups: set[str] = set()
    total_bytes = 0
    try:
        os.makedirs(unsaved_dir, mode=0o700, exist_ok=True)
    except OSError:
        logger.warning("cannot create %s", unsaved_dir, exc_info=True)
        return None
    for i, entry in enumerate(entries):
        record: dict = {"path": entry["path"], "line": entry["line"], "col": entry["col"],
                        "backup": None, "mtime": None}
        files.append(record)
        if not entry["modified"] or entry["text"] is None:
            continue
        data = entry["text"].encode("utf-8", "surrogatepass")
        if len(data) > MAX_BACKUP_BYTES or total_bytes + len(data) > MAX_TOTAL_BACKUP_BYTES:
            logger.warning("unsaved text of %r is too large to back up", entry["path"])
            continue
        name = _sanitize_backup_name(i, entry["path"])
        if _write_private(os.path.join(unsaved_dir, name), data, fsync=False):
            valid_backups.add(name)
            record["backup"] = name
            record["mtime"] = _baseline_mtime(entry["path"])
            total_bytes += len(data)
    payload = {"version": SESSION_VERSION, "root": canon,
               "active": max(0, min(active, max(0, len(files) - 1))), "files": files}
    if not _write_private(session_path, (json.dumps(payload, indent=1) + "\n").encode("utf-8")):
        return None
    # Prune stale backups best-effort. One editor per process means a
    # --new-window duplicate may share this root: never delete a sibling
    # process's recent .bak files — only our own stale names plus files
    # older than 7 days (crashed owners).
    try:
        import time as _time

        now = _time.time()
        own_tag = f"-{os.getpid()}-"
        for name in os.listdir(unsaved_dir):
            if name in valid_backups or not name.endswith(".bak"):
                continue
            try:
                full = os.path.join(unsaved_dir, name)
                if own_tag in name:
                    os.unlink(full)
                else:
                    try:
                        if now - os.path.getmtime(full) > 7 * 86400:
                            os.unlink(full)
                    except OSError:
                        pass
            except OSError:
                logger.debug("session backup prune failed for %s", name, exc_info=True)
    except OSError:
        logger.debug("session backup prune scan failed", exc_info=True)
    return session_path


def _baseline_mtime(path: str | None) -> float | None:
    """mtime of the version on disk that the unsaved edits are based on."""
    from thor import autoreload

    return autoreload.baseline_mtime(path) if path else None


def all_backed_up(root: str, window, base: str | None = None) -> bool:
    """True when the saved session holds every modified document's text."""
    saved = load_for_root(root, base=base)
    entries, _active = collect_tabs(window)
    tabs = _window_tabs(window)
    if saved is None or len(tabs) > MAX_TABS or len(saved["files"]) != len(entries):
        return False
    return all(record["backup"] is not None
               for record, entry in zip(saved["files"], entries) if entry["modified"])


def load_for_root(root: str, base: str | None = None) -> dict | None:
    """Load and validate the saved session for root, or None."""
    canon = canonical_root(root)
    if not canon:
        return None
    path = session_path_for_root(canon, base=base)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.warning("session %s is unreadable", path, exc_info=True)
        return None
    if not isinstance(data, dict):
        return None
    files = data.get("files", [])
    if not isinstance(files, list):
        return None
    cleaned: list[dict] = []
    for item in files[:MAX_TABS]:
        if not isinstance(item, dict):
            continue
        p = item.get("path")
        if p is not None and not isinstance(p, str):
            continue
        try:
            line = max(0, int(item.get("line", 0)))
        except (TypeError, ValueError):
            line = 0
        try:
            col = max(0, int(item.get("col", 0)))
        except (TypeError, ValueError):
            col = 0
        backup = item.get("backup")
        if backup is not None and not isinstance(backup, str):
            backup = None
        if backup and (os.sep in backup or "/" in backup or ".." in backup):
            backup = None
        mtime = item.get("mtime")
        if isinstance(mtime, bool) or not isinstance(mtime, (int, float)):
            mtime = None
        cleaned.append({"path": p, "line": line, "col": col, "backup": backup,
                        "mtime": mtime})
    try:
        active = max(0, int(data.get("active", 0)))
    except (TypeError, ValueError):
        active = 0
    return {"version": 1, "root": canon, "active": active, "files": cleaned}


def read_backup(root: str, backup_name: str, base: str | None = None) -> str | None:
    """Read stashed unsaved text for a backup entry, or None."""
    if not backup_name or os.sep in backup_name or "/" in backup_name or ".." in backup_name:
        return None
    canon = canonical_root(root)
    if not canon:
        return None
    try:
        dest = os.path.join(unsaved_dir_for_root(canon, base=base), backup_name)
        if os.path.getsize(dest) > MAX_BACKUP_BYTES + 1024:
            return None
        with open(dest, "rb") as f:
            return f.read().decode("utf-8", "surrogatepass")
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Merge (pure, headless-testable)
# ---------------------------------------------------------------------------

def merge_file_lists(session_files: list[dict] | None,
                     extra_files: list[str] | None) -> tuple[list[dict], int]:
    """Merge session entries with explicitly requested files.

    Extras are appended (deduped by abspath) and win the active index when
    present; otherwise the session's order/active is kept. Returns
    (ordered_entries, active_index) where extras are {path, line: -1, col: -1}.
    """
    ordered: list[dict] = [dict(f) for f in (session_files or []) if isinstance(f, dict)]
    seen: set[str] = set()
    for f in ordered:
        p = f.get("path")
        if isinstance(p, str):
            seen.add(os.path.abspath(p))
    active = -1
    extras = [e for e in (extra_files or []) if isinstance(e, str) and e]
    for e in extras:
        ap = os.path.abspath(e)
        if ap in seen:
            active = next((i for i, f in enumerate(ordered) if f.get("path") and os.path.abspath(f["path"]) == ap), active)
            continue
        seen.add(ap)
        ordered.append({"path": ap, "line": -1, "col": -1, "backup": None})
        active = len(ordered) - 1
    return ordered, active


# ---------------------------------------------------------------------------
# GTK restore / continuous-save wiring (duck-typed, best-effort)
# ---------------------------------------------------------------------------

def _apply_backup_text(tab, text: str) -> None:
    doc = tab.get_document() if hasattr(tab, "get_document") else tab
    undoable = hasattr(doc, "begin_not_undoable_action")
    if undoable:
        doc.begin_not_undoable_action()
    try:
        doc.set_text(text)
    finally:
        if undoable:
            doc.end_not_undoable_action()
    doc.set_modified(True)


def _flag_if_changed_since(window, tab, path: str | None, mtime: float | None) -> None:
    """Warn before a restored edit overwrites a file changed in the meantime."""
    if not path or mtime is None:
        return
    try:
        changed = os.path.getmtime(path) != mtime
    except OSError:
        return
    if changed:
        from thor import autoreload

        autoreload.mark_conflict(window, tab.get_document())


def _place_cursor(window, tab, line: int, col: int) -> None:
    jump = getattr(window, "_jump_to_line", None)
    if callable(jump) and line >= 0:
        jump(tab, line, col=col if col >= 0 else -1)


def restore_into_window(window, root: str | None, extra_files: list[str] | None = None,
                        extra_lines: dict | None = None, base: str | None = None) -> bool:
    """Restore saved session tabs into window, merging explicit files on top.

    Returns True when at least one tab was opened. Never raises: failures are
    logged at debug and the caller falls back to opening extras directly.
    """
    if window is None:
        return False
    extras = [e for e in (extra_files or []) if isinstance(e, str) and e]
    extra_lines = dict(extra_lines or {})
    session = load_for_root(root, base=base) if root else None
    session_files = list(session["files"]) if session else []
    if session is not None:
        try:
            active_hint = max(0, int(session.get("active", 0)))
        except (TypeError, ValueError):
            active_hint = 0
    else:
        active_hint = -1
    ordered, extra_active = merge_file_lists(session_files, extras)
    if extra_active >= 0:
        active_hint = extra_active
    # Filter: keep entries with a restorable path, an available backup, or an
    # explicit request (extras are created on open). Drop session-only entries
    # whose file vanished and which carry no backup.
    filtered: list[dict] = []
    extra_set = {os.path.abspath(e) for e in extras}
    for entry in ordered:
        path = entry.get("path")
        backup = entry.get("backup")
        if path and os.path.abspath(path) in extra_set:
            filtered.append(entry)
            continue
        if path and os.path.isfile(path):
            filtered.append(entry)
            continue
        if backup and root and read_backup(root, backup, base=base) is not None:
            filtered.append(entry)
            continue
        if path and not session:
            # No session on disk: extras pass through even if new files.
            filtered.append(entry)
            continue
    ordered = filtered
    if not ordered:
        return False
    if active_hint < 0 or active_hint >= len(ordered):
        active_hint = len(ordered) - 1 if extras else 0
    opened: list = []
    for i, entry in enumerate(ordered):
        path = entry.get("path")
        backup = entry.get("backup")
        line = entry.get("line", -1)
        col = entry.get("col", -1)
        if path and path in extra_lines:
            try:
                loc = extra_lines.get(path)
                if isinstance(loc, tuple):
                    l, c = loc
                elif isinstance(loc, int):
                    l, c = loc, None
                else:
                    l, c = None, None
                line = (int(l) - 1) if l and int(l) > 0 else -1
                col = (int(c) - 1) if c and int(c) > 0 else -1
            except (TypeError, ValueError):
                pass
        tab = None
        try:
            if path:
                opener = getattr(window, "open_file", None)
                if callable(opener):
                    tab = opener(path, line_pos=int(line) if isinstance(line, int) else -1,
                                 col_pos=int(col) if isinstance(col, int) else -1, jump_to=False)
            else:
                creator = getattr(window, "create_tab", None)
                if callable(creator):
                    tab = creator(jump_to=False)
        except Exception:
            # One bad tab must not cost the user the others.
            logger.exception("session restore open failed for %r", path)
            tab = None
        if tab is None:
            continue
        try:
            if backup and root:
                text = read_backup(root, backup, base=base)
                if text is not None:
                    _apply_backup_text(tab, text)
                    _flag_if_changed_since(window, tab, path, entry.get("mtime"))
                    if isinstance(line, int) and line >= 0:
                        _place_cursor(window, tab, int(line), int(col) if isinstance(col, int) else -1)
            elif isinstance(line, int) and line >= 0 and not (path and path in extra_lines):
                # open_file already jumped for plain session entries; backups
                # need cursor after set_text (offsets shift), extras handled
                # by the opener itself.
                pass
        except Exception:
            logger.exception("restoring unsaved text of %r failed", path)
        opened.append(tab)
    if not opened:
        return False
    window.set_active_tab(opened[max(0, min(active_hint, len(opened) - 1))])
    focus = getattr(window, "focus_active_editor", None)
    if callable(focus):
        focus()
    return True


def attach_window_session(window) -> None:
    """Connect tab signals to the window's debounced session saver."""
    if (window is None or not callable(getattr(window, "_schedule_session_save", None))
            or not callable(getattr(window, "connect", None))
            or getattr(window, "_thor_session_handlers", None)):
        return
    window._thor_session_handlers = [
        (window, window.connect(signal, lambda *_: window._schedule_session_save()))
        for signal in ("tab-added", "tab-removed", "tabs-reordered", "active-tab-changed")
    ]
