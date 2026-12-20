"""Copy the store aside before a format upgrade, and keep only the newest few copies."""

import re
import sqlite3
from contextlib import suppress
from datetime import datetime
from pathlib import Path

KEEP = 3
_NAME = re.compile(r"^cruise-v(\d+)-(\d{8}-\d{6})\.db$")


class StoreTooNew(Exception):  # noqa: N818  (reads as the condition it names)
    """The store was written by a newer cruise than this one."""

    def __init__(self) -> None:
        """Carry the one line the command prints."""
        super().__init__("this store was written by a newer cruise; update cruise")


class BackupError(Exception):
    """The pre-upgrade copy could not be made; the store was not changed."""


def backup_store(db: Path, version: int, now: datetime) -> Path:
    """Copy `db` (at schema `version`) to `backups/` beside it, checked readable.

    Args:
        db: The SQLite file about to be migrated.
        version: Its `user_version`, which goes in the copy's name.
        now: Local time, which goes in the copy's name.

    Returns:
        The copy's path.

    Raises:
        BackupError: The copy failed or is not readable; nothing is left behind.
    """
    folder = db.parent / "backups"
    target = folder / f"cruise-v{version}-{now:%Y%m%d-%H%M%S}.db"
    partial = folder / (target.name + ".part")
    try:
        folder.mkdir(exist_ok=True)
        source = sqlite3.connect(db)
        try:
            copy = sqlite3.connect(partial)
            try:
                source.backup(copy)
            finally:
                copy.close()
        finally:
            source.close()
        _check_readable(partial, version)
        partial.replace(target)
    except (OSError, sqlite3.Error) as error:
        with suppress(OSError):
            partial.unlink(missing_ok=True)
        raise BackupError(
            f"could not back up the store before upgrading it ({error}); "
            "the store was not changed"
        ) from error
    prune(folder)
    return target


def _check_readable(path: Path, version: int) -> None:
    check = sqlite3.connect(path)
    try:
        if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("the copy failed its integrity check")
        if check.execute("PRAGMA user_version").fetchone()[0] != version:
            raise sqlite3.DatabaseError("the copy has a different version")
    finally:
        check.close()


def prune(folder: Path) -> None:
    """Delete all but the newest `KEEP` automatic backups; other files are left alone."""
    mine = sorted(
        (m.group(2), p.name, p)
        for p in folder.iterdir()
        if (m := _NAME.match(p.name)) and p.is_file()
    )
    for _stamp, _name, path in mine[:-KEEP]:
        path.unlink()
