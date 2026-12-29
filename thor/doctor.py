# -*- coding: utf-8 -*-
"""``thor --doctor``: what is missing on this system, and how to get it."""

from __future__ import annotations

import importlib.util
import os
import shutil
import sys

from . import xdg

#: (typelib, version, what it is, required)
TYPELIBS = (
    ("Gtk", "3.0", "GTK 3", True),
    ("GtkSource", "4", "GtkSourceView 4", True),
    ("Vte", "2.91", "VTE (built-in terminal)", False),
)
_CAIRO = "Cairo bindings (gutter markers and word ticks)"

_INSTALL = {
    "debian": "sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-gtksource-4 gir1.2-vte-2.91",
    "fedora": "sudo dnf install python3-gobject gtk3 gtksourceview4 vte291",
    "arch": "sudo pacman -S python-gobject python-cairo gtk3 gtksourceview4 vte3",
}
_GENERIC = "install PyGObject, GTK 3, GtkSourceView 4 and VTE 2.91 (with introspection data)"


def install_hint(os_release: str = "/etc/os-release") -> str:
    """The command that installs Thor's system packages on this distribution."""
    ids: list[str] = []
    try:
        with open(os_release, encoding="utf-8") as f:
            for line in f:
                key, _, value = line.strip().partition("=")
                if key in ("ID", "ID_LIKE"):
                    ids += value.strip("\"'").split()
    except OSError:
        pass
    if "ubuntu" in ids:
        ids.append("debian")
    # Unknown distributions: go by the package manager they use.
    ids += [name for tool, name in (("apt", "debian"), ("dnf", "fedora"), ("pacman", "arch"))
            if shutil.which(tool)]
    return next((_INSTALL[name] for name in ids if name in _INSTALL), _GENERIC)


def missing_libraries() -> list[tuple[str, bool]]:
    """``(description, required)`` for each library that can't be loaded."""
    if importlib.util.find_spec("gi") is None:
        return [("PyGObject for this Python (" + sys.executable + ")", True)]
    import gi

    missing = []
    for name, version, label, required in TYPELIBS:
        try:
            gi.require_version(name, version)
            importlib.import_module(f"gi.repository.{name}")
        except (ImportError, ValueError):
            missing.append((label, required))
    try:
        gi.require_foreign("cairo")
    except ImportError:
        missing.append((_CAIRO, False))
    return missing


def missing_message() -> str:
    required = [label for label, needed in missing_libraries() if needed]
    if not required:
        return "thor: the editor window could not be loaded; run with THOR_DEBUG=1 for details"
    return f"thor: missing {', '.join(required)}\n  {install_hint()}"


def launch_problem() -> str | None:
    """Why a window can't be shown, without loading GTK; None if it should work."""
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return "thor: no graphical session (neither DISPLAY nor WAYLAND_DISPLAY is set)"
    if importlib.util.find_spec("gi") is None:
        return missing_message()
    import gi

    try:
        for name, version, _label, required in TYPELIBS:
            if required:
                gi.require_version(name, version)
    except ValueError:
        return missing_message()
    return None


def main() -> int:
    failures = warnings = 0

    def check(label: str, ok: bool, hint: str, required: bool = False) -> None:
        nonlocal failures, warnings
        print(f"[{'ok' if ok else 'FAIL' if required else 'warn'}] {label}")
        if not ok:
            print(f"       -> {hint}")
            failures += required
            warnings += not required

    print("== Thor doctor ==")
    missing = dict(missing_libraries())
    if any(label.startswith("PyGObject") for label in missing):
        check("PyGObject", False, install_hint(), required=True)
    else:
        for _name, _version, label, required in TYPELIBS:
            check(label, label not in missing, install_hint(), required)
        check(_CAIRO, _CAIRO not in missing, install_hint())
    check("display", bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
          "neither DISPLAY nor WAYLAND_DISPLAY is set; Thor needs a graphical session")
    for relative in ("styles/atom-one-dark.xml", "lang/csharp.lang", "dev.thor.Editor.desktop"):
        check(f"bundled {relative}", os.path.isfile(os.path.join(xdg.DATA_DIR, relative)),
              "the installation is incomplete; reinstall Thor", required=True)

    print("\n-- optional --")
    for command, hint in (
        ("git", "needed for change markers and file colours"),
        ("thor", "run ./install.sh, and make sure ~/.local/bin is on your PATH"),
        ("dotnet", "install the .NET SDK for C# support"),
    ):
        check(command, shutil.which(command) is not None, hint)
    roslyn = os.path.expanduser("~/.dotnet/tools/roslyn-language-server")
    check("roslyn-language-server",
          os.path.isfile(roslyn) or shutil.which("roslyn-language-server") is not None,
          "dotnet tool install --global --prerelease roslyn-language-server")

    print("\n-- logs --")
    for path in (xdg.marker_log_path(), os.path.join(xdg.roslyn_log_dir(), "roslyn-stderr.log")):
        print(path if os.path.isfile(path) else f"{path} (not written yet)")
    print("Run with THOR_DEBUG=1 for detailed logs.\n")
    if failures:
        print(f"{failures} problem(s) keep Thor from starting.")
        return 1
    print(f"Thor can run; {warnings} optional item(s) missing." if warnings else "Everything is in place.")
    return 0


__all__ = ["install_hint", "main", "missing_libraries", "missing_message"]
