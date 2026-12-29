# -*- coding: utf-8 -*-
"""C# DevKit feature for Thor.

Solution explorer, test explorer, build output, Roslyn LSP
(completion, hover, go-to-definition, references, format, code actions,
diagnostics) and test runner — now for ThorWindow.
"""

from __future__ import annotations

import logging
import os
import threading

from .common import (
    CompletionPopup,
    GLib,
    GObject,
    Gtk,
    OutputView,
    SettingsStore,
    SolutionExplorer,
    TestPanel,
    ViewTracker,
    _GTKSOURCE_AVAILABLE,
    _GTK_AVAILABLE,
    _add_to_panel,
    _note,
    _remove_from_panel,
    buffer_text,
    deps_mod,
    doc_path,
    dotnet_cli,
    gs_mod,
    intel,
    is_csharp_doc,
    roslyn_mod,
    solution_mod,
)
from .completing import CompletionMixin
from .diagnostics import DiagnosticsMixin
from .edits import EditsMixin
from .navigation import NavigationMixin
from .refresh import SolutionRefreshMixin
from .running import RunningMixin

logger = logging.getLogger(__name__)

_BaseManager = GObject.Object if _GTK_AVAILABLE and hasattr(GObject, 'Object') else object  # type: ignore


class CSharpManager(  # type: ignore[misc]
    SolutionRefreshMixin,
    DiagnosticsMixin,
    CompletionMixin,
    NavigationMixin,
    EditsMixin,
    RunningMixin,
    _BaseManager,
):
    __gtype_name__ = "ThorCSharpManager"

    def __init__(self, window=None, initial_folder=None) -> None:
        try:
            super().__init__()
        except Exception as e:
            logger.debug(f"manager super().__init__ failed: {e!r}")
        self.window = window
        self._initial_folder = initial_folder
        try:
            self.settings = SettingsStore() if SettingsStore is not None else None
        except Exception as e:
            logger.warning(f"settings store unavailable, using defaults: {e!r}")
            self.settings = None
        self.explorer: SolutionExplorer | None = None
        self.testpanel: TestPanel | None = None
        self.output: OutputView | None = None
        self.tracker: ViewTracker | None = None
        self.completion_popup: CompletionPopup | None = None
        self._gs_provider = None
        self._gs_attached: set = set()
        self.roslyn = roslyn_mod.RoslynManager(
            on_diagnostics=self._on_diagnostics,
            ui_dispatch=lambda fn: GLib.idle_add(fn),
            on_error=self._on_roslyn_error,
            on_ready=self._on_roslyn_ready,
        )
        self.diagnostics: dict[str, list[intel.Diagnostic]] = {}
        self._model: solution_mod.SolutionModel | None = None
        self._signal_ids: list[tuple[object, int]] = []
        self._refresh_source: int | None = None
        self._doc_versions: dict[str, int] = {}
        self._pending_completion: dict | None = None
        self._completion_forward: tuple | None = None
        # Coalesce refilter idles: one per main-loop turn, not one per keypress.
        self._refilter_scheduled = False
        self._mark_views_configured: set = set()
        self._discovering_tests = False
        self._completion_warned = ""
        # Solution refresh runs off-thread; the generation counter drops
        # stale results when refreshes overlap (startup bursts).
        self._refresh_gen = 0
        # Publish watchdog state: the worker records each (model, gen) it
        # hands to the main loop; the publish clears it. A still-pending
        # entry when the watchdog fires means idle delivery starved.
        self._pending_publish = None
        self._last_publish_gen = 0
        # Monotonic timestamp of when _pending_publish was queued (set on
        # the refresh worker, cleared on publish). Lets the stall monitor
        # below detect a main loop that never returns from a draw.
        self._pending_publish_since: float | None = None
        self._stall_thread: threading.Thread | None = None
        self._stall_stop: threading.Event | None = None
        # Per-path fingerprint of the last rendered diagnostics
        # (tuple of (line, character, severity, message)); skips redundant
        # gutter/tag sweeps when notifications re-fire with identical data.
        self._diag_fingerprints: dict[str, tuple] = {}
        # Diagnostics coalescing: one pending source + last Problems build.
        self._diag_source: int | None = None
        self._diag_pending = False
        self._problems_last = 0.0
        # Live dotnet children (build/test/run); cancelled on deactivate
        # so no orphan keeps writing to a dead panel.
        self._stream_handles: list = []
        # Coalesced output appends: per-line appends each create a Gtk
        # TextMark + scroll; batch them per idle tick instead.
        self._output_pending: list[str] = []
        self._output_scheduled = False
        self._output_lock = threading.Lock()

    # -- activation --------------------------------------------------
    def do_activate(self) -> None:
        _note("do_activate called")
        logger.debug("activate: C# DevKit for Thor starting up")
        self.explorer = SolutionExplorer()
        self.testpanel = TestPanel()
        self.output = OutputView()
        self.tracker = ViewTracker()
        self.completion_popup = CompletionPopup()

        side = self._safe(lambda: self.window.get_side_panel())
        bottom = self._safe(lambda: self.window.get_bottom_panel())
        if side is not None:
            if self.explorer is not None and not _add_to_panel(side, self.explorer, "C# Solution", "solution"):
                logger.debug("side panel (explorer) add failed")
            if self.testpanel is not None and not _add_to_panel(side, self.testpanel, "C# Tests", "tests"):
                logger.debug("side panel (tests) add failed")
        if bottom is not None:
            if self.output is not None and not _add_to_panel(bottom, self.output, "C# Output", "output"):
                logger.debug("bottom panel (output) add failed")
        self._report_startup_deps()

        if self.explorer is not None:
            self._connect(self.explorer, "open-file", lambda _w, p: self._jump_to(p, 0, 0))
            self._connect(self.explorer, "build-solution", lambda _w: self._build_solution())
            self._connect(self.explorer, "build-project", lambda _w, p: self._build_project(p))
            self._connect(self.explorer, "run-project", lambda _w, p: self._run_project(p))
            self._connect(self.explorer, "test-project", lambda _w, p: self._run_test_project(p))
            self._connect(self.explorer, "restore", lambda _w: self._restore())
            self._connect(self.explorer, "refresh", lambda _w: self._schedule_refresh())
        if self.testpanel is not None:
            self._connect(self.testpanel, "run-test", lambda _w, p, f: self._run_test_project(p, f or None))
            self._connect(self.testpanel, "run-all-tests", lambda _w: self._run_all_tests())
            self._connect(self.testpanel, "refresh-tests", lambda _w: self._refresh_tests())
        if self.output is not None:
            self._connect(self.output, "jump-to", lambda _w, p, l, c: self._jump_to(p, l, c))
        if self.tracker is not None:
            self._connect(self.tracker, "doc-changed", lambda _w, p: self._sync_doc(p))
            self._connect(self.tracker, "doc-saved", lambda _w, p: self._on_doc_saved(p))
            self._connect(self.tracker, "doc-closed", lambda _w, p: self._on_doc_closed(p))
            self._connect(self.tracker, "completion-request", self._on_completion_request)
            self._connect(self.tracker, "goto-definition", self._on_goto_definition)
            self._connect(self.tracker, "find-references", self._on_find_references)
            self._connect(self.tracker, "hover-request", self._on_hover_request)
            self._connect(self.tracker, "format-request", lambda _w, p: self._format_doc_path(p))
            self._connect(self.tracker, "code-action-request", self._on_code_action_request)
            try:
                self.tracker.attach(self.window)
            except Exception as e:
                logger.debug(f"tracker attach failed: {e!r}")
            self._setup_framework_completion()
        if self.completion_popup is not None:
            self._connect(self.completion_popup, "item-activated", lambda _w, i: self._apply_completion(i))
            self._connect(self.completion_popup, "dismissed", lambda _w: self._clear_pending_completion())

        self._connect(self.window, "active-tab-changed", lambda *_a: self._schedule_refresh())
        self._connect(self.window, "tab-added", lambda *_a: self._schedule_refresh())
        self._schedule_refresh()

    def do_deactivate(self) -> None:
        logger.debug("deactivate")
        try:
            stop = getattr(self, "_stall_stop", None)
            if stop is not None:
                stop.set()
        except Exception as e:
            logger.debug(f"deactivate stall stop failed: {e!r}")
        try:
            self._pending_publish = None
            self._pending_publish_since = None
        except Exception as e:
            logger.debug(f"deactivate publish reset failed: {e!r}")
        if self._refresh_source is not None:
            try:
                GLib.source_remove(self._refresh_source)
            except Exception as e:
                logger.debug(f"deactivate refresh remove failed: {e!r}")
            self._refresh_source = None
        if self._diag_source is not None:
            try:
                GLib.source_remove(self._diag_source)
            except Exception as e:
                logger.debug(f"deactivate diag remove failed: {e!r}")
            self._diag_source = None
        self._refresh_gen += 1  # drop any in-flight worker publish
        # Reap live dotnet children so no orphan writes to dead panels.
        for handle in list(getattr(self, "_stream_handles", [])):
            try:
                handle.cancel()
            except Exception as e:
                logger.debug(f"deactivate stream cancel failed: {e!r}")
        try:
            self._stream_handles.clear()
        except Exception as e:
            logger.debug(f"deactivate stream clear failed: {e!r}")
        if self.tracker is not None:
            try:
                self.tracker.detach()
            except Exception as e:
                logger.debug(f"deactivate tracker detach failed: {e!r}")
            self.tracker = None
        try:
            if self._gs_provider is not None and _GTKSOURCE_AVAILABLE:
                gs_mod.detach_from_views(self.window, self._gs_provider, self._gs_attached)
        except Exception as e:
            logger.debug(f"deactivate gs detach failed: {e!r}")
        self._gs_provider = None
        self._disconnect_completion_forward()
        for obj, handler_id in self._signal_ids:
            try:
                obj.disconnect(handler_id)  # type: ignore[attr-defined]
            except Exception as e:
                logger.debug(f"deactivate disconnect failed: {e!r}")
        self._signal_ids.clear()
        try:
            self.roslyn.stop()
        except Exception as e:
            logger.debug(f"deactivate roslyn stop failed: {e!r}")
        for widget_name, accessor in (
            ("explorer", lambda: self.window.get_side_panel()),
            ("testpanel", lambda: self.window.get_side_panel()),
            ("output", lambda: self.window.get_bottom_panel()),
        ):
            widget = getattr(self, widget_name, None)
            if widget is None:
                continue
            panel = self._safe(accessor)
            if panel is not None:
                _remove_from_panel(panel, widget)
            try:
                widget.destroy()
            except Exception as e:
                logger.debug(f"deactivate widget destroy failed: {e!r}")
            setattr(self, widget_name, None)
        if self.completion_popup is not None:
            try:
                self.completion_popup.destroy()
            except Exception as e:
                logger.debug(f"deactivate popup destroy failed: {e!r}")
            self.completion_popup = None

    def do_update_state(self) -> None:
        return

    def _report_startup_deps(self) -> None:
        try:
            settings = getattr(self, "settings", None)
            try:
                dotnet = str(settings.get("dotnet_executable")) if settings else "dotnet"
            except Exception:
                dotnet = "dotnet"
            try:
                roslyn_server = str(settings.get("roslyn_server")) if settings else "~/.dotnet/tools/roslyn-language-server"
            except Exception:
                roslyn_server = "~/.dotnet/tools/roslyn-language-server"
            issues = deps_mod.check_all(
                dotnet=dotnet or "dotnet",
                roslyn_server=roslyn_server,
            )
        except Exception as e:
            try:
                logger.error(f"startup check failed: {e!r}")
            except Exception:
                pass
            return
        for issue in issues:
            try:
                logger.error(f"startup check: {issue.log_line()}")
            except Exception:
                pass
        if issues and self.output is not None:
            try:
                hard = [i for i in issues if not i.warn_only]
                if hard:
                    self.output.append("C# startup check: missing " + ", ".join(i.name for i in hard) + "\n")
            except Exception:
                pass

    # -- helpers -----------------------------------------------------
    @staticmethod
    def _safe(fn):
        try:
            return fn()
        except Exception as e:
            logger.debug(f"window accessor failed: {e!r}")
            return None

    def _connect(self, obj, signal: str, callback) -> None:
        try:
            handler_id = obj.connect(signal, callback)
            self._signal_ids.append((obj, handler_id))
        except Exception as e:
            logger.debug(f"connect {signal} failed: {e!r}")

    def _active_path(self) -> str | None:
        doc = self._safe(lambda: self.window.get_active_document())
        if doc is None:
            return None
        return doc_path(doc)

    def _open_doc_dir(self) -> str | None:
        """Directory of any open document with a path (even if not active)."""
        try:
            docs = self._safe(lambda: list(self.window.get_documents())) or []
        except Exception:
            return None
        for doc in docs:
            try:
                path = doc_path(doc)
            except Exception:
                continue
            if path:
                try:
                    return os.path.dirname(path) or None
                except Exception:
                    return None
        return None

    @staticmethod
    def _startup_dir() -> str | None:
        """Thor's working directory (where it was launched).

        With no document open there is no active path, so discovery would
        otherwise start at $HOME and miss a nearby .sln/.slnx. The process
        cwd reflects the launch directory for terminal launches; the home
        and crawl guards downstream keep menu launches safe.
        """
        try:
            cwd = os.getcwd()
        except Exception:
            return None
        try:
            return cwd if os.path.isdir(cwd) else None
        except Exception:
            return None

    def _find_doc(self, path: str):
        try:
            for doc in self.window.get_documents():
                if doc_path(doc) == path:
                    return doc
        except Exception as e:
            logger.debug(f"_find_doc failed: {e!r}")
        return None

    def _iter_csharp_docs(self):
        try:
            docs = self.window.get_documents()
        except Exception:
            return
        for doc in docs:
            try:
                if is_csharp_doc(doc):
                    yield doc_path(doc), doc
            except Exception:
                continue

    def _setting(self, key: str, default=None):
        """Read a C# setting with a default; never raises.

        The settings store may be unavailable (None) or raise (missing
        state.toml section, corrupt file); every caller below runs on
        hot paths (refresh, Roslyn startup, save) that must not crash.
        """
        try:
            settings = getattr(self, "settings", None)
            if settings is None:
                return default
            value = settings.get(key)
            return default if value is None else value
        except Exception as e:
            logger.debug(f"csharp setting {key!r} failed: {e!r}")
            return default

    def _dotnet(self) -> str:
        configured = str(self._setting("dotnet_executable", "dotnet") or "dotnet")
        try:
            resolved = dotnet_cli.resolve_dotnet(configured)
        except Exception as e:
            logger.debug(f"resolve_dotnet failed: {e!r}")
            resolved = None
        return resolved or configured

    # -- roslyn ------------------------------------------------------
    def _ensure_roslyn(self) -> None:
        if self._model is None:
            return
        if getattr(self.roslyn, "state", "") in ("starting", "ready"):
            return
        if solution_mod.is_home_root(self._model.root_dir):
            message = (f"Roslyn not started: workspace root is {self._model.root_dir}. "
                       "Open the solution folder directly (starting it on your home "
                       "directory makes the server crawl symlinks like Wine "
                       "dosdevices/z: into /proc, where it crashes).")
            try:
                logger.error(message)
            except Exception:
                pass
            if self.output is not None:
                self.output.append(message + "\n")
                self.output.set_status("Roslyn not started — open the solution folder.")
            return
        configured = str(self._setting("roslyn_server", "~/.dotnet/tools/roslyn-language-server") or "~/.dotnet/tools/roslyn-language-server")
        argv = roslyn_mod.resolve_server_command(configured)
        if argv is None:
            try:
                logger.error(f"Roslyn server not found: {configured}. "
                      "Install: dotnet tool install --global --prerelease roslyn-language-server")
            except Exception:
                pass
            if self.output is not None:
                self.output.append(f"Roslyn server not found: {configured}\n")
                self.output.append("Install: dotnet tool install --global --prerelease roslyn-language-server\n")
            return
        try:
            from thor import xdg
            log_dir = xdg.roslyn_log_dir()
        except Exception:
            try:
                log_dir = os.path.join(GLib.get_user_cache_dir(), "thor", "thor-csharp", "roslyn-logs")
            except Exception:
                log_dir = ""
        try:
            if log_dir:
                os.makedirs(log_dir, exist_ok=True)
        except OSError:
            log_dir = ""
        logger.debug(f"roslyn ensure: root={self._model.root_dir} sln={self._model.path} "
              f"state={getattr(self.roslyn, 'state', '?')} argv0={argv[0] if argv else None}")
        ok = self.roslyn.start(
            self._model.path,
            self._model.root_dir,
            argv,
            log_dir=log_dir or None,
            log_level=str(self._setting("roslyn_log_level", "Information") or "Information"),
            stderr_log_path=os.path.join(log_dir, "roslyn-stderr.log") if log_dir else None,
        )
        logger.debug(f"roslyn ensure: start returned {ok}")
        if not ok:
            try:
                logger.error("Roslyn failed to start (binary missing or spawn failed).")
            except Exception:
                pass
            if self.output is not None:
                self.output.append("Roslyn failed to start.\n")
            return
        if self.output is not None:
            self.output.append(f"Roslyn starting: {' '.join(argv)}\n")

    def _on_roslyn_error(self, message: str) -> None:
        try:
            logger.error(message.splitlines()[0] if message else "Roslyn server error")
        except Exception:
            pass
        if self.output is not None:
            self.output.append(f"\n{message}\n")
            self.output.set_status("Roslyn server died — see Output. Refresh to restart.")

    def _on_roslyn_ready(self) -> None:
        try:
            self._completion_warned = ""
        except Exception:
            pass
        synced = 0
        logger.debug(f"roslyn ready: syncing open docs (open_docs={len(getattr(self.roslyn, 'open_docs', {}))})")
        try:
            for path, _doc in self._iter_csharp_docs():
                try:
                    self._sync_doc(path)
                    synced += 1
                except Exception as e:
                    logger.debug(f"ready sync failed for {path}: {e!r}")
        except Exception as e:
            logger.debug(f"ready sync sweep failed: {e!r}")
        logger.debug(f"roslyn ready: synced {synced} doc(s)")
        if self.output is not None:
            try:
                self.output.set_status(f"Roslyn ready — {synced} C# file(s) synced.")
            except Exception:
                pass

    def _sync_doc(self, path: str) -> None:
        state = getattr(self.roslyn, "state", "")
        if state != "ready":
            logger.debug(f"sync skip {path}: roslyn {state!r}")
            return
        if not path.endswith(".cs"):
            return
        doc = self._find_doc(path)
        if doc is None:
            logger.debug(f"sync skip {path}: no open buffer")
            return
        text = buffer_text(doc)
        version = self._doc_versions.get(path, 0) + 1
        self._doc_versions[path] = version
        try:
            known = roslyn_mod.file_uri(path) in self.roslyn.open_docs
        except Exception:
            known = False
        if known:
            logger.debug(f"sync did_change {path} v{version} ({len(text)} chars)")
            self.roslyn.did_change(path, version, text)
        else:
            logger.debug(f"sync did_open {path} v{version} ({len(text)} chars)")
            self.roslyn.did_open(path, "csharp", version, text)

    def _on_doc_saved(self, path: str) -> None:
        if not path.endswith(".cs"):
            return
        doc = self._find_doc(path)
        text = buffer_text(doc) if doc is not None else ""
        try:
            self.roslyn.did_save(path, text)
        except Exception as e:
            logger.debug(f"did_save failed: {e!r}")
        if bool(self._setting("format_on_save", False)):
            self._format_doc_path(path)

    def _on_doc_closed(self, path: str) -> None:
        # doc-closed fires for every tab; only C# docs are ever sent to
        # Roslyn (which SIGABRTs on didClose for anything else).
        if path.endswith(".cs"):
            try:
                self.roslyn.did_close(path)
            except Exception:
                pass
        try:
            uri = roslyn_mod.file_uri(path)
            self.diagnostics.pop(uri, None)
            self._refresh_problems()
        except Exception:
            pass
        self._doc_versions.pop(path, None)
        try:
            self._diag_fingerprints.pop(path, None)
        except Exception:
            pass

    # -- completion --------------------------------------------------
    def _roslyn_ready(self) -> bool:
        return getattr(self.roslyn, "state", "") == "ready"


def detach(window) -> None:
    """Deactivate the C# feature on *window* (drop panels, timers, procs)."""
    if window is None:
        return
    manager = getattr(window, "_csharp_manager", None)
    if manager is None:
        return
    try:
        manager.do_deactivate()
    except Exception as e:
        logger.debug(f"csharp deactivate failed: {e!r}", exc_info=True)
    try:
        delattr(window, "_csharp_manager")
    except Exception:
        pass


def attach(window, initial_folder=None):
    """Entry point for Thor host — wire C# panels to ThorWindow.

    Called by thor/host.py after window creation.  Soft-fails when Gtk
    is unavailable or the window is None so `import thor.csharp` stays
    headless-safe.
    """
    if window is None:
        logger.debug("attach: no window — headless, skipping")
        return None
    if not _GTK_AVAILABLE or Gtk is None:
        logger.debug("attach: Gtk unavailable — headless, skipping C# UI")
        return None
    try:
        manager = CSharpManager(window=window, initial_folder=initial_folder)
        # Expose on window so host/tests can reach it
        try:
            window._csharp_manager = manager  # type: ignore[attr-defined]
        except Exception:
            pass
        # Activate the manager
        try:
            manager.do_activate()
        except Exception as e:
            # fallback to activate
            try:
                manager.activate()
            except Exception:
                logger.debug(f"attach activate failed: {e!r}")
                logger.exception("attach activate failed")
        return manager
    except Exception as e:
        logger.debug(f"attach failed: {e!r}")
        logger.exception("attach failed")
        return None

