# -*- coding: utf-8 -*-
"""Loading the solution off-thread, with a watchdog for starved publishes.

Part of ``CSharpManager``, which owns all the state used here.
"""

from __future__ import annotations

import logging
import os
import threading
import time

from .common import (
    GLib,
    PUBLISH_WATCHDOG_MS,
    REFRESH_DEBOUNCE_MS,
    solution_mod,
)

logger = logging.getLogger(__name__)


class SolutionRefreshMixin:
    def _schedule_refresh(self) -> None:
        if self._refresh_source is not None:
            try:
                GLib.source_remove(self._refresh_source)
            except Exception as e:
                logger.debug(f"refresh unschedule failed: {e!r}")
        try:
            self._refresh_source = GLib.timeout_add(REFRESH_DEBOUNCE_MS, self._refresh_cb)
        except Exception as e:
            logger.debug(f"refresh schedule failed: {e!r}")
            self._refresh_cb()

    def _refresh_cb(self) -> bool:
        """Debounce entry: discovery runs on a worker, publish on idle.

        ``dotnet sln list`` + the project glob can take seconds on big
        trees; blocking the main loop here froze the editor on every tab
        switch. The generation counter drops late results when a newer
        refresh overtook them.
        """
        self._refresh_source = None
        self._refresh_gen += 1
        gen = self._refresh_gen
        if self.completion_popup is not None:
            try:
                self.completion_popup.dismiss()
            except Exception as e:
                logger.debug(f"refresh dismiss failed: {e!r}")
        active = self._active_path()
        start = (
            active
            or self._open_doc_dir()
            or self._startup_dir()
            or os.path.expanduser("~")
        )
        try:
            cwd = os.getcwd()
        except Exception as e:
            logger.debug(f"refresh cwd failed: {e!r}")
            cwd = "?"
        logger.debug(f"refresh solution from {start} (active={active} cwd={cwd}) gen={gen}")
        if self.output is not None:
            try:
                self.output.set_status("Discovering C# solution…")
            except Exception as e:
                logger.debug(f"refresh status failed: {e!r}")
        dotnet = self._dotnet()

        def _worker() -> None:
            try:
                model = solution_mod.load_solution(start, dotnet)
            except OSError as e:
                # Discovery must never crash the refresh path.
                logger.debug(f"refresh discovery failed: {e!r}")
                model = None
            except Exception as e:
                logger.debug(f"refresh discovery failed: {e!r}")
                model = None
            # Trees are disk I/O: build them here, off the main thread,
            # so the publish only does TreeStore inserts.
            try:
                solution_mod.attach_project_trees(model)
            except Exception as e:
                logger.debug(f"refresh trees failed: {e!r}")
            self._pending_publish = (model, gen)
            try:
                self._pending_publish_since = time.monotonic()
            except Exception:
                self._pending_publish_since = None
            try:
                self._ensure_stall_monitor()
            except Exception as e:
                logger.debug(f"stall monitor ensure failed: {e!r}")
            try:
                GLib.idle_add(self._publish_solution, model, gen)
            except Exception as e:
                logger.debug(f"refresh publish schedule failed: {e!r}")
            try:
                GLib.timeout_add(PUBLISH_WATCHDOG_MS, self._publish_watchdog, gen)
            except Exception as e:
                logger.debug(f"publish watchdog schedule failed: {e!r}")

        try:
            threading.Thread(target=_worker, name="thor-csharp-refresh", daemon=True).start()
        except Exception as e:
            logger.debug(f"refresh thread failed, running inline: {e!r}")
            _worker()
        return False

    def _publish_solution(self, model, gen: int) -> bool:
        """Main-loop publish of a worker-loaded solution (drops stale gens)."""
        if gen != self._refresh_gen:
            logger.debug(f"refresh gen={gen} superseded by gen={self._refresh_gen}, dropping")
            return False
        if gen == self._last_publish_gen:
            # Already published (idle delivery arrived after the watchdog
            # forced it through, or vice versa): never rebuild twice.
            return False
        self._last_publish_gen = gen
        if self._pending_publish is not None and self._pending_publish[1] == gen:
            self._pending_publish = None
        self._pending_publish_since = None
        try:
            self._refresh_solution(model)
        except OSError as e:
            logger.debug(f"refresh publish failed: {e!r}")
            if self.output is not None:
                self.output.set_status("Solution refresh failed — see log.")
        except Exception as e:
            logger.debug(f"refresh publish failed: {e!r}")
            if self.output is not None:
                self.output.set_status("Solution refresh failed — see log.")
        return False

    def _publish_watchdog(self, gen: int) -> bool:
        """Timeout fallback: force through a publish idle delivery starved.

        One-shot (always returns False). No-op when the publish already
        landed or a newer refresh superseded it.
        """
        pending = self._pending_publish
        if pending is None or pending[1] != gen:
            return False
        model = pending[0]
        try:
            logger.error(
                f"solution publish gen={gen} starved for {PUBLISH_WATCHDOG_MS}ms "
                "(redraw storm?); forcing through"
            )
        except Exception:
            pass
        try:
            self._publish_solution(model, gen)
        except Exception as e:
            logger.debug(f"watchdog publish failed: {e!r}")
        return False

    @staticmethod
    def _solution_signature(model) -> tuple | None:
        """Hashable identity of a solution: path + sorted project paths."""
        try:
            if model is None:
                return None
            return (model.path, tuple(sorted(p.path for p in model.projects)))
        except Exception as e:
            logger.debug(f"solution signature failed: {e!r}")
            return None

    def _ensure_stall_monitor(self) -> None:
        """Start the off-loop stall heartbeat (once per manager lifetime).

        The GLib watchdog above cannot fire while the main loop is stuck
        inside a single never-returning draw (2026-09-11 freeze: neither
        the idle publish nor the timeout ran). This plain-thread monitor
        only *logs* — it never touches GTK — so the next freeze leaves a
        trail with the pending gen, its age, and the queued model shape.
        """
        try:
            if self._stall_thread is not None and self._stall_thread.is_alive():
                return
        except Exception:
            pass
        try:
            stop = threading.Event()
            self._stall_stop = stop
            thread = threading.Thread(
                target=self._stall_heartbeat,
                args=(stop,),
                name="thor-csharp-stallmon",
                daemon=True,
            )
            self._stall_thread = thread
            thread.start()
        except Exception as e:
            logger.debug(f"stall monitor start failed: {e!r}")

    def _stall_heartbeat(self, stop) -> None:
        """Log a pending publish the main loop fails to collect in time."""
        warned_gen = None
        try:
            interval = max(0.5, (PUBLISH_WATCHDOG_MS / 1000.0) / 4.0)
        except Exception:
            interval = 0.5
        while True:
            try:
                if stop.wait(interval):
                    return
            except Exception:
                return
            try:
                pending = self._pending_publish
                since = self._pending_publish_since
            except Exception:
                continue
            if pending is None or since is None:
                warned_gen = None
                continue
            gen = pending[1]
            try:
                if gen != self._refresh_gen or gen == self._last_publish_gen:
                    warned_gen = None
                    continue
            except Exception:
                continue
            try:
                age = time.monotonic() - since
            except Exception:
                continue
            try:
                threshold = PUBLISH_WATCHDOG_MS / 1000.0
            except Exception:
                threshold = 2.0
            if age < threshold or warned_gen == gen:
                continue
            warned_gen = gen
            try:
                model = pending[0]
                sig = self._solution_signature(model)
                nprojects = len(sig[1]) if sig is not None else "?"
                path = sig[0] if sig is not None else "?"
            except Exception:
                path, nprojects = "?", "?"
            try:
                ndiag_files = len(self.diagnostics)
                ndiag = sum(len(v) for v in self.diagnostics.values())
            except Exception:
                ndiag_files, ndiag = "?", "?"
            try:
                logger.error(
                    f"main-loop stall suspected: publish gen={gen} uncollected "
                    f"for {age * 1000:.0f}ms (model={path} projects={nprojects} "
                    f"diag_files={ndiag_files} diags={ndiag}); main loop may be "
                    "stuck in a gutter draw"
                )
            except Exception:
                pass

    def _refresh_solution(self, model=None) -> None:
        if model is None and self._model is not None:
            # Worker found nothing usable (or crashed); keep the last good
            # model instead of blanking the explorer mid-session.
            logger.debug("refresh: worker returned no model, keeping previous")
            if self.output is not None:
                self.output.set_status("Solution refresh failed — keeping previous.")
            return
        old_sig = self._solution_signature(self._model)
        if model is not None:
            self._model = model
            new_sig = self._solution_signature(model)
            if old_sig is not None and new_sig is not None and old_sig == new_sig:
                # Tab-switch refresh rediscovered the same solution: the
                # TreeStore rebuild + full re-sync of every open buffer on
                # this path fed the 2026-09-11 gutter-draw freeze. Refresh
                # only the newly active document; diagnostics/explorer are
                # already correct for this model.
                logger.debug("refresh: solution unchanged, syncing active doc only")
                if self.output is not None:
                    try:
                        if self._model.path:
                            self.output.set_status(
                                f"{os.path.basename(self._model.path)} — "
                                f"{len(self._model.projects)} projects"
                            )
                        else:
                            self.output.set_status(
                                "No .sln/.slnx found — showing nearby .csproj files"
                            )
                    except Exception as e:
                        logger.debug(f"refresh status failed: {e!r}")
                try:
                    active = self._active_path()
                except Exception:
                    active = None
                if active:
                    self._sync_doc(active)
                if self._model.path or self._model.projects:
                    self._ensure_roslyn()
                return
        elif self._model is None:
            # Synchronous fallback (tests/headless): load inline.
            active = self._active_path()
            start = (
                active
                or self._open_doc_dir()
                or self._startup_dir()
                or os.path.expanduser("~")
            )
            dotnet = self._dotnet()
            try:
                self._model = solution_mod.load_solution(start, dotnet)
            except OSError as e:
                logger.debug(f"refresh discovery failed: {e!r}")
                if self.output is not None:
                    self.output.set_status("Solution refresh failed — see log.")
                return
        if self.explorer is not None:
            self.explorer.set_model(self._model)
        if self.output is not None:
            if self._model.path:
                self.output.set_status(f"{os.path.basename(self._model.path)} — {len(self._model.projects)} projects")
            else:
                self.output.set_status("No .sln/.slnx found — showing nearby .csproj files")
        for path, _doc in self._iter_csharp_docs():
            self._sync_doc(path)
        if self._model.path or self._model.projects:
            self._ensure_roslyn()
        else:
            self._warn_completion_once(
                "no-solution",
                "no .sln/.slnx or .csproj found; Roslyn not started so completion is unavailable.",
                "No solution found — completion unavailable.",
            )
