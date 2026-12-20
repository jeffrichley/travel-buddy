"""Where the store lives: the platformdirs user data dir, or `CRUISE_HOME`."""

from collections.abc import Mapping
from pathlib import Path

import platformdirs

HOME_VAR = "CRUISE_HOME"


def store_dir(env: Mapping[str, str]) -> Path:
    """Resolve the store directory, without creating it.

    Args:
        env: The environment to read `CRUISE_HOME` from.

    Returns:
        `CRUISE_HOME` when set and non-empty, else the user data dir for `cruise`.
    """
    override = env.get(HOME_VAR)
    if override:
        return Path(override)
    return Path(platformdirs.user_data_dir("cruise"))


def queries_path(store: Path) -> Path:
    """The hand-edited `queries.toml` (Searches, Watches, Journeys)."""
    return store / "queries.toml"


def cookies_path(store: Path) -> Path:
    """The saved session cookies."""
    return store / "cookies.json"


def db_path(store: Path) -> Path:
    """The SQLite database."""
    return store / "cruise.db"


def config_path(store: Path) -> Path:
    """The hand-edited `config.toml`."""
    return store / "config.toml"
