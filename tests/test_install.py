"""install.sh, run for real against a temporary home folder."""

import os
import shutil
import subprocess

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _system_python_has_libraries():
    code = ("import sys; from thor import doctor; "
            "sys.exit(any(r for _l, r in doctor.missing_libraries()))")
    try:
        return subprocess.run(["/usr/bin/python3", "-c", code], cwd=REPO,
                              capture_output=True).returncode == 0
    except FileNotFoundError:
        return False


@pytest.fixture
def install(tmp_path):
    home = tmp_path / "a home"  # with a space, like some people's

    def run(*args, check=True, source=REPO):
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        env.update(HOME=str(home), PATH=f"{home}/.local/bin:/usr/bin:/bin")
        result = subprocess.run([os.path.join(source, "install.sh"), *args], env=env,
                                capture_output=True, text=True)
        assert not check or result.returncode == 0, result.stdout + result.stderr
        return result

    run.home, run.bin = home, home / ".local/bin"
    run.apps = home / ".local/share/thor/app"
    return run


needs_libraries = pytest.mark.skipif(
    not _system_python_has_libraries(), reason="the system Python lacks GTK or GtkSourceView")


@needs_libraries
def test_install_update_uninstall(install):
    old = install.home / ".local/share/thor/styles/atom-one-dark.xml"
    old.parent.mkdir(parents=True)
    shutil.copy(os.path.join(REPO, "thor/data/styles/atom-one-dark.xml"), old)
    mine = old.with_name("mine.xml")
    mine.write_text("mine")

    install()
    for name in ("thor", "thor-code", "thor-open"):
        result = subprocess.run([install.bin / name, "--version"], capture_output=True, text=True)
        assert result.stdout.startswith("Thor "), result.stderr
    entry = (install.home / ".local/share/applications/dev.thor.Editor.desktop").read_text()
    assert f'Exec="{install.bin}/thor" %F' in entry
    assert f'Exec="{install.bin}/thor" --new-window' in entry
    assert not old.exists() and mine.exists()

    first = os.path.realpath(install.bin / "thor")
    install()
    assert os.path.realpath(install.bin / "thor") != first
    assert os.path.exists(first)  # a window may still be running from it
    install()
    assert not os.path.exists(first)

    settings = install.home / ".config/thor/settings.toml"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text("")
    install("--uninstall")
    assert list(install.bin.iterdir()) == []
    assert not install.apps.exists() and not list(install.home.rglob("dev.thor.*"))
    assert settings.exists() and mine.exists()


@needs_libraries
def test_dev_install_runs_the_checkout(install):
    install()
    install("--dev")
    assert os.path.realpath(install.bin / "thor") == os.path.join(REPO, "thor-cli")
    assert not install.apps.exists()
    install("--uninstall")
    assert os.path.exists(os.path.join(REPO, "thor-cli"))


@needs_libraries
def test_other_programs_called_thor_are_left_alone(install):
    install.bin.mkdir(parents=True)
    other = install.bin / "thor"
    other.write_text("#!/usr/bin/env ruby\n")
    result = install(check=False)
    assert result.returncode == 1 and "another program" in result.stderr
    assert not install.apps.exists()
    install("--uninstall")
    assert other.read_text() == "#!/usr/bin/env ruby\n"


@needs_libraries
def test_launchers_of_earlier_versions_are_replaced(install):
    install.bin.mkdir(parents=True)
    (install.bin / "thor-cli").write_text('_THOR_BAKED_SRC = "/old"\n')
    (install.bin / "thor").write_text('#!/usr/bin/env bash\nexec python3 "/x/thor-cli" "$@"\n')
    install()
    assert (install.bin / "thor").is_symlink()
    assert not (install.bin / "thor-cli").exists()


def test_uninstall_without_install_is_harmless(install):
    install("--uninstall")


def test_unknown_option(install):
    assert install("--nonsense", check=False).returncode == 1
