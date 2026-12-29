"""settings.toml and .editorconfig resolution (headless)."""

import pytest

from thor import editorconfig, settings


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr(settings.xdg, "state_path", lambda: str(tmp_path / "state.toml"))
    return tmp_path / "settings.toml"


def test_defaults_without_file(config):
    assert settings.current().get("editor", "tab_width") == 4
    assert settings.current().errors == []


def test_template_is_valid_and_changes_nothing(config):
    settings.ensure_file()
    loaded = settings.load()
    assert loaded.errors == []
    assert loaded.explicit("editor", "tab_width") is None


def test_invalid_values_fall_back_and_are_reported(config):
    config.write_text('[editor]\ntab_width = "big"\ntypo = 1\n')
    loaded = settings.load()
    assert loaded.get("editor", "tab_width") == 4
    assert len(loaded.errors) == 2


def test_set_value_keeps_comments_and_other_keys(config):
    config.write_text("# mine\n[editor]\ntab_width = 2  # narrow\n\n[languages.go]\ntab_width = 8\n")
    assert settings.set_value("editor", "word_wrap", True)
    assert settings.set_value("appearance", "theme", 'we"ird')
    text = config.read_text()
    assert "# mine" in text and "tab_width = 2  # narrow" in text
    loaded = settings.load()
    assert loaded.get("editor", "word_wrap") is True
    assert loaded.get("appearance", "theme") == 'we"ird'
    assert loaded.editor_options("go")["tab_width"] == 8


def test_set_value_uncomments_template_line(config):
    assert settings.set_value("editor", "tab_width", 2)
    assert config.read_text().splitlines().count("tab_width = 2") == 1
    assert settings.current().get("editor", "tab_width") == 2


def test_set_value_never_touches_a_broken_file(config):
    config.write_text("[editor\noops")
    assert settings.set_value("editor", "tab_width", 2) is False
    assert config.read_text() == "[editor\noops"


def test_precedence_language_then_editorconfig(config, tmp_path):
    config.write_text("[editor]\ntab_width = 3\n[languages.js]\ntab_width = 2\n")
    project = tmp_path / "p"
    project.mkdir()
    (project / ".editorconfig").write_text(
        "root = true\n[*.js]\nindent_style = tab\nend_of_line = crlf\n")
    options = settings.load().editor_options("js", str(project / "a.js"))
    assert options["tab_width"] == 2
    assert options["insert_spaces"] is False
    assert options["newline"] == "\r\n"
    assert settings.load().editor_options("makefile")["insert_spaces"] is False


@pytest.mark.parametrize("glob, path, expected", [
    ("*", "a/b.c", True),
    ("*.py", "a/b.py", True),
    ("*.py", "a/b.pyc", False),
    ("/*.py", "a/b.py", False),
    ("src/*.py", "src/b.py", True),
    ("src/*.py", "src/x/b.py", False),
    ("src/**.py", "src/x/b.py", True),
    ("a/**/z", "a/z", True),
    ("a/**/z", "a/b/c/z", True),
    ("*.{js,ts}", "x.ts", True),
    ("*.{js}", "x.js", False),
    ("f{1..3}", "f2", True),
    ("f{1..3}", "f4", False),
    ("[!a]x", "bx", True),
    ("[!a]x", "ax", False),
    ("Makefile", "sub/Makefile", True),
])
def test_editorconfig_globs(glob, path, expected):
    assert editorconfig.matches(glob, path) is expected


def test_editorconfig_nearest_wins_and_root_stops(tmp_path):
    (tmp_path / ".editorconfig").write_text("[*]\nindent_size = 8\ntab_width = 8\n")
    inner = tmp_path / "in"
    inner.mkdir()
    (inner / ".editorconfig").write_text("[*]\nindent_size = 2\n")
    assert editorconfig.editor_options(str(inner / "f"))["tab_width"] == 2
    (inner / ".editorconfig").write_text("root = true\n[*.x]\nindent_size = 2\n")
    assert editorconfig.editor_options(str(inner / "f")) == {}
