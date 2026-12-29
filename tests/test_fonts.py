"""Fonts: headless get/set roundtrip + palette registry (no display)."""

import thor.fonts as fonts
import thor.palette as palette


class _FakeWindow:
    def __init__(self):
        self._panel_state = {}


def _reset():
    fonts._CACHE.clear()


def test_defaults_empty(tmp_path, monkeypatch):
    _reset()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    for kind in fonts.KINDS:
        assert fonts.current(kind) == ""


def test_set_font_roundtrip_windowless(tmp_path, monkeypatch):
    _reset()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert fonts.set_font(None, "editor", "Monospace 12") is True
    assert fonts.current("editor") == "Monospace 12"
    assert fonts.set_font(None, "bogus", "Monospace 12") is False


def test_set_font_persists_across_restart(tmp_path, monkeypatch):
    _reset()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert fonts.set_font(_FakeWindow(), "terminal", "Monospace 14") is True
    _reset()
    assert fonts.current("terminal") == "Monospace 14"


def test_font_from_older_version_still_applies(tmp_path, monkeypatch):
    from thor import state

    _reset()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    state.save_state({"editor_font": "Mono 9"})
    assert fonts.current("editor") == "Mono 9"


def test_apply_all_headless_no_crash(tmp_path, monkeypatch):
    _reset()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    fonts.apply_all(None)
    fonts.apply_all(_FakeWindow())
    fonts.apply_to_view(None)
    fonts.apply_to_term(None)
    fonts.apply_to_panel_widget(None)


def test_palette_lists_font_commands():
    labels = [c["label"] for c in palette.get_commands(_FakeWindow())]
    assert "Select Fonts" in labels
