# -*- coding: utf-8 -*-
"""The ``thor`` command.

Hands the request to a window that already has the folder open, or starts a
new one in the background so the terminal is free again. GTK is only loaded
in the process that shows the window.
"""

from __future__ import annotations

import argparse
import os
import sys

from . import __version__, ipc, xdg
from .targets import _resolve_initial_target_with_lines

_MAX_STDERR_LOG = 1024 * 1024


def _version() -> str:
    """The version, with the commit when installed by install.sh."""
    package = os.path.dirname(os.path.abspath(__file__))
    try:
        with open(os.path.join(os.path.dirname(package), "BUILD"), encoding="utf-8") as f:
            return f"Thor {__version__} ({f.read().strip()})"
    except OSError:
        return f"Thor {__version__}"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="thor",
        description="Open folders and files in the Thor editor.",
        epilog="Examples:  thor .   thor src/app.py:12:5   git config core.editor 'thor --wait'")
    parser.add_argument("paths", nargs="*", metavar="path",
                        help="a folder, or a file as file, file:line[:column] or +line file "
                             "(default: the current folder)")
    parser.add_argument("-n", "--new-window", action="store_true",
                        help="open a new window even if the folder is already open")
    parser.add_argument("-w", "--wait", action="store_true",
                        help="open a new window and return when it is closed")
    parser.add_argument("--foreground", action="store_true",
                        help="keep running in this terminal and show messages here")
    parser.add_argument("--doctor", action="store_true", help="check the installation")
    parser.add_argument("-v", "--version", action="version", version=_version())
    return parser


def self_command() -> list[str]:
    """Argv prefix that runs this same copy of Thor with the same Python.

    ``-m thor`` would search the current directory first, and that is the
    user's project: a ``json.py`` there must not end up inside the editor.
    """
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = ("import sys; sys.path[0] = sys.argv.pop(1); "
            "from thor.cli import main; sys.exit(main())")
    return [sys.executable, "-c", code, root]


def _error(message: str) -> int:
    print(f"thor: {message}", file=sys.stderr)
    return 2


def _describe(files: list[str], positions: dict) -> list[str]:
    args = []
    for path in files:
        if path in positions:
            line, column = positions[path]
            args.append(f"+{line}:{column}" if column else f"+{line}")
        args.append(path)
    return args


def _hand_over(folder: str | None, files: list[str], positions: dict) -> list[str] | None:
    """Offer the request to open windows. Returns the files left, None if all done."""
    if folder is not None:
        if ipc.is_root_live(folder) and ipc.notify_existing(folder, files, positions):
            print(f"thor: {folder} is already open; switched to its window", file=sys.stderr)
            return None
        return files
    left = []
    for path in files:
        live = ipc.find_live_root_for_path(path)
        if not (live and ipc.notify_existing(live, [path], positions)):
            left.append(path)
    return left or None


def _detach() -> bool:
    """Continue in a background process. True in the parent, which is done."""
    log = os.path.join(xdg.log_dir(), "stderr.log")
    sys.stdout.flush()
    sys.stderr.flush()
    if os.fork():
        return True
    os.setsid()  # closing the terminal must not close the editor
    null = os.open(os.devnull, os.O_RDWR)
    try:
        if os.path.exists(log) and os.path.getsize(log) > _MAX_STDERR_LOG:
            os.unlink(log)
        errors = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    except OSError:
        errors = null
    os.dup2(null, 0)
    os.dup2(errors, 1)
    os.dup2(errors, 2)
    return False


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_intermixed_args(sys.argv[1:] if argv is None else argv[1:])
    from . import doctor

    if args.doctor:
        return doctor.main()
    folder, files, positions = _resolve_initial_target_with_lines(
        ["thor", *args.paths], cwd=os.getcwd())
    if folder is not None and not os.path.isdir(folder):
        return _error(f"no such folder: {folder}")
    for path in files:
        if os.path.isdir(path):
            return _error("only one folder can be opened at a time")
        if not os.path.isdir(os.path.dirname(path)):
            return _error(f"no such folder: {os.path.dirname(path)}")

    if not (args.new_window or args.wait):
        left = _hand_over(folder, files, positions)
        if left is None:
            return 0
        files = left

    # Problems must be reported here: the background process has no terminal.
    problem = doctor.launch_problem()
    if problem:
        print(problem, file=sys.stderr)
        return 1
    stay = args.wait or args.foreground or bool(os.environ.get("THOR_DEBUG"))
    if not stay and _detach():
        return 0

    from .app import main as run

    command = ["thor", *(["--new-window"] if args.new_window or args.wait else [])]
    return run([*command, *([folder] if folder else []), *_describe(files, positions)])


if __name__ == "__main__":
    sys.exit(main())
