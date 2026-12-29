# -*- coding: utf-8 -*-
"""Imports, constants and panel helpers shared by the C# manager's parts.

Headless-safe: without GTK the names resolve to inert stand-ins.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

try:
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("Pango", "1.0")
    from gi.repository import GObject, Gtk, Gdk, Gio, GLib, Pango  # type: ignore

    from .settings import SettingsStore
    from . import deps as deps_mod
    from . import dotnet_cli
    from . import solution as solution_mod
    from . import roslyn as roslyn_mod
    from . import intelligence as intel
    from . import testing as testing_mod
    from .explorer import SolutionExplorer
    from .output import OutputView
    from .testpanel import TestPanel
    from .completion import COMMIT_CHARS, CompletionPopup, NAV_KEYS
    from . import gscompletion as gs_mod
    from .views import (
        ViewTracker,
        buffer_text,
        cursor_line0,
        cursor_offset,
        doc_path,
        is_csharp_doc,
    )

    try:
        gi.require_version("GtkSource", "4")
        from gi.repository import GtkSource  # type: ignore

        _GTKSOURCE_AVAILABLE = True
    except Exception as _e:
        GtkSource = None  # type: ignore
        _GTKSOURCE_AVAILABLE = False
        try:
            logger.error(f"missing optional dependency: GtkSource-4 typelib ({_e}). "
                  "Falling back to the custom completion popup.")
        except Exception:
            pass

    _GTK_AVAILABLE = True
    logger.debug("module-imported gtk_ok=True")
except Exception:  # headless / missing typelib
    logger.exception("GUI imports failed; using headless fallback")
    try:
        logger.error("IMPORT-FALLBACK: GUI imports failed, dummy feature active. "
                     "Likely missing python3-gi or typelib.")
    except Exception:
        pass

    class _DummyObject:
        def __init__(self, *args, **kwargs) -> None:
            pass

        @classmethod
        def Property(cls, *args, **kwargs):  # noqa: N802
            return None

    class _DummyGObject:
        Object = _DummyObject

        @classmethod
        def Property(cls, *args, **kwargs):  # noqa: N802
            return None

    class _DummyGLib:
        @staticmethod
        def idle_add(fn, *args):
            try:
                return fn(*args)
            except Exception:
                return None

        @staticmethod
        def timeout_add(_ms, _cb):
            return None

        @staticmethod
        def source_remove(_sid):
            return None

        @staticmethod
        def get_user_cache_dir():
            import tempfile

            return tempfile.gettempdir()

    GObject = _DummyGObject  # type: ignore[no-redef]
    GLib = _DummyGLib  # type: ignore[no-redef]
    Gtk = Gio = Gdk = Pango = None  # type: ignore[no-redef]
    GtkSource = None  # type: ignore[no-redef]
    SolutionExplorer = OutputView = TestPanel = None  # type: ignore[no-redef]
    CompletionPopup = ViewTracker = None  # type: ignore[no-redef]
    NAV_KEYS = frozenset()  # type: ignore[no-redef]
    COMMIT_CHARS = frozenset({".", "(", "[", "<", ";", ","})  # type: ignore[no-redef]
    SettingsStore = None  # type: ignore[no-redef]
    buffer_text = cursor_line0 = cursor_offset = doc_path = None  # type: ignore[no-redef]
    is_csharp_doc = None  # type: ignore[no-redef]

    from . import dotnet_cli  # noqa: E402
    from . import solution as solution_mod  # noqa: E402
    from . import roslyn as roslyn_mod  # noqa: E402
    from . import intelligence as intel  # noqa: E402
    from . import testing as testing_mod  # noqa: E402
    from . import gscompletion as gs_mod  # noqa: E402
    from . import deps as deps_mod  # noqa: E402

    _GTK_AVAILABLE = False
    _GTKSOURCE_AVAILABLE = False

def _note(*args, **kwargs) -> None:
    """Env-gated activation marker; no-op when GUI imports are unavailable."""
    try:
        logger.debug(*args, **kwargs)
    except Exception:
        pass


DIAG_TAG_NAMES = {1: "thor-csharp-diag-error", 2: "thor-csharp-diag-warning", 3: "thor-csharp-diag-info"}
DIAG_MARK_CATEGORY = "thor-csharp-diagnostic"

#: Debounce (ms) before a solution refresh runs after tab switches/adds.
#: Tabs often change in bursts (startup, session restore); one sweep wins.
REFRESH_DEBOUNCE_MS = 250

#: Watchdog (ms) for a starved solution publish. Gutter redraws outrank
#: idle callbacks, so a redraw storm can delay _publish_solution
#: indefinitely (frozen UI, no log trail, no autosave). The watchdog is a
#: timeout, which outranks redraws, so it forces a pending publish
#: through and logs loudly when it has to.
PUBLISH_WATCHDOG_MS = 2000

#: Diagnostics arrive in bursts (one notification per file per keystroke);
#: coalesce them for this long before touching the UI. Reuses a single
#: timeout source while notifications keep arriving.
DIAG_DEBOUNCE_MS = 250

#: Minimum gap (s) between Problems-panel rebuilds. Diagnostics storms
#: (save-all, branch switch) would otherwise rebuild the list per file.
PROBLEMS_THROTTLE_S = 0.5

#: Cap on Problems rows. Tawdry but effective: a broken generated file
#: can carry thousands of diagnostics; the panel only needs the head.
PROBLEMS_MAX_ROWS = 500

#: Cap on gutter marks per file. A broken generated file can carry
#: thousands of diagnostics; each mark invalidates the gutter and a full
#: re-mark sweep on every keystroke/tab-switch can wedge the main loop
#: inside a GtkSourceView gutter draw (frozen UI, no log trail — the
#: 2026-09-11 freeze). Tags still render for every diagnostic; only the
#: gutter icons are capped.
DIAG_MAX_MARKS_PER_FILE = 200


def _gio_file_path(location) -> str | None:
    try:
        if location is None:
            return None
        if location.has_uri_scheme("file"):
            return location.get_path()
        return None
    except Exception:
        return None


PANEL_ICONS = {
    "solution": ("application-x-executable", "folder", "package-x-generic"),
    "tests": ("applications-science", "system-run", "dialog-information"),
    "output": ("utilities-terminal", "text-x-generic", "dialog-information"),
}


def _pick_panel_icon(candidates) -> str:
    """First installed icon name (names verified against Adwaita/Legacy)."""
    try:
        from gi.repository import Gtk as _Gtk

        theme = _Gtk.IconTheme.get_default()
        if theme is not None:
            for name in candidates:
                try:
                    if theme.has_icon(name):
                        return name
                except Exception:
                    continue
    except Exception:
        pass
    return candidates[0]


def _add_to_panel(panel, widget, title: str, icon_key: str) -> bool:
    # ThorPanel.add_item(item, name, icon_name): name and icon are what the
    # tab shows. Passing anything else as icon_name renders the broken-image
    # placeholder (circle with a cross).
    icon = _pick_panel_icon(PANEL_ICONS.get(icon_key, ("dialog-information",)))
    for attempt in (
        lambda: panel.add_item(widget, title, icon),
        lambda: panel.add(widget),
    ):
        try:
            attempt()
            return True
        except Exception as e:
            logger.debug(f"panel add attempt failed: {e!r}")
            continue
    return False


def _remove_from_panel(panel, widget) -> None:
    for attempt in (lambda: panel.remove_item(widget), lambda: panel.remove(widget)):
        try:
            attempt()
            return
        except Exception as e:
            logger.debug(f"panel remove attempt failed: {e!r}")
            continue
