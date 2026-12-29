# -*- coding: utf-8 -*-
"""EditorConfig support (https://editorconfig.org), GTK-free."""

from __future__ import annotations

import logging
import os
import re

logger = logging.getLogger(__name__)

FILENAME = ".editorconfig"
_NUM_RANGE = re.compile(r"^([+-]?\d+)\.\.([+-]?\d+)$")


def _split_alternatives(body: str) -> list[str]:
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(body):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(body[start:i])
            start = i + 1
    parts.append(body[start:])
    return parts


def _closing_brace(glob: str, start: int) -> int:
    depth = 0
    for i in range(start, len(glob)):
        if glob[i] == "\\":
            continue
        if glob[i] == "{":
            depth += 1
        elif glob[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _translate(glob: str) -> str:
    out, i = [], 0
    while i < len(glob):
        ch = glob[i]
        if ch == "\\" and i + 1 < len(glob):
            out.append(re.escape(glob[i + 1]))
            i += 2
            continue
        if ch == "*":
            if glob.startswith("/**/", i - 1) and i > 0:
                out[-1] = "(?:/|/.*/)"
                i += 3
                continue
            if glob.startswith("**", i):
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        elif ch == "[":
            end = glob.find("]", i + 1)
            if end == -1 or "/" in glob[i:end]:
                out.append(re.escape(ch))
            else:
                body = glob[i + 1:end].replace("\\", "\\\\")
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"[{body}]")
                i = end
        elif ch == "{":
            end = _closing_brace(glob, i)
            body = glob[i + 1:end] if end != -1 else ""
            number = _NUM_RANGE.match(body)
            alternatives = _split_alternatives(body)
            if end == -1:
                out.append(re.escape(ch))
            elif number:
                low, high = sorted((int(number[1]), int(number[2])))
                # Bounded so a hostile {1..999999999} can't build a huge regex.
                if high - low <= 1000:
                    out.append("(?:" + "|".join(str(n) for n in range(low, high + 1)) + ")")
                else:
                    out.append(r"[+-]?\d+")
                i = end
            elif len(alternatives) > 1:
                out.append("(?:" + "|".join(_translate(a) for a in alternatives) + ")")
                i = end
            else:
                out.append(r"\{" + _translate(body) + r"\}")
                i = end
        else:
            out.append(re.escape(ch))
        i += 1
    return "".join(out)


def matches(glob: str, relpath: str) -> bool:
    """True when section *glob* applies to *relpath* (relative to the file)."""
    if "/" in glob:
        pattern = _translate(glob.lstrip("/"))
    else:
        pattern = "(?:.*/)?" + _translate(glob)
    try:
        return re.fullmatch(pattern, relpath, re.DOTALL) is not None
    except re.error:
        logger.debug("bad editorconfig glob %r", glob)
        return False


def parse(text: str) -> tuple[bool, list[tuple[str, dict[str, str]]]]:
    """Return ``(is_root, [(glob, properties), ...])``."""
    root, sections, current = False, [], None
    for raw in text.lstrip("\ufeff").splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("[") and line.endswith("]"):
            current = {}
            sections.append((line[1:-1], current))
            continue
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key, value = key.strip().lower(), re.split(r"\s[#;]", value)[0].strip()
        if current is None:
            root = root or (key == "root" and value.lower() == "true")
        else:
            current[key] = value.lower()
    return root, sections


def properties_for(path: str) -> dict[str, str]:
    """Raw EditorConfig properties for a file; nearest file wins."""
    path = os.path.abspath(path)
    found, directory = [], os.path.dirname(path)
    while True:
        candidate = os.path.join(directory, FILENAME)
        try:
            with open(candidate, encoding="utf-8", errors="replace") as f:
                root, sections = parse(f.read(1 << 20))
            found.append((directory, sections))
            if root:
                break
        except FileNotFoundError:
            pass
        except OSError:
            logger.debug("cannot read %s", candidate, exc_info=True)
        parent = os.path.dirname(directory)
        if parent == directory:
            break
        directory = parent
    merged: dict[str, str] = {}
    for base, sections in reversed(found):
        rel = os.path.relpath(path, base).replace(os.sep, "/")
        for glob, props in sections:
            if matches(glob, rel):
                merged.update(props)
    return {k: v for k, v in merged.items() if v != "unset"}


def _positive(value: str | None) -> int | None:
    return int(value) if value and value.isdigit() and 0 < int(value) <= 32 else None


def editor_options(path: str) -> dict:
    """Thor editor options (see ``thor.settings``) from EditorConfig files."""
    props = properties_for(path)
    options: dict = {}
    style = props.get("indent_style")
    if style in ("tab", "space"):
        options["insert_spaces"] = style == "space"
    width = _positive(props.get("indent_size")) or _positive(props.get("tab_width"))
    if style == "tab":
        width = _positive(props.get("tab_width")) or width
    if width:
        options["tab_width"] = width
    for key, name in (("trim_trailing_whitespace",) * 2, ("insert_final_newline",) * 2):
        if props.get(key) in ("true", "false"):
            options[name] = props[key] == "true"
    if props.get("max_line_length", "").isdigit():
        options["right_margin"] = min(1000, int(props["max_line_length"]))
    newline = {"lf": "\n", "crlf": "\r\n", "cr": "\r"}.get(props.get("end_of_line", ""))
    if newline:
        options["newline"] = newline
    return options


__all__ = ["editor_options", "matches", "parse", "properties_for"]
