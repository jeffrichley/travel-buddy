"""`config.toml` in the store dir: the user's own settings."""

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cruise.tomlvals import is_int, is_number


def _setting(path: Path, key: str) -> str | None:
    if not path.exists():
        return None
    value = tomllib.loads(path.read_text()).get(key)
    return str(value) if value else None


def member_zip(path: Path) -> str | None:
    """Read the member zip from `config.toml`.

    Args:
        path: The config file; it may not exist.

    Returns:
        The `member_zip` value, or None when the file or the key is missing.
    """
    return _setting(path, "member_zip")


def member_email(path: Path) -> str | None:
    """Read the member login email from `config.toml`.

    Args:
        path: The config file; it may not exist.

    Returns:
        The `member_email` value, or None when the file or the key is missing.
    """
    return _setting(path, "member_email")


@dataclass(frozen=True)
class Politeness:
    """How gently to fetch.

    Attributes:
        interval: Seconds between one fetch and the next.
        pause_every: Pause after this many fetches.
        pause_seconds: How long each pause lasts.
        max_pages: A run stops after this many fetches.
    """

    interval: float = 3.0
    pause_every: int = 50
    pause_seconds: float = 30.0
    max_pages: int = 1000


_FIELDS = {
    "fetch_interval_seconds": ("interval", is_number),
    "pause_every_pages": ("pause_every", is_int),
    "pause_seconds": ("pause_seconds", is_number),
    "max_pages": ("max_pages", is_int),
}


def _settings(path: Path) -> dict[str, tuple[str, bool, bool, Any]]:
    """Each politeness key set in `config.toml`: (field, whole kind, valid, value)."""
    if not path.exists():
        return {}
    data = tomllib.loads(path.read_text())
    return {
        key: (name, check is is_int, check(data[key]) and data[key] > 0, data[key])
        for key, (name, check) in _FIELDS.items()
        if key in data
    }


def politeness_problems(path: Path) -> list[str]:
    """What is wrong with the politeness settings in `config.toml`, one line each.

    Args:
        path: The config file; it may not exist.

    Returns:
        A line per setting that is not a positive number (whole where it counts pages).
    """
    return [
        f"config.toml: {key} must be a positive {'whole ' if whole else ''}number"
        for key, (_, whole, valid, _) in _settings(path).items()
        if not valid
    ]


def politeness(path: Path) -> Politeness:
    """Read the politeness settings from `config.toml`; bad or missing ones keep defaults.

    Args:
        path: The config file; it may not exist.

    Returns:
        The settings; `cruise check` is what reports a bad value.
    """
    return Politeness(
        **{name: value for name, _, valid, value in _settings(path).values() if valid}
    )
