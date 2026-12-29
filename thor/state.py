# -*- coding: utf-8 -*-
"""Window + panel state persistence between runs (TOML)."""

from __future__ import annotations

import json
import logging
import os

try:
    import tomllib
except ImportError:  # Python 3.10: no stdlib tomllib
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]

from . import fileio, xdg

logger = logging.getLogger(__name__)

DEFAULT_STATE = {
    "side_panel_visible": True,
    "bottom_panel_visible": False,
    "side_panel_size": 260,
    "bottom_panel_size": 200,
    "side_panel_active_page": 0,
    "bottom_panel_active_page": 0,
    "window_x": None,
    "window_y": None,
    "window_width": 1280,
    "window_height": 800,
    "window_maximized": False,
    "editor_font": "",
    "terminal_font": "",
    "panel_font": "",
    "word_wrap": False,
}

#: Preferences belong in settings.toml (``thor.settings``). The font and
#: word-wrap keys above and any sections (``[csharp]``, ``[features]``) were
#: written by older versions; they are kept and read as fallbacks.


def _legacy_path() -> str:
    try:
        base = xdg.config_home()
    except Exception:
        base = os.path.expanduser("~/.config")
    return os.path.join(base, "thor", "panel_state.json")


def _coerce(state: dict, saved: dict) -> dict:
    for k, default_val in DEFAULT_STATE.items():
        if k not in saved:
            continue
        val = saved[k]
        if isinstance(default_val, bool):
            # ponytail: strict bool check first — bool is an int subclass
            state[k] = bool(val) if isinstance(val, (bool, int)) else state[k]
        elif isinstance(default_val, int):
            if isinstance(val, bool):
                continue
            if isinstance(val, float) and not val.is_integer():
                continue
            try:
                state[k] = int(val)
            except (TypeError, ValueError):
                pass
        elif default_val is None:
            if val is None:
                state[k] = None
            elif isinstance(val, bool):
                pass  # no bool<->None mixing; keep default
            else:
                try:
                    state[k] = int(val)
                except (TypeError, ValueError):
                    state[k] = None
        else:
            state[k] = val
    return state


def _encode(state: dict, sections: dict | None = None) -> str:
    """Flat TOML for the state dict + one table per config section.

    None values are omitted (no TOML null). The hand-rolled fallback
    parser ignores tables entirely (callers then get section defaults),
    while a real TOML parser reads them back.
    """
    lines = []
    for k, default_val in DEFAULT_STATE.items():
        val = state.get(k, default_val)
        if val is None:
            continue
        if isinstance(val, bool):
            lines.append(f"{k} = {'true' if val else 'false'}")
        elif isinstance(val, int):
            lines.append(f"{k} = {val}")
        elif isinstance(val, str):
            lines.append(f"{k} = {json.dumps(val)}")
        else:
            logger.debug("state encode: skipping non-scalar %r", k)
    for name, values in (sections or {}).items():
        if not isinstance(values, dict) or not values:
            continue
        lines.append("")
        lines.append(f"[{name}]")
        for k, val in values.items():
            if isinstance(val, bool):
                lines.append(f"{k} = {'true' if val else 'false'}")
            elif isinstance(val, int):
                lines.append(f"{k} = {val}")
            elif isinstance(val, str):
                lines.append(f"{k} = {json.dumps(val)}")
            else:
                logger.debug("state encode: skipping non-scalar %s.%s", name, k)
    return "\n".join(lines) + "\n"

def _fallback_parse(data: bytes) -> dict:
    """Minimal flat `key = value` parser for our schema (no TOML lib)."""
    saved: dict = {}
    try:
        text = data.decode("utf-8", errors="replace")
    except Exception:
        return saved
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip()
        if k not in DEFAULT_STATE or not v:
            continue
        if v == "true":
            saved[k] = True
        elif v == "false":
            saved[k] = False
        elif v.startswith('"'):
            try:
                saved[k] = json.loads(v)
            except ValueError:
                continue
        else:
            try:
                saved[k] = int(v, 10)
            except ValueError:
                continue
    return saved


def _toml_loads(data: bytes) -> dict:
    if tomllib is not None:
        try:
            import io

            saved = tomllib.load(io.BytesIO(data))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError):
            logger.warning("state.toml is not valid TOML; using defaults", exc_info=True)
            return {}
        return saved if isinstance(saved, dict) else {}
    return _fallback_parse(data)


def load_state(path: str | None = None) -> dict:
    """Load saved window/panel state from XDG config, falling back to defaults."""
    state = dict(DEFAULT_STATE)
    state_path = path or xdg.state_path()
    try:
        try:
            with open(state_path, "rb") as f:
                data = f.read()
        except OSError:
            data = None
        if data is not None:
            saved = _toml_loads(data)
            if saved:
                return _coerce(state, saved)
            return state
        elif path is None:
            # One-time migration from the legacy JSON file.
            legacy = _legacy_path()
            if os.path.isfile(legacy):
                try:
                    with open(legacy, "r", encoding="utf-8") as f:
                        saved = json.load(f)
                    if isinstance(saved, dict):
                        state = _coerce(state, saved)
                except Exception as e:
                    logger.debug("legacy state migration failed: %r", e, exc_info=True)
    except Exception as e:
        logger.debug("load_state failed: %r", e, exc_info=True)
    return state


def load_sections(path: str | None = None) -> dict[str, dict]:
    """Load config sections (``[features]``, ``[csharp]``, ...) from state.toml.

    Returns only dict-valued top-level entries; callers merge their own
    defaults. Without a real TOML parser (Python 3.10 without tomli) the
    flat fallback cannot read tables, so an empty dict is returned.
    """
    state_path = path or xdg.state_path()
    try:
        with open(state_path, "rb") as f:
            data = f.read()
        saved = _toml_loads(data)
        return {k: v for k, v in saved.items() if isinstance(v, dict)}
    except OSError:
        return {}
    except Exception as e:
        logger.debug("load_sections failed: %r", e, exc_info=True)
        return {}


def save_state(state: dict, path: str | None = None, sections: dict | None = None) -> None:
    """Save window/panel state (+ optional config sections) atomically.

    When ``sections`` is None, sections already in the file are preserved.
    """
    state_path = path or xdg.state_path()
    try:
        if sections is None:
            sections = load_sections(state_path)
        os.makedirs(os.path.dirname(state_path) or ".", exist_ok=True)
        fileio.write_atomic(
            state_path, _encode({**DEFAULT_STATE, **state}, sections).encode("utf-8"))
    except OSError:
        logger.warning("cannot save %s", state_path, exc_info=True)
