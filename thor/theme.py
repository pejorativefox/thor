# -*- coding: utf-8 -*-
"""Editor colour scheme: which one is active, and colours that go with it."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass

from . import settings, xdg

logger = logging.getLogger(__name__)

try:
    import gi

    gi.require_version("GtkSource", "4")
    from gi.repository import GtkSource  # type: ignore
except (ImportError, ValueError):  # headless
    GtkSource = None  # type: ignore


@dataclass(frozen=True)
class Colors:
    """Highlight colours Thor adds on top of the scheme."""

    match: str
    match_current: str
    match_current_text: str
    occurrence: str


DARK = Colors("#5a4a1a", "#9a7b0a", "#ffffff", "#37332a")
LIGHT = Colors("#fbe9a9", "#f0c000", "#000000", "#ece7d5")


def active_id() -> str:
    """Scheme id in use. ``THOR_DARK=0`` still forces the classic one."""
    if os.environ.get("THOR_DARK", "").strip().lower() in ("0", "false", "no", "off"):
        return "classic"
    return settings.current().get("appearance", "theme") or settings.DEFAULT_THEME


def _add_search_paths(manager, directories: list[str]) -> None:
    paths = list(manager.get_search_path() or [])
    new = [d for d in directories if d not in paths and os.path.isdir(d)]
    if new:
        manager.set_search_path(new + paths)


def scheme_manager():
    manager = GtkSource.StyleSchemeManager.get_default()
    _add_search_paths(manager, xdg.styles_dirs())
    return manager


_language_manager = None


def language_manager():
    """Language manager that also knows Thor's bundled language files."""
    global _language_manager
    if _language_manager is None:
        manager = GtkSource.LanguageManager.get_default()
        # GtkSourceView fixes the path once languages have been listed.
        _add_search_paths(manager, xdg.lang_dirs())
        _language_manager = manager
    return _language_manager


def active_scheme():
    """The active ``GtkSource.StyleScheme``, or None when unavailable."""
    if GtkSource is None:
        return None
    manager = scheme_manager()
    scheme = manager.get_scheme(active_id())
    if scheme is None:
        logger.warning("colour scheme %r not found, using %s", active_id(), settings.DEFAULT_THEME)
        scheme = manager.get_scheme(settings.DEFAULT_THEME)
    return scheme


def available() -> list[tuple[str, str]]:
    """``(id, name)`` of every installed scheme, sorted by name."""
    if GtkSource is None:
        return []
    manager = scheme_manager()
    found = [(i, manager.get_scheme(i).get_name()) for i in manager.get_scheme_ids() or []]
    return sorted(found, key=lambda item: item[1].lower())


def background(scheme, style_name: str = "text") -> str | None:
    """``#rrggbb`` background of a scheme style, or None when not set."""
    style = scheme.get_style(style_name) if scheme is not None else None
    if style is None or not style.get_property("background-set"):
        return None
    value = style.get_property("background") or ""
    return value if value.startswith("#") and len(value) == 7 else None


def is_dark(color: str | None) -> bool:
    if not color:
        return False
    red, green, blue = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.299 * red + 0.587 * green + 0.114 * blue < 128


def colors() -> Colors:
    if GtkSource is None:
        return DARK
    return DARK if is_dark(background(active_scheme())) else LIGHT


def editor_css() -> bytes:
    """CSS matching view and gutter to the scheme (avoids a white gutter)."""
    scheme = active_scheme()
    text = background(scheme)
    if text is None:
        return b""
    gutter = background(scheme, "line-numbers") or text
    # Scoped to editor views: other text views follow the GTK theme.
    return (f".thor-editor, .thor-editor text {{ background-color: {text}; }} "
            f".thor-editor border {{ background-color: {gutter}; }}").encode()


__all__ = [
    "Colors", "active_id", "active_scheme", "available", "background", "colors",
    "editor_css", "is_dark", "language_manager", "scheme_manager",
]
