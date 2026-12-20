"""Saved queries as text: remove, pause, rename and edit entries of `queries.toml`.

The hand-written comments and layout are kept.

An entry is every `[KIND.NAME]` and `[KIND.NAME.sub]` table of the file. Edits work on
the file's lines and are checked afterwards by re-reading the result; a layout this
module cannot edit (say `search.NAME.field = 1` dotted keys) raises `QueryError` and
leaves the file alone, so `cruise ... edit` is the way out.
"""

import os
import re
import shlex
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

from cruise.queries import QueryError, build_search, read_entries
from cruise.saved_journeys import build_journey
from cruise.tomlvals import key
from cruise.watches import build_watch

KINDS = ("search", "watch", "journey")
PAUSED = "paused"
_CANNOT = (
    "{kind}.{name}: queries.toml has a layout the tool cannot edit; "
    "use `cruise {kind} edit {name}`"
)
_PAUSED_LINE = re.compile(r"\s*paused\s*=")


@dataclass(frozen=True)
class _Section:
    path: tuple[str, ...]  # () before the first header
    lines: list[str]


def _header_path(line: str) -> tuple[str, ...] | None:
    stripped = line.strip()
    if not stripped.startswith("[") or stripped.startswith("[["):
        return None
    try:
        data = tomllib.loads(stripped + "\n")
    except tomllib.TOMLDecodeError:
        return None
    path: list[str] = []
    while data:
        (key, data), *_ = data.items()
        path.append(key)
        if not isinstance(data, dict):
            return None
    return tuple(path)


def _sections(text: str) -> list[_Section]:
    sections = [_Section((), [])]
    for line in text.splitlines(keepends=True):
        path = _header_path(line)
        if path is not None:
            sections.append(_Section(path, []))
        sections[-1].lines.append(line)
    return sections


def _header(path: tuple[str, ...]) -> str:
    return "[" + ".".join(key(k) for k in path) + "]\n"


def _owns(section: _Section, kind: str, name: str) -> bool:
    return section.path[:2] == (kind, name)


def _join(sections: list[_Section]) -> str:
    return "".join("".join(s.lines) for s in sections)


def _check_edited(before: str, after: str, kind: str, name: str, *, gone: bool) -> None:
    """Re-read `after`: the other entries are untouched and `name` is gone or present."""

    def others(text: str) -> object:
        data = tomllib.loads(text)
        kept = {
            k: {n: v for n, v in t.items() if (k, n) != (kind, name)}
            if isinstance(t, dict)
            else t
            for k, t in data.items()
        }
        return {k: t for k, t in kept.items() if t != {}}

    try:
        ok = others(before) == others(after) and (
            (name not in read_entries_text(after, kind)) == gone
        )
    except (tomllib.TOMLDecodeError, QueryError):
        ok = False
    if not ok:
        raise QueryError(
            f"{kind}.{name}: queries.toml has a layout the tool cannot edit; "
            f"use `cruise {kind} edit {name}`"
        )


def read_entries_text(text: str, kind: str) -> dict[str, object]:
    """The raw `[KIND.NAME]` tables of toml text."""
    table = tomllib.loads(text).get(kind, {})
    if not isinstance(table, dict):
        raise QueryError(f"{kind}: must hold named tables, like [{kind}.NAME]")
    return table


def kind_of(path: Path, name: str) -> str | None:
    """The kind of the entry called `name`, or None."""
    return next((k for k in KINDS if name in read_entries(path, k)), None)


def entry_text(text: str, kind: str, name: str) -> str | None:
    """The file's own lines for one entry (all its tables), or None if absent."""
    owned = [s for s in _sections(text) if _owns(s, kind, name)]
    return (
        "".join("".join(s.lines) for s in owned).strip("\n") + "\n" if owned else None
    )


def remove_entry(text: str, kind: str, name: str) -> str:
    """The file text without the entry."""
    kept = [s for s in _sections(text) if not _owns(s, kind, name)]
    out = _join(kept)
    _check_edited(text, out, kind, name, gone=True)
    return out


def set_paused(text: str, kind: str, name: str, *, paused: bool) -> str:
    """The file text with the entry's `paused = true` set or cleared."""
    sections = _sections(text)
    main = next((s for s in sections if s.path == (kind, name)), None)
    if main is None:
        first = next((i for i, s in enumerate(sections) if _owns(s, kind, name)), None)
        if first is None:
            raise QueryError(_CANNOT.format(kind=kind, name=name))
        main = _Section((kind, name), [_header((kind, name))])
        sections.insert(first, main)
    main.lines[:] = [ln for ln in main.lines if not _PAUSED_LINE.match(ln)]
    if paused:
        main.lines.insert(1, "paused = true\n")
    out = _join(sections)
    try:
        now = read_entries_text(out, kind).get(name)
    except tomllib.TOMLDecodeError as err:
        raise QueryError(f"{kind}.{name}: cannot edit this layout: {err}") from err
    if not isinstance(now, dict) or (now.get(PAUSED) is True) != paused:
        raise QueryError(
            f"{kind}.{name}: queries.toml has a layout the tool cannot edit; "
            f"use `cruise {kind} edit {name}`"
        )
    return out


def rename_entry(text: str, kind: str, old: str, new: str) -> str:
    """The file text with the entry's table headers renamed."""
    sections = _sections(text)
    for s in sections:
        if _owns(s, kind, old):
            path = (kind, new, *s.path[2:])
            s.lines[0] = _header(path)
    out = _join(sections)
    try:
        moved = read_entries_text(out, kind).get(new) == read_entries_text(
            text, kind
        ).get(old)
    except tomllib.TOMLDecodeError:
        moved = False
    if not moved or old in read_entries_text(out, kind):
        raise QueryError(
            f"{kind}.{old}: queries.toml has a layout the tool cannot edit; "
            f"use `cruise {kind} edit {old}`"
        )
    return out


def replace_entry(text: str, kind: str, name: str, new_entry: str) -> str:
    """The file text with the entry's tables swapped for `new_entry`'s text."""
    sections = _sections(text)
    first = next((i for i, s in enumerate(sections) if _owns(s, kind, name)), None)
    if first is None:
        raise QueryError(f"{kind}.{name}: no such entry")
    kept = [s for s in sections if not _owns(s, kind, name)]
    at = sum(1 for s in sections[:first] if not _owns(s, kind, name))
    kept.insert(at, _Section((kind, name), [new_entry.rstrip("\n") + "\n\n"]))
    return _join(kept)


def validate_entry(text: str, kind: str, name: str) -> None:
    """Check that `text` holds exactly the entry `KIND.NAME` and that it is valid.

    Raises:
        QueryError: Says what is wrong.
    """
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        raise QueryError(f"not valid toml: {err}") from err
    table = data.get(kind)
    if set(data) != {kind} or not isinstance(table, dict) or set(table) != {name}:
        raise QueryError(
            f"the text must hold only [{kind}.{name}] (use `cruise rename` to rename)"
        )
    check_entry(kind, name, table[name])


def _check_journey(name: str, fields: object) -> None:
    build_journey(name, fields)


def check_entry(kind: str, name: str, fields: object) -> None:
    """Build one raw entry the way `look` would; QueryError names `kind.name`."""
    if kind == "search":
        build_search(name, fields)
    elif kind == "watch":
        build_watch(name, fields, set())
    else:
        _check_journey(name, fields)


def problems(path: Path) -> list[str]:
    """Problems in the `[journey.*]` entries (the others have their own checks)."""
    try:
        entries = read_entries(path, "journey")
    except QueryError as err:
        return [] if "journey" not in str(err) else [str(err)]
    found: list[str] = []
    for name, fields in entries.items():
        try:
            _check_journey(name, fields)
        except QueryError as err:
            found.append(str(err))
    return found


def paused_names(path: Path, kind: str) -> list[str]:
    """Names of the entries of `kind` marked `paused = true`."""
    return [
        n
        for n, f in read_entries(path, kind).items()
        if isinstance(f, dict) and f.get(PAUSED) is True
    ]


def run_editor(path: Path) -> int:
    """Open `path` in `$EDITOR` (vi when unset) and wait; the editor's exit code."""
    command = shlex.split(os.environ.get("EDITOR") or "vi")
    return subprocess.run([*command, str(path)], check=False).returncode
