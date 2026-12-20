"""`cruise search|watch|journey list|show|edit|rm|pause|resume` and `cruise rename`.

The same six commands are registered on each kind's command group by `register`.
"""

import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from rich.console import Console
from rich.table import Table

from cruise import saved
from cruise.queries import QueryError, read_entries
from cruise.repository import Repository
from cruise.store import db_path, queries_path

if TYPE_CHECKING:
    from cruise.cli import Deps

_NAME = Annotated[str, typer.Argument(help="The saved query's name.")]


def _fail(console: Console, message: str) -> typer.Exit:
    console.print(message, markup=False)
    return typer.Exit(1)


def _entries(deps: "Deps", kind: str, console: Console) -> dict[str, object]:
    try:
        return read_entries(queries_path(deps.store), kind)
    except QueryError as err:
        raise _fail(console, f"queries.toml: {err}") from err


def _need(deps: "Deps", kind: str, name: str, console: Console) -> None:
    if name not in _entries(deps, kind, console):
        raise _fail(console, f"No such {kind}: {name}")


def _write(path: Path, text: str) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _summary(fields: object) -> str:
    if not isinstance(fields, dict):
        return ""
    parts = [
        f"{k}={v}"
        for k, v in fields.items()
        if not isinstance(v, dict) and k != saved.PAUSED
    ]
    parts += [
        f"{k}: "
        + (
            " ".join(f"{a}={b}" for a, b in v.items())
            if k == "sailing"
            else ", ".join(v)
        )
        for k, v in fields.items()
        if isinstance(v, dict)
    ]
    return "  ".join(parts)


def _plural(kind: str) -> str:
    return f"{kind}es" if kind.endswith("ch") else f"{kind}s"


def _list(ctx: typer.Context, kind: str) -> None:
    deps: Deps = ctx.obj
    console = Console()
    entries = _entries(deps, kind, console)
    if not entries:
        console.print(f"No {_plural(kind)} saved.", markup=False)
        return
    table = Table(title=_plural(kind).capitalize())
    for column in ("Name", "State", "Settings"):
        table.add_column(column)
    for name, fields in entries.items():
        paused = isinstance(fields, dict) and fields.get(saved.PAUSED) is True
        table.add_row(name, "paused" if paused else "", _summary(fields))
    console.print(table)


def _show(ctx: typer.Context, kind: str, name: str) -> None:
    deps: Deps = ctx.obj
    console = Console()
    _need(deps, kind, name, console)
    text = saved.entry_text((queries_path(deps.store)).read_text(), kind, name)
    console.print(text or "", markup=False, end="")


def _rm(ctx: typer.Context, kind: str, name: str) -> None:
    deps: Deps = ctx.obj
    console = Console()
    _need(deps, kind, name, console)
    path = queries_path(deps.store)
    try:
        _write(path, saved.remove_entry(path.read_text(), kind, name))
    except QueryError as err:
        raise _fail(console, str(err)) from err
    console.print(
        f"Removed {kind}.{name}. Its history stays in the store; "
        "adding the name again picks it back up.",
        markup=False,
    )


def _pause(ctx: typer.Context, kind: str, name: str, *, paused: bool) -> None:
    deps: Deps = ctx.obj
    console = Console()
    _need(deps, kind, name, console)
    path = queries_path(deps.store)
    try:
        _write(path, saved.set_paused(path.read_text(), kind, name, paused=paused))
    except QueryError as err:
        raise _fail(console, str(err)) from err
    if paused:
        console.print(f"Paused {kind}.{name}.", markup=False)
        return
    if kind == "watch":  # a fresh start: baselines only, thresholds still fire
        repo = Repository(db_path(deps.store))
        try:
            repo.reset_watch(name)
        finally:
            repo.close()
    console.print(f"Resumed {kind}.{name}.", markup=False)


def _edit(ctx: typer.Context, kind: str, name: str) -> None:
    deps: Deps = ctx.obj
    console = Console()
    _need(deps, kind, name, console)
    path = queries_path(deps.store)
    original = saved.entry_text(path.read_text(), kind, name) or ""
    with tempfile.TemporaryDirectory() as folder:
        scratch = Path(folder) / f"{kind}-{name}.toml"
        scratch.write_text(original, encoding="utf-8")
        failed: str | None = None
        while True:
            if deps.editor(scratch) != 0:
                raise _fail(console, "The editor failed; queries.toml is unchanged.")
            text = scratch.read_text(encoding="utf-8")
            if text == failed:
                raise _fail(console, "Not fixed; queries.toml is unchanged.")
            try:
                saved.validate_entry(text, kind, name)
                break
            except QueryError as err:
                console.print(
                    f"{kind}.{name}: {err}; opening the editor again.", markup=False
                )
                failed = text
    _write(path, saved.replace_entry(path.read_text(), kind, name, text))
    console.print(f"Saved {kind}.{name}.", markup=False)


def register(group: typer.Typer, kind: str) -> None:
    """Add list, show, edit, rm, pause and resume for one kind to its command group."""

    @group.command("list")
    def list_(ctx: typer.Context) -> None:
        """List the saved entries and which are paused."""
        _list(ctx, kind)

    @group.command("show")
    def show(ctx: typer.Context, name: _NAME) -> None:
        """Print one entry as it is written in queries.toml."""
        _show(ctx, kind, name)

    @group.command("edit")
    def edit(ctx: typer.Context, name: _NAME) -> None:
        """Open one entry in $EDITOR; reopens until it is valid."""
        _edit(ctx, kind, name)

    @group.command("rm")
    def rm(ctx: typer.Context, name: _NAME) -> None:
        """Delete the entry; its history stays in the store."""
        _rm(ctx, kind, name)

    @group.command("pause")
    def pause(ctx: typer.Context, name: _NAME) -> None:
        """Make `look` skip it (naming it still runs it once)."""
        _pause(ctx, kind, name, paused=True)

    @group.command("resume")
    def resume(ctx: typer.Context, name: _NAME) -> None:
        """Run it in every look again, starting fresh (baselines only)."""
        _pause(ctx, kind, name, paused=False)


def rename(
    ctx: typer.Context,
    old: Annotated[str, typer.Argument(help="Current name.")],
    new: Annotated[str, typer.Argument(help="New name.")],
) -> None:
    """Rename a saved query in queries.toml and in the store's history."""
    deps: Deps = ctx.obj
    console = Console()
    path = queries_path(deps.store)
    try:
        kind = saved.kind_of(path, old)
        taken = saved.kind_of(path, new)
    except QueryError as err:
        raise _fail(console, f"queries.toml: {err}") from err
    if kind is None:
        raise _fail(console, f"No saved query called {old}")
    if taken is not None:
        raise _fail(console, f"{taken}.{new} already exists")
    repo = Repository(db_path(deps.store))
    try:
        if repo.has_history(new):
            raise _fail(console, f"The store already holds history under {new}")
        try:
            _write(path, saved.rename_entry(path.read_text(), kind, old, new))
        except QueryError as err:
            raise _fail(console, str(err)) from err
        repo.rename_query(old, new)
    finally:
        repo.close()
    console.print(f"Renamed {kind}.{old} to {new}.", markup=False)
