"""Shared field utility functions for citation template parameter manipulation.

Consolidates duplicate ``_has_field`` / ``_get_field`` / ``_remove_field`` /
``_add_field`` / ``_set_field`` implementations across multiple modules
into a single location.

All functions are bracket-aware: parameter values that contain nested
``{{templates}}`` or ``[[links]]`` (including pipes inside them) are handled
correctly, mirroring the TS ``src/lib/wikitext.ts`` parseParams semantics.
"""

from __future__ import annotations

import re
from functools import lru_cache

__all__ = [
    "parse_params",
    "has_field",
    "get_field",
    "remove_field",
    "add_field",
    "set_field",
]


def _value_end(text: str, start: int) -> int:
    """Return the index just past the parameter value starting at *start*.

    Stops at an un-nested ``|``; nested ``{{...}}`` and ``[[...]]`` are
    skipped whole (their inner pipes do not terminate the value).
    """
    depth = 0
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "{" and nxt == "{":
            depth += 1
            i += 2
        elif ch == "}" and nxt == "}":
            depth = max(0, depth - 1)
            i += 2
        elif ch == "[" and nxt == "[":
            depth += 1
            i += 2
        elif ch == "]" and nxt == "]":
            depth = max(0, depth - 1)
            i += 2
        elif ch == "|" and depth == 0:
            return i
        else:
            i += 1
    return n


def parse_params(body: str) -> dict[str, str]:
    """Parse ``|name=value`` params from a citation body, bracket-aware.

    Mirrors TS parseParams: keys are lowercased, empty values are dropped.
    """
    params: dict[str, str] = {}
    if not body:
        return params
    pos = 0
    n = len(body)
    while pos < n:
        m = re.search(r"\|\s*([^=|}]+?)\s*=\s*", body[pos:])
        if not m:
            break
        key = m.group(1).strip().lower()
        val_start = pos + m.end()
        val_end = _value_end(body, val_start)
        value = body[val_start:val_end].strip()
        if key and value:
            params[key] = value
        pos = val_end
    return params


@lru_cache(maxsize=256)
def _exists_pattern(field: str) -> re.Pattern[str]:
    return re.compile(r"\|\s*" + re.escape(field) + r"\s*=", re.IGNORECASE)


@lru_cache(maxsize=256)
def _name_pattern(field: str) -> re.Pattern[str]:
    return re.compile(r"\|\s*" + re.escape(field) + r"\s*=\s*", re.IGNORECASE)


@lru_cache(maxsize=256)
def _remove_pattern(field: str) -> re.Pattern[str]:
    return re.compile(r"\|\s*" + re.escape(field) + r"\s*=\s*", re.IGNORECASE)


def has_field(text: str, field: str) -> bool:
    """Check whether a parameter already exists in the citation body."""
    return _exists_pattern(field).search(text) is not None


def get_field(text: str, field: str) -> str | None:
    """Extract the value of a parameter from the citation body.

    Bracket-aware: nested templates/links inside the value are preserved
    whole, including any pipes they contain.
    """
    m = _name_pattern(field).search(text)
    if not m:
        return None
    value = text[m.end() : _value_end(text, m.end())].strip()
    return value or None


def remove_field(text: str, field: str, *, count: int = 1) -> str:
    """Remove a parameter and its value from the citation body.

    Bracket-aware: the removed span extends to the end of the value, so a
    value containing nested templates/links is removed whole.
    """
    m = _remove_pattern(field).search(text)
    if not m:
        return text
    end = _value_end(text, m.end())
    removed = 0
    while m and removed < count:
        text = text[: m.start()] + text[end:]
        removed += 1
        m = _remove_pattern(field).search(text)
        if m:
            end = _value_end(text, m.end())
    return text


def add_field(text: str, name: str, value: str, *, force: bool = False) -> str:
    """Append or replace a parameter in the citation body.

    When *force* is False (default), an existing parameter is kept unchanged.
    When *force* is True, the existing parameter is removed before appending.
    """
    if has_field(text, name):
        if not force:
            return text
        text = remove_field(text, name)
    return text + f" |{name}={value}"


def set_field(text: str, field: str, new_value: str) -> str:
    """Replace the entire ``|field=...`` parameter with a clean version in-place.

    Unlike *add_field* (which appends), this edits the matched parameter
    in its original position within the body. Bracket-aware.
    """
    m = _name_pattern(field).search(text)
    if not m:
        return text
    end = _value_end(text, m.end())
    return text[: m.start()] + f"| {field} = {new_value}" + text[end:]
