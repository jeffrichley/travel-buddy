"""The session cookie file: six cookies earned in the browser, mode 600."""

import json
import os
from collections.abc import Mapping
from pathlib import Path

COOKIE_NAMES = ("CFID", "CFTOKEN", "VTG_COOKIE", "VTG", "VTGID", "TSPD_101")
_FILE_MODE = 0o600


def save_cookies(path: Path, cookies: Mapping[str, str]) -> None:
    """Write the session cookies to `path` with mode 600.

    Args:
        path: The cookie file; its folder is created.
        cookies: Cookie name to value. Extra names are dropped.

    Raises:
        ValueError: A session cookie is missing; nothing is written.
    """
    missing = [name for name in COOKIE_NAMES if name not in cookies]
    if missing:
        msg = f"missing session cookies: {', '.join(missing)}"
        raise ValueError(msg)
    kept = {name: cookies[name] for name in COOKIE_NAMES}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _FILE_MODE)
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(kept, indent=2))
    path.chmod(_FILE_MODE)  # O_CREAT's mode does not apply to an existing file


def load_cookies(path: Path) -> dict[str, str] | None:
    """Read the saved cookies.

    Args:
        path: The cookie file.

    Returns:
        Cookie name to value, or None when there is no file.
    """
    if not path.exists():
        return None
    loaded: dict[str, str] = json.loads(path.read_text())
    return loaded
