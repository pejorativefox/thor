# -*- coding: utf-8 -*-
"""User preferences: ``$XDG_CONFIG_HOME/thor/settings.toml`` (GTK-free).

``settings.toml`` belongs to the user: Thor only ever changes the single
line for a preference toggled in the UI, so comments and layout survive.
Window geometry lives in ``state.toml`` (``thor.state``), which Thor
rewrites freely.

Values written to ``state.toml`` by older versions (fonts, word wrap,
``[csharp]``, ``[features]``) still apply until the same key is set here.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field

from . import editorconfig, fileio, xdg
from .state import tomllib

logger = logging.getLogger(__name__)

DEFAULT_THEME = "atom-one-dark"

DEFAULTS: dict[str, dict] = {
    "editor": {
        "tab_width": 4,
        "insert_spaces": True,
        "word_wrap": False,
        "line_numbers": True,
        "highlight_current_line": True,
        "right_margin": 0,
        "trim_trailing_whitespace": False,
        "insert_final_newline": False,
        "editorconfig": True,
    },
    "appearance": {
        "theme": DEFAULT_THEME,
        "statusbar": True,
        "editor_font": "",
        "terminal_font": "",
        "panel_font": "",
    },
}

#: Languages whose files break with the wrong indentation character.
LANGUAGE_DEFAULTS: dict[str, dict] = {
    "makefile": {"insert_spaces": False, "tab_width": 8},
    "go": {"insert_spaces": False},
}
_RANGES = {"tab_width": (1, 32), "right_margin": (0, 1000)}

TEMPLATE = """\
# Thor settings. Saving this file applies it to the open window.
# Uncomment a line to change it; the values shown are the defaults.

[editor]
# tab_width = 4
# insert_spaces = true
# word_wrap = false
# line_numbers = true
# highlight_current_line = true
# right_margin = 0                  # column guide, 0 = off
# trim_trailing_whitespace = false  # on save
# insert_final_newline = false      # on save
# editorconfig = true               # .editorconfig files override the above

[appearance]
# theme = "atom-one-dark"           # or "atom-one-light", or any GtkSourceView scheme
# statusbar = true
# editor_font = "Monospace 11"
# terminal_font = "Monospace 11"
# panel_font = "Sans 10"

# Per-language overrides use GtkSourceView language ids:
# [languages.python3]
# tab_width = 4
#
# [languages.js]
# tab_width = 2

# [csharp]
# dotnet_executable = "dotnet"
# roslyn_server = "~/.dotnet/tools/roslyn-language-server"
# format_on_save = false
"""


def settings_path() -> str:
    # Next to state.toml, so redirecting one redirects both.
    return os.path.join(os.path.dirname(xdg.state_path()), "settings.toml")


def _valid(key: str, default, value):
    """*value* if it suits *key*, else None."""
    if isinstance(default, bool):
        return value if isinstance(value, bool) else None
    if isinstance(default, int):
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        low, high = _RANGES.get(key, (0, 1 << 31))
        return value if low <= value <= high else None
    return value if isinstance(value, str) else None


@dataclass
class Settings:
    raw: dict = field(default_factory=dict)
    #: Problems worth telling the user about.
    errors: list[str] = field(default_factory=list)

    def section(self, name: str) -> dict:
        value = self.raw.get(name)
        return value if isinstance(value, dict) else {}

    def explicit(self, section: str, key: str):
        """The user's own valid value, or None when not set."""
        values = self.section(section)
        if key not in values:
            return None
        return _valid(key, DEFAULTS[section][key], values[key])

    def get(self, section: str, key: str):
        value = self.explicit(section, key)
        return DEFAULTS[section][key] if value is None else value

    def editor_options(self, language: str | None = None, path: str | None = None) -> dict:
        """Editor options for one document, most specific source winning."""
        options = {key: self.get("editor", key) for key in DEFAULTS["editor"]}
        overrides = [LANGUAGE_DEFAULTS.get(language or "", {})]
        user = self.section("languages").get(language or "")
        if isinstance(user, dict):
            overrides.append(user)
        for source in overrides:
            for key, value in source.items():
                if key in options and _valid(key, DEFAULTS["editor"][key], value) is not None:
                    options[key] = value
        if path and options["editorconfig"]:
            options.update(editorconfig.editor_options(path))
        return options


def load(path: str | None = None) -> Settings:
    path = path or settings_path()
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        return Settings()
    except OSError as e:
        return Settings(errors=[f"Cannot read {path}: {e.strerror}"])
    if tomllib is None:
        return Settings(errors=["Reading settings.toml on Python 3.10 needs the tomli package."])
    try:
        raw = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        return Settings(errors=[f"settings.toml is not valid TOML: {e}"])
    result = Settings(raw)
    for name, defaults in DEFAULTS.items():
        values = raw.get(name, {})
        if not isinstance(values, dict):
            result.errors.append(f"“{name}” should be a [{name}] section.")
            continue
        for key, value in values.items():
            if key not in defaults:
                result.errors.append(f"Unknown setting “{name}.{key}”.")
            elif _valid(key, defaults[key], value) is None:
                result.errors.append(f"“{name}.{key}” has an invalid value: {value!r}.")
    return result


_cache: tuple[tuple, Settings] | None = None


def current() -> Settings:
    """Settings from disk, re-read only when the file changes."""
    global _cache
    path = settings_path()
    try:
        info = os.stat(path)
        key = (path, info.st_mtime_ns, info.st_size)
    except OSError:
        key = (path, None, None)
    if _cache is None or _cache[0] != key:
        _cache = (key, load(path))
    return _cache[1]


def ensure_file() -> str:
    """Create a commented settings file if there is none; returns its path."""
    path = settings_path()
    if not os.path.exists(path):
        fileio.write_atomic(path, TEMPLATE.encode("utf-8"))
    return path


def _format(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    # TOML basic strings accept JSON's escapes.
    return str(value) if isinstance(value, int) else json.dumps(value, ensure_ascii=False)


def with_value(text: str, section: str, key: str, value) -> str:
    """TOML *text* with one key set; every other line is left as it is."""
    entry = f"{key} = {_format(value)}"
    lines = text.splitlines()
    header = re.compile(rf"^\s*\[\s*{re.escape(section)}\s*\]\s*(#.*)?$")
    start = next((i for i, line in enumerate(lines) if header.match(line)), None)
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [f"[{section}]", entry]
        return "\n".join(lines) + "\n"
    end = next((i for i in range(start + 1, len(lines))
                if re.match(r"^\s*\[", lines[i])), len(lines))
    active = re.compile(rf"^\s*{re.escape(key)}\s*=")
    commented = re.compile(rf"^\s*#\s*{re.escape(key)}\s*=")
    for pattern in (active, commented):
        for i in range(start + 1, end):
            if pattern.match(lines[i]):
                lines[i] = entry
                return "\n".join(lines) + "\n"
    lines.insert(start + 1, entry)
    return "\n".join(lines) + "\n"


def set_value(section: str, key: str, value) -> bool:
    """Persist one preference. False (and no change) if the file is broken."""
    if load().errors and not load().raw:
        logger.warning("not changing settings.toml: it cannot be parsed")
        return False
    path = settings_path()
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        text = TEMPLATE
    except (OSError, UnicodeDecodeError):
        logger.warning("cannot read %s", path, exc_info=True)
        return False
    updated = with_value(text, section, key, value)
    if tomllib is not None:
        try:
            if tomllib.loads(updated)[section][key] != value:
                raise ValueError("value did not take effect")
        except (tomllib.TOMLDecodeError, KeyError, ValueError):
            logger.warning("could not set %s.%s in settings.toml", section, key, exc_info=True)
            return False
    try:
        fileio.write_atomic(path, updated.encode("utf-8"))
    except OSError:
        logger.warning("cannot write %s", path, exc_info=True)
        return False
    return True


__all__ = [
    "DEFAULTS", "DEFAULT_THEME", "Settings", "current", "ensure_file", "load",
    "set_value", "settings_path", "with_value",
]
