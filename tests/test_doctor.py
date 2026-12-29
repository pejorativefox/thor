"""Self-check: hints per distribution and a hard failure without GTK."""

import pytest

from thor import app, doctor


@pytest.mark.parametrize("release, command", [
    ('ID=fedora\n', "dnf"), ('ID=nobara\nID_LIKE="fedora rhel"\n', "dnf"),
    ('ID=linuxmint\nID_LIKE="ubuntu debian"\n', "apt"), ('ID=ubuntu\n', "apt"),
    ('ID=arch\n', "pacman"), ('ID=other\n', "PyGObject"),
])
def test_install_hint(tmp_path, monkeypatch, release, command):
    monkeypatch.setattr(doctor.shutil, "which", lambda _tool: None)
    path = tmp_path / "os-release"
    path.write_text(release)
    assert command in doctor.install_hint(str(path))


def test_install_hint_falls_back_to_package_manager(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor.shutil, "which", lambda tool: tool == "dnf")
    assert "dnf" in doctor.install_hint(str(tmp_path / "missing"))


def test_missing_required_library_fails(monkeypatch, capsys):
    monkeypatch.setattr(doctor, "missing_libraries", lambda: [("GtkSourceView 4", True)])
    assert doctor.main() == 1
    assert "[FAIL] GtkSourceView 4" in capsys.readouterr().out


def test_launch_without_gtksource_names_the_package(monkeypatch, capsys):
    monkeypatch.setattr(app, "ThorWindow", None)
    monkeypatch.setattr(doctor, "missing_libraries", lambda: [("GtkSourceView 4", True)])
    assert app.main(["thor"]) == 1
    assert "missing GtkSourceView 4" in capsys.readouterr().err


def test_missing_cairo_bindings_are_reported(monkeypatch):
    gi = pytest.importorskip("gi")

    def missing(_name):
        raise ImportError

    monkeypatch.setattr(gi, "require_foreign", missing)
    assert (doctor._CAIRO, False) in doctor.missing_libraries()
