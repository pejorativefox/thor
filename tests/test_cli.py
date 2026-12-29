"""The ``thor`` command: what it hands over, starts and refuses."""

import os
import subprocess
import sys

import pytest

from thor import app, cli, doctor


@pytest.fixture
def command(tmp_path, monkeypatch):
    """Runs the command with window, fork and IPC replaced by recorders."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("THOR_DEBUG", raising=False)
    monkeypatch.setattr(doctor, "launch_problem", lambda: None)

    class Command:
        live = None  # folder that is open in another window
        started, detached, sent = None, False, []

        def __call__(self, *args):
            return cli.main(["thor", *args])

    command = Command()
    command.sent = []
    monkeypatch.setattr(app, "main", lambda argv: setattr(command, "started", argv) or 0)
    monkeypatch.setattr(cli, "_detach", lambda: setattr(command, "detached", True))
    monkeypatch.setattr(cli.ipc, "is_root_live", lambda root: root == command.live)
    monkeypatch.setattr(cli.ipc, "find_live_root_for_path", lambda path: (
        command.live if command.live and path.startswith(command.live) else None))
    monkeypatch.setattr(cli.ipc, "notify_existing",
                        lambda *request: command.sent.append(request) or True)
    return command


def test_folder_starts_in_the_background(command, tmp_path):
    assert command() == 0
    assert command.started == ["thor", str(tmp_path)]
    assert command.detached


def test_positions_reach_the_window(command, tmp_path):
    command("a.py:3:7", "+9", "b.py")
    assert command.started == ["thor", "+3:7", str(tmp_path / "a.py"),
                               "+9", str(tmp_path / "b.py")]


def test_open_folder_is_reused(command, tmp_path):
    command.live = str(tmp_path)
    assert command(".") == 0
    assert command("x.py:2") == 0
    assert command.started is None
    path = str(tmp_path / "x.py")
    assert command.sent == [(str(tmp_path), [], {}), (str(tmp_path), [path], {path: (2, None)})]


def test_only_files_nobody_has_open_start_a_window(command, tmp_path):
    (tmp_path / "open").mkdir()
    command.live = str(tmp_path / "open")
    command("open/a.py", "b.py")
    assert command.started == ["thor", str(tmp_path / "b.py")]


@pytest.mark.parametrize("option", ["--wait", "--new-window"])
def test_new_window_is_never_handed_over(command, tmp_path, option):
    command.live = str(tmp_path)
    command("x.py", option)
    assert command.sent == []
    assert command.started == ["thor", "--new-window", str(tmp_path / "x.py")]
    assert command.detached is (option == "--new-window")


@pytest.mark.parametrize("args", [("nowhere/",), ("nowhere/x.py",), (".", "sub")])
def test_mistakes_are_reported(command, tmp_path, capsys, args):
    (tmp_path / "sub").mkdir()
    assert command(*args) == 2
    assert "folder" in capsys.readouterr().err
    assert command.started is None


def test_missing_library_is_reported_before_detaching(command, monkeypatch, capsys):
    monkeypatch.setattr(doctor, "launch_problem", lambda: "thor: missing GTK")
    assert command() == 1
    assert "missing GTK" in capsys.readouterr().err
    assert not command.detached


def test_unknown_option_is_an_error(command):
    with pytest.raises(SystemExit) as error:
        command("--nwe-window")
    assert error.value.code == 2


def test_command_does_not_load_gtk():
    code = "import sys, thor.cli; sys.exit('gi' in sys.modules)"
    root = os.path.dirname(os.path.dirname(cli.__file__))
    assert subprocess.run([sys.executable, "-c", code], cwd=root).returncode == 0


def test_project_files_cannot_shadow_modules(tmp_path):
    (tmp_path / "json.py").write_text("raise SystemExit('shadowed')")
    result = subprocess.run([*cli.self_command(), "--version"], cwd=tmp_path,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("Thor ")
