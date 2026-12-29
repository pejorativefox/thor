"""Shared helpers for the tests/ suite.

Canonical home for the small duplicates that grew a copy in every test
module: tmp-file touching, throwaway git repos (every git spawn carries
``timeout=10`` so a wedged git can never hang the suite), silent GTK
probes, a polling ``wait_for``, and duck-typed Fake* stand-ins.

Test modules SHOULD import from here::

    from conftest import _touch, _init_repo, wait_for

NOTE: ``test_helpers.py`` is NOT this module — it holds real unit tests
for the dotnet helpers. It re-exports a few of these names for backward
compat.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time

import pytest


# --- test-session state isolation -------------------------------------------
# thor.logging_config installs an always-on DEBUG file handler into
# $XDG_STATE_HOME/thor/logs/thor.log at the first thor import. Without this
# redirect, every pytest run sprays test-double noise (FakeWindow tracebacks,
# fixture paths, deliberate init-error tests) into the user's real log.
# This runs at conftest import time — before any test module imports thor —
# so the file handler lands in a per-session sandbox instead. Restored and
# removed when the session ends.
# Config and cache are redirected too: tests toggle settings and save
# sessions, and must never touch the developer's own.
_SANDBOX = tempfile.mkdtemp(prefix="thor-test-home-")
_SAVED_ENV = {}
for _name in ("CONFIG", "CACHE", "STATE"):
    _key = f"XDG_{_name}_HOME"
    _SAVED_ENV[_key] = os.environ.get(_key)
    os.environ[_key] = os.path.join(_SANDBOX, _name.lower())


@pytest.fixture(scope="session", autouse=True)
def _restore_test_home():
    yield
    for key, value in _SAVED_ENV.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    shutil.rmtree(_SANDBOX, ignore_errors=True)


def load_script(filename):
    """Import an extension-less launcher script from the repo root."""
    import importlib.machinery
    import importlib.util

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), filename)
    loader = importlib.machinery.SourceFileLoader(filename.replace("-", "_"), path)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def touch(path, content="x"):
    """Create ``path`` (plus parents) with ``content``; return ``path``."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w") as f:
        f.write(content)
    return path


_touch = touch


def git_run(args, cwd, **kw):
    """Run ``git`` with sane test defaults (``timeout=10`` included)."""
    kw.setdefault("check", True)
    kw.setdefault("stdout", subprocess.DEVNULL)
    kw.setdefault("stderr", subprocess.DEVNULL)
    kw.setdefault("timeout", 10)
    return subprocess.run(["git", *args], cwd=cwd, **kw)


def init_repo(path):
    """``git init`` + test identity in ``path``; return ``path``."""
    git_run(["init"], cwd=path)
    git_run(["config", "user.email", "t@t.t"], cwd=path)
    git_run(["config", "user.name", "t"], cwd=path)
    return path


_init_repo = init_repo


def has_git():
    return shutil.which("git") is not None


def wait_for(predicate, timeout_s=10.0, interval=0.05):
    """Poll ``predicate`` until true; bounded by ``timeout_s``."""
    end = time.time() + timeout_s
    while time.time() < end:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def probe_gtk():
    """Return Gtk, or None when unavailable/headless. Never prints."""
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk

        result = Gtk.init_check()
        ok = result[0] if isinstance(result, tuple) else bool(result)
        return Gtk if ok else None
    except Exception:
        return None


def probe_gtk_gdk():
    """Return (Gtk, Gdk), or None when unavailable/headless. Never prints."""
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gtk, Gdk

        result = Gtk.init_check()
        ok = result[0] if isinstance(result, tuple) else bool(result)
        return (Gtk, Gdk) if ok else None
    except Exception:
        return None


def probe_gtk_source():
    """Return (Gtk, GtkSource), or None. Never prints."""
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("GtkSource", "4")
        from gi.repository import Gtk, GtkSource

        result = Gtk.init_check()
        ok = result[0] if isinstance(result, tuple) else bool(result)
        return (Gtk, GtkSource) if ok else None
    except Exception:
        return None


@pytest.fixture
def display():
    """GTK 3 on a display, or skip: creating widgets without one crashes."""
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
    except (ImportError, ValueError):
        pytest.skip("needs GTK 3")
    result = Gtk.init_check()
    if not (result[0] if isinstance(result, tuple) else result):
        pytest.skip("needs a display")


class FakeLocation:
    def __init__(self, path="/tmp/Foo.cs"):
        self._path = path

    def get_path(self):
        return self._path

    def has_uri_scheme(self, scheme):
        return scheme == "file"


class FakeIter:
    def __init__(self, line=0):
        self._line = line

    def get_line(self):
        return self._line


class FakeDoc:
    """Duck-typed Thor document: location + dirty flag + text + signals."""

    def __init__(self, path="/tmp/Foo.cs", modified=False, text=""):
        self._location = FakeLocation(path)
        self._modified = modified
        self._text = text
        self.connected = []
        self.disconnected = []

    def get_location(self):
        return self._location

    def get_file(self):
        raise AttributeError("no file")

    def get_modified(self):
        return self._modified

    def get_line_count(self):
        return len(self._text.splitlines())

    def get_bounds(self):
        return object(), object()

    def get_text(self, _start, _end, _hidden):
        return self._text

    def connect(self, signal, _handler):
        self.connected.append(signal)
        return len(self.connected)

    def disconnect(self, handler_id):
        self.disconnected.append(handler_id)


class FakeWindow:
    """Duck-typed Thor window: document list + signal connect."""

    def __init__(self, docs=()):
        self._docs = list(docs)
        self.connected = []

    def get_documents(self):
        return list(self._docs)

    def connect(self, signal, _handler):
        self.connected.append(signal)
        return len(self.connected)


class FakeBuffer:
    """Duck-typed text buffer holding plain text."""

    def __init__(self, text=""):
        self._text = text

    def get_text(self):
        return self._text


# Backward-compat aliases for modules that defined their own _
_FakeDoc = FakeDoc
_FakeWindow = FakeWindow
_FakeBuffer = FakeBuffer


@pytest.fixture
def gtk():
    """GTK 3 with GtkSourceView 4 on a display, or skip."""
    found = probe_gtk_source()
    if found is None:
        if os.environ.get("THOR_REQUIRE_GUI"):  # CI: a skip would hide a broken setup
            pytest.fail("GTK 3, GtkSourceView 4 or the display is missing")
        pytest.skip("needs a display, GTK 3 and GtkSourceView 4")
    return found[0]


def pump(gtk, seconds=0.0):
    """Run pending GTK events, for at least *seconds*."""
    end = time.monotonic() + seconds
    while True:
        while gtk.events_pending():
            gtk.main_iteration()
        if time.monotonic() >= end:
            return
        time.sleep(0.01)


def pump_until(gtk, condition, timeout=8.0):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        pump(gtk, 0.02)


@pytest.fixture
def make_window(gtk, tmp_path, monkeypatch):
    """Factory for windows on a project folder, with isolated settings.

    ``window.answers`` scripts dialog replies and ``window.asked`` records
    the questions; an unexpected question fails the test instead of hanging.
    """
    from thor import autoreload, find, fonts, keybinds, occurrences, search, statusbar, xdg
    from thor.window import ThorWindow

    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setattr(xdg, "state_path", lambda: str(config / "state.toml"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state-home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache-home"))
    fonts._CACHE.clear()
    windows = []

    def make(folder=None):
        window = ThorWindow(gtk.Application(application_id="dev.thor.Test"),
                            str(folder) if folder else None)
        window.asked, window.answers = [], []

        def ask(title, detail, _choices, default):
            window.asked.append(f"{title} {detail}")
            assert window.answers, f"unexpected question: {title}"
            return window.answers.pop(0)

        window._ask = ask
        for feature in (find, search, statusbar, occurrences, autoreload, keybinds):
            feature.attach(window)
        window.present()
        pump(gtk)
        windows.append(window)
        return window

    yield make
    for window in windows:
        window.destroy()
    pump(gtk)
    fonts._CACHE.clear()
    autoreload._baselines.clear()
    autoreload._conflicts.clear()
