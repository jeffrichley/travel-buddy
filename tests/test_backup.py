"""The store is copied before a format upgrade, and a newer store is refused."""

import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from cruise import repository
from cruise.backup import BackupError, StoreTooNew
from cruise.repository import Repository

NOW = datetime(2026, 12, 19, 15, 30, 5)


def _store_at(path: Path, version: int) -> None:
    old = sqlite3.connect(path)
    for number, script in enumerate(repository._MIGRATIONS[:version], start=1):  # noqa: SLF001
        old.executescript(script)
        old.execute(f"PRAGMA user_version = {number}")
    old.commit()
    old.close()


def _backups(store: Path) -> list[Path]:
    return sorted((store / "backups").glob("*")) if (store / "backups").is_dir() else []


def _open(path: Path, said: list[str] | None = None, now=lambda: NOW) -> Repository:
    return Repository(path, say=(said if said is not None else []).append, now=now)


def test_an_old_store_is_copied_before_it_is_migrated(tmp_path):
    _store_at(tmp_path / "cruise.db", 10)
    said: list[str] = []
    _open(tmp_path / "cruise.db", said).close()
    [backup] = _backups(tmp_path)
    assert backup.name == "cruise-v10-20261219-153005.db"
    copy = sqlite3.connect(backup)
    assert copy.execute("PRAGMA user_version").fetchone()[0] == 10
    copy.close()
    assert len(said) == 1
    assert backup.name in said[0]


def test_a_new_or_current_store_is_not_backed_up(tmp_path):
    _open(tmp_path / "cruise.db").close()  # new
    _open(tmp_path / "cruise.db").close()  # now current
    _store_at(tmp_path / "empty.db", 0)
    _open(tmp_path / "empty.db").close()
    assert _backups(tmp_path) == []


def test_a_failed_backup_leaves_the_store_unmigrated(tmp_path):
    _store_at(tmp_path / "cruise.db", 10)
    (tmp_path / "backups").write_text("a file where the folder should be")
    with pytest.raises(BackupError, match="not changed"):
        _open(tmp_path / "cruise.db")
    check = sqlite3.connect(tmp_path / "cruise.db")
    assert check.execute("PRAGMA user_version").fetchone()[0] == 10
    check.close()


def test_pruning_keeps_the_newest_three_and_spares_other_files(tmp_path):
    _store_at(tmp_path / "cruise.db", 10)
    folder = tmp_path / "backups"
    folder.mkdir()
    for day in (1, 2, 3, 4):
        (folder / f"cruise-v9-2026121{day}-100000.db").write_bytes(b"x")
    (folder / "mine.db").write_bytes(b"x")
    (folder / "cruise-v9-notes.db").write_bytes(b"x")
    _open(tmp_path / "cruise.db").close()
    assert sorted(p.name for p in folder.iterdir()) == [
        "cruise-v10-20261219-153005.db",
        "cruise-v9-20261213-100000.db",
        "cruise-v9-20261214-100000.db",
        "cruise-v9-notes.db",
        "mine.db",
    ]


def test_a_newer_store_is_refused_and_left_unchanged(tmp_path):
    path = tmp_path / "cruise.db"
    _store_at(path, len(repository._MIGRATIONS))  # noqa: SLF001
    future = sqlite3.connect(path)
    future.execute(f"PRAGMA user_version = {len(repository._MIGRATIONS) + 1}")  # noqa: SLF001
    future.close()
    before = path.read_bytes()
    with pytest.raises(StoreTooNew):
        _open(path)
    assert path.read_bytes() == before
    assert _backups(tmp_path) == []


def test_the_command_refuses_a_newer_store_in_one_line(cli, tmp_path):
    from cruise.cli import Deps, app
    from helpers import FakeBrowser

    path = tmp_path / "cruise.db"
    _store_at(path, 1)
    future = sqlite3.connect(path)
    future.execute("PRAGMA user_version = 999")
    future.close()
    deps = Deps(tmp_path, FakeBrowser({}), lambda _: None)  # type: ignore[arg-type,return-value]
    result = cli.invoke(app, ["check"], obj=deps)
    assert result.exit_code == 1
    assert "newer cruise" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output


def test_a_command_says_where_the_backup_went(cli, tmp_path):
    from cruise.cli import Deps, app
    from helpers import FakeBrowser

    _store_at(tmp_path / "cruise.db", 10)
    deps = Deps(tmp_path, FakeBrowser({}), lambda _: None)  # type: ignore[arg-type,return-value]
    result = cli.invoke(app, ["check"], obj=deps)
    assert len(_backups(tmp_path)) == 1
    assert "backups" in result.output


@pytest.mark.parametrize("args", [["--help"], ["look", "--help"], ["check", "--help"]])
def test_help_never_opens_the_store(cli, tmp_path, args):
    from cruise.cli import Deps, app
    from helpers import FakeBrowser

    _store_at(tmp_path / "cruise.db", 10)
    before = (tmp_path / "cruise.db").read_bytes()
    deps = Deps(tmp_path, FakeBrowser({}), lambda _: None)  # type: ignore[arg-type,return-value]
    result = cli.invoke(app, args, obj=deps)
    assert result.exit_code == 0
    assert (tmp_path / "cruise.db").read_bytes() == before
    assert _backups(tmp_path) == []
