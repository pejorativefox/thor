# -*- coding: utf-8 -*-
"""Build, run and test commands and their output.

Part of ``CSharpManager``, which owns all the state used here.
"""

from __future__ import annotations

import logging
import os
import threading

from .common import (
    GLib,
    dotnet_cli,
    testing_mod,
)

logger = logging.getLogger(__name__)


class RunningMixin:
    # -- build / run / test actions ----------------------------------
    def _append_output(self, text: str) -> None:
        """Batched OutputView append (mark-leak adjacent).

        ``OutputView._append`` creates a Gtk TextMark per call; streaming
        a build line-by-line would create thousands of marks. Coalesce
        everything pending into one append per main-loop tick instead.
        Safe from any thread.
        """
        if self.output is None:
            return
        schedule = False
        try:
            with self._output_lock:
                self._output_pending.append(text)
                if not self._output_scheduled:
                    self._output_scheduled = True
                    schedule = True
        except Exception as e:
            logger.debug(f"output batch failed: {e!r}")
            return
        if schedule:
            try:
                GLib.idle_add(self._flush_output)
            except Exception as e:
                logger.debug(f"output flush schedule failed: {e!r}")

    def _flush_output(self) -> bool:
        try:
            with self._output_lock:
                chunk = "".join(self._output_pending)
                self._output_pending.clear()
                self._output_scheduled = False
        except Exception as e:
            logger.debug(f"output flush failed: {e!r}")
            return False
        if chunk and self.output is not None:
            try:
                self.output.append(chunk)
            except Exception as e:
                logger.debug(f"output append failed: {e!r}")
        return False

    def _track_stream(self, handle) -> None:
        try:
            self._stream_handles.append(handle)
        except Exception as e:
            logger.debug(f"stream track failed: {e!r}")

    def _untrack_stream(self, handle) -> None:
        try:
            if handle in self._stream_handles:
                self._stream_handles.remove(handle)
        except Exception as e:
            logger.debug(f"stream untrack failed: {e!r}")

    def _run_stream(self, argv: list[str], cwd: str, label: str) -> None:
        if self.output is None:
            return
        self._append_output(f"\n$ {' '.join(argv)}\n")
        self.output.set_status(label + "…")

        def on_line(_stream: str, text: str) -> None:
            self._append_output(text)

        def on_done(returncode: int) -> None:
            def _done() -> None:
                self._untrack_stream(handle)
                self._flush_output()
                if self.output is not None:
                    self._append_output(f"\n(exit {returncode})\n")
                    self.output.set_status(f"{label}: exit {returncode}")
                if "Build" in label or "Restore" in label:
                    self._schedule_refresh()
                return False

            try:
                GLib.idle_add(_done)
            except Exception as e:
                logger.debug(f"stream done schedule failed: {e!r}")

        try:
            handle = dotnet_cli.run_streaming(argv, cwd, on_line, on_done)
        except Exception as e:
            logger.debug(f"stream start failed: {e!r}")
            if self.output is not None:
                self.output.set_status(f"{label} failed to start.")
            return
        self._track_stream(handle)

    def _build_solution(self) -> None:
        if not self._model:
            if self.output is not None:
                self.output.set_status("No solution loaded — nothing to build.")
            return
        target = self._model.path or self._model.root_dir
        self._run_stream([self._dotnet(), "build", target], self._model.root_dir, "Build")

    def _build_project(self, project: str) -> None:
        root = self._model.root_dir if self._model else os.path.dirname(project)
        self._run_stream([self._dotnet(), "build", project], root, "Build project")

    def _run_project(self, project: str) -> None:
        root = self._model.root_dir if self._model else os.path.dirname(project)
        self._run_stream([self._dotnet(), "run", "--project", project], root, "Run")

    def _restore(self) -> None:
        if not self._model:
            if self.output is not None:
                self.output.set_status("No solution loaded — nothing to restore.")
            return
        target = self._model.path or self._model.root_dir
        self._run_stream([self._dotnet(), "restore", target], self._model.root_dir, "Restore")

    # -- test explorer -----------------------------------------------
    def _test_projects(self) -> list:
        if not self._model:
            return []
        return [p for p in self._model.projects if p.is_test_project] or list(self._model.projects)

    def _refresh_tests(self) -> None:
        if self.testpanel is None or self._discovering_tests:
            return
        projects = self._test_projects()
        if not projects:
            self.testpanel.set_status("No projects in solution.")
            return
        self._discovering_tests = True
        self.testpanel.set_projects([(p.name, p.path) for p in projects])
        dotnet = self._dotnet()

        def _worker() -> None:
            results: dict[str, list[str]] = {}
            for project in projects:
                try:
                    results[project.path] = testing_mod.list_tests(dotnet, project.path)
                except Exception as e:
                    logger.debug(f"test discovery failed for {project.path}: {e!r}")
                    results[project.path] = []

            def _done() -> bool:
                self._discovering_tests = False
                if self.testpanel is not None:
                    self.testpanel.set_tests(results)
                return False

            GLib.idle_add(_done)

        threading.Thread(target=_worker, name="thor-csharp-test-discover", daemon=True).start()

    def _run_test_project(self, project: str, fqn: str | None = None) -> None:
        if self.output is None or self.testpanel is None:
            return
        root = self._model.root_dir if self._model else os.path.dirname(project)
        argv = [self._dotnet(), "test", project, "--nologo", "-v", "n"]
        if fqn:
            argv += ["--filter", f"FullyQualifiedName={fqn}"]
        label = f"Test {os.path.basename(project)}{f':{fqn}' if fqn else ''}"
        self.testpanel.mark_running(project, fqn)
        self._append_output(f"\n$ {' '.join(argv)}\n")
        self.output.set_status(label + "…")
        lines: list[str] = []

        def on_line(_stream: str, text: str) -> None:
            lines.append(text)
            self._append_output(text)

        def on_done(returncode: int) -> None:
            def _done() -> bool:
                self._untrack_stream(handle)
                self._flush_output()
                run = testing_mod.parse_test_output("".join(lines), project)
                outcomes = {c.name: c.outcome for c in run.cases}
                if self.testpanel is not None:
                    if outcomes:
                        self.testpanel.apply_results(project, outcomes)
                    else:
                        summary = f"exit {returncode}"
                        if run.total:
                            summary = f"{run.passed} passed, {run.failed} failed, {run.skipped} skipped"
                        self.testpanel.set_status(f"{os.path.basename(project)}: {summary}")
                if self.output is not None:
                    self._append_output(f"\n(exit {returncode})\n")
                    if run.total:
                        self.output.set_status(
                            f"{label}: {run.passed} passed, {run.failed} failed, "
                            f"{run.skipped} skipped (exit {returncode})"
                        )
                    else:
                        self.output.set_status(f"{label}: exit {returncode}")
                return False

            try:
                GLib.idle_add(_done)
            except Exception as e:
                logger.debug(f"test done schedule failed: {e!r}")

        try:
            handle = dotnet_cli.run_streaming(argv, root, on_line, on_done)
        except Exception as e:
            logger.debug(f"test stream start failed: {e!r}")
            self.testpanel.set_status(f"{label}: failed to start.")
            return
        self._track_stream(handle)

    def _run_all_tests(self) -> None:
        projects = [p.path for p in self._test_projects()]
        if not projects:
            if self.output is not None:
                self.output.set_status("No test projects found.")
            elif self.testpanel is not None:
                self.testpanel.set_status("No test projects found.")
            return

        def _chain(index: int) -> None:
            if index >= len(projects):
                return
            project = projects[index]
            root = self._model.root_dir if self._model else os.path.dirname(project)
            argv = [self._dotnet(), "test", project, "--nologo", "-v", "n"]
            self._append_output(f"\n$ {' '.join(argv)}\n")
            if self.testpanel is not None:
                self.testpanel.mark_running(project)
            lines: list[str] = []

            def on_line(_stream: str, text: str) -> None:
                lines.append(text)
                self._append_output(text)

            def on_done(_rc: int) -> None:
                def _done() -> bool:
                    self._untrack_stream(handle)
                    self._flush_output()
                    run = testing_mod.parse_test_output("".join(lines), project)
                    if self.testpanel is not None:
                        outcomes = {c.name: c.outcome for c in run.cases}
                        if outcomes:
                            self.testpanel.apply_results(project, outcomes)
                    _chain(index + 1)
                    return False

                try:
                    GLib.idle_add(_done)
                except Exception as e:
                    logger.debug(f"test chain schedule failed: {e!r}")

            try:
                handle = dotnet_cli.run_streaming(argv, root, on_line, on_done)
            except Exception as e:
                logger.debug(f"test chain start failed: {e!r}")
                if self.testpanel is not None:
                    self.testpanel.set_status(f"{os.path.basename(project)}: failed to start.")
                return
            self._track_stream(handle)

        _chain(0)
