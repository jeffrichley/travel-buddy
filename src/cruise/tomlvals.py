"""Small helpers for the values `queries.toml` and `ports.toml` hold, read and written.

One place for what several readers and writers share: TOML number types (a `bool` is
not a number here), quoting of keys and strings, and the strict `YYYY-MM-DD` day.
"""

import re
from datetime import date
from typing import TypeGuard

_BARE = re.compile(r"[A-Za-z0-9_-]+")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def is_int(value: object) -> TypeGuard[int]:
    """Whether `value` is a whole number (TOML's `true` is not)."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value: object) -> TypeGuard[int | float]:
    """Whether `value` is a whole or decimal number (TOML's `true` is not)."""
    return isinstance(value, int | float) and not isinstance(value, bool)


def quote(text: str) -> str:
    """`text` as a TOML basic string."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def key(name: str) -> str:
    """`name` as a TOML key: bare when it can be, else quoted."""
    return name if _BARE.fullmatch(name) else quote(name)


def parse_day(text: str) -> date:
    """A strict `YYYY-MM-DD` day.

    Raises:
        ValueError: The text is not a real day in that form.
    """
    if not _DAY.fullmatch(text):
        raise ValueError(f"{text!r} is not YYYY-MM-DD")
    return date.fromisoformat(text)
