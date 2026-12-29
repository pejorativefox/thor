# -*- coding: utf-8 -*-
"""Compiler diagnostics: underlines, gutter marks and the Problems list.

Part of ``CSharpManager``, which owns all the state used here.
"""

from __future__ import annotations

import logging
import os
import time

from .common import (
    DIAG_DEBOUNCE_MS,
    DIAG_MARK_CATEGORY,
    DIAG_MAX_MARKS_PER_FILE,
    DIAG_TAG_NAMES,
    GLib,
    Gdk,
    GtkSource,
    PROBLEMS_MAX_ROWS,
    PROBLEMS_THROTTLE_S,
    Pango,
    _GTKSOURCE_AVAILABLE,
    doc_path,
    intel,
    roslyn_mod,
)

logger = logging.getLogger(__name__)


class DiagnosticsMixin:
    # -- diagnostics -------------------------------------------------
    def _on_diagnostics(self, uri: str, raw: list) -> None:
        try:
            items = intel.normalize_diagnostics(uri, raw)
        except Exception as e:
            logger.debug(f"diagnostics normalize failed: {e!r}")
            return
        self.diagnostics[uri] = items
        # Coalesce bursts (one notification per file per keystroke): reuse
        # the pending source instead of rebuilding the UI per file.
        self._diag_pending = True
        if self._diag_source is not None:
            return
        try:
            self._diag_source = GLib.timeout_add(DIAG_DEBOUNCE_MS, self._diag_cb)
        except Exception as e:
            logger.debug(f"diagnostics schedule failed: {e!r}")
            self._diag_cb()

    def _diag_cb(self) -> bool:
        """Flush coalesced diagnostics to status/problems/gutter."""
        self._diag_source = None
        if not self._diag_pending:
            return False
        self._diag_pending = False
        try:
            total_errors = sum(1 for v in self.diagnostics.values() for d in v if d.severity == 1)
            total_warns = sum(1 for v in self.diagnostics.values() for d in v if d.severity == 2)
            if self.output is not None:
                self.output.set_status(f"C#: {total_errors} errors, {total_warns} warnings")
            self._refresh_problems()
            for path, doc in self._iter_csharp_docs():
                try:
                    # One file_uri per open doc instead of one per
                    # (doc, uri) pair; the old nested scan was O(open docs x
                    # diagnostic uris) as_uri() calls per flush. `is not None`
                    # (not truthiness): an empty list is a real "all clear"
                    # that must still be rendered to drop stale markers.
                    items = self.diagnostics.get(roslyn_mod.file_uri(path))
                    if items is not None:
                        self._render_diagnostics(doc, items)
                except Exception as e:
                    logger.debug(f"diagnostics render failed: {e!r}")
        except Exception as e:
            logger.debug(f"diagnostics flush failed: {e!r}")
        return False

    def _refresh_problems(self, force: bool = False) -> None:
        if self.output is None:
            return
        # Throttle rebuilds during diagnostics storms; re-arm once so the
        # final state still lands.
        try:
            now = time.monotonic()
        except Exception:
            now = 0.0
        if not force and 0.0 < now - self._problems_last < PROBLEMS_THROTTLE_S:
            if self._diag_source is None:
                try:
                    delay_ms = max(1, int(PROBLEMS_THROTTLE_S * 1000))
                    self._diag_source = GLib.timeout_add(delay_ms, self._diag_cb)
                    self._diag_pending = True
                except Exception as e:
                    logger.debug(f"problems re-arm failed: {e!r}")
            return
        self._problems_last = now
        rows: list[tuple[str, str, int, str, str]] = []
        for uri, items in self.diagnostics.items():
            for diag in items:
                rows.append(
                    (
                        intel.SEVERITY_LABEL.get(diag.severity, "?"),
                        os.path.basename(diag.path),
                        diag.line + 1,
                        diag.message,
                        diag.path,
                    )
                )
                if len(rows) >= PROBLEMS_MAX_ROWS:
                    break
            if len(rows) >= PROBLEMS_MAX_ROWS:
                break
        rows.sort(key=lambda r: (r[1], r[2]))
        self.output.set_problems(rows)

    def _ensure_diag_tags(self, doc) -> dict[int, object]:
        tags: dict[int, object] = {}
        try:
            table = doc.get_tag_table()
        except Exception:
            return tags
        specs = {
            1: ("underline", getattr(Pango.Underline, "ERROR", Pango.Underline.SINGLE)),
            2: ("underline", Pango.Underline.SINGLE),
            3: ("underline", Pango.Underline.SINGLE),
        }
        for severity, tag_name in DIAG_TAG_NAMES.items():
            tag = None
            try:
                tag = table.lookup(tag_name)
            except Exception:
                tag = None
            if tag is None:
                try:
                    prop, value = specs[severity]
                    tag = doc.create_tag(tag_name, **{prop: value})
                    if severity == 1:
                        try:
                            rgba = Gdk.RGBA()
                            if rgba.parse("#e01b24"):
                                tag.set_property("underline-rgba", rgba)
                        except Exception:
                            pass
                    elif severity == 2:
                        try:
                            rgba = Gdk.RGBA()
                            if rgba.parse("#e5a50a"):
                                tag.set_property("underline-rgba", rgba)
                        except Exception:
                            pass
                except Exception as e:
                    logger.debug(f"diag tag create failed: {e!r}")
                    continue
            tags[severity] = tag
        return tags

    def _render_diagnostics(self, doc, items: list) -> None:
        # Fingerprint first: identical re-notifications must not touch the
        # buffer at all — every tag/mark sweep invalidates the gutter.
        try:
            fp_key = doc_path(doc)
        except Exception:
            fp_key = None
        if fp_key is None:
            try:
                fp_key = f"id:{id(doc)}"
            except Exception:
                fp_key = "unknown"
        try:
            fingerprint = tuple(
                (d.line, d.character, d.severity, d.message) for d in items
            )
        except Exception as e:
            logger.debug(f"diagnostics fingerprint failed: {e!r}")
            fingerprint = None
        if fingerprint is not None:
            try:
                if self._diag_fingerprints.get(fp_key) == fingerprint:
                    logger.debug(f"diagnostics unchanged for {fp_key}, skipping")
                    return
                self._diag_fingerprints[fp_key] = fingerprint
            except Exception as e:
                logger.debug(f"diagnostics fingerprint compare failed: {e!r}")
        try:
            start, end = doc.get_bounds()
        except Exception:
            return
        tags = self._ensure_diag_tags(doc)
        for tag in tags.values():
            try:
                doc.remove_tag(tag, start, end)
            except Exception:
                pass
        try:
            doc.remove_source_marks(start, end, DIAG_MARK_CATEGORY)
        except Exception:
            pass
        marked = 0
        for diag in items:
            tag = tags.get(diag.severity)
            try:
                it = doc.get_iter_at_line(diag.line)
                it.forward_chars(diag.character)
                it_end = doc.get_iter_at_line(diag.line)
                it_end.forward_to_line_end()
                if it_end.get_offset() <= it.get_offset():
                    continue
                if tag is not None:
                    doc.apply_tag(tag, it, it_end)
                if marked >= DIAG_MAX_MARKS_PER_FILE:
                    continue
                try:
                    doc.create_source_mark(None, DIAG_MARK_CATEGORY, it)
                    marked += 1
                except Exception:
                    pass
            except Exception:
                continue
        if marked >= DIAG_MAX_MARKS_PER_FILE and len(items) > marked:
            logger.debug(
                f"diagnostics marks capped at {DIAG_MAX_MARKS_PER_FILE} "
                f"for {fp_key} ({len(items)} diagnostics)"
            )
        self._configure_marks(doc)

    @staticmethod
    def _marks_key(view):
        """Stable identity key for a view (never hash(view): collisions)."""
        try:
            hash(view)
        except Exception:
            return ("id", id(view))
        return view

    def _configure_marks(self, doc) -> None:
        """Enable gutter marks on views showing this doc (once per view)."""
        if not _GTKSOURCE_AVAILABLE:
            return
        try:
            views = self.window.get_views()
        except Exception:
            return
        for view in views:
            try:
                if view.get_buffer() is not doc:
                    continue
                if self._marks_key(view) in self._mark_views_configured:
                    continue
                view.set_show_line_marks(True)
                for category, color in (
                    (DIAG_MARK_CATEGORY, "#e01b24"),
                ):
                    try:
                        attrs = GtkSource.MarkAttributes()
                        rgba = Gdk.RGBA()
                        if rgba.parse(color):
                            attrs.set_background(rgba)
                        view.set_mark_attributes(category, attrs, 10)
                    except Exception as e:
                        logger.debug(f"mark attributes {category} failed: {e!r}")
                self._mark_views_configured.add(self._marks_key(view))
            except Exception as e:
                logger.debug(f"configure marks failed: {e!r}")
                continue

    def _problems_message(self, path: str) -> str:
        """Short distinguishing message for a definition/reference row.

        The File column already shows the basename, so the message shows
        the workspace-relative path (disambiguates same-named files in
        different folders); outside the workspace it falls back to
        parent-dir + basename instead of the full absolute path.
        """
        try:
            root = getattr(self._model, "root_dir", "") or ""
            if root:
                rel = os.path.relpath(path, root)
                if rel and not rel.startswith(".."):
                    return rel
        except Exception as e:
            logger.debug(f"problems message relpath failed: {e!r}")
        try:
            parent = os.path.basename(os.path.dirname(path))
            base = os.path.basename(path)
            return f"{parent}/{base}" if parent else base
        except Exception:
            return os.path.basename(path)
