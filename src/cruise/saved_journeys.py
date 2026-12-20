"""Saved Journeys: `[journey.NAME]` tables of `queries.toml`.

This is the one place that reads, validates and writes a Journey entry. Fields:
`start` and optional `end`, each a Port id or name, a comma list of them, or
`country:NAME` (every Port with that country; `end` also takes `"same"`),
`from`, `to` (YYYY-MM-DD, the first-departure window), `latest_arrival`, `max_days`, `min_days`,
`min_sailings`, `max_sailings`, `budget`, `min_ashore`, `max_ashore`, `min_connect`,
`ashore_cost` (whole dollars per person per day ashore), `no_filler`, `verify_age` (days; verify fetches a Sailing whose newest price is at least that old; 0 to 2), `revisit`, `reach`, `start_reach`, `end_reach` (km), `visit` (a list of up to 8 Ports to
touch, each written like `start`), `rank` (`cost-per-night`, `cheapest`, `fastest`,
`earliest` or `longest`), `top` and `paused`. Ports are resolved when the Journey runs,
against `ports.toml`.
"""

from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from datetime import date, datetime
from pathlib import Path
from typing import get_type_hints

from cruise.journey import (
    DEFAULT_MIN_CONNECT,
    DEFAULT_RANK,
    MAX_VISIT,
    Journey,
    JourneySpec,
    objective_named,
)
from cruise.journey_find import (
    DEFAULT_END_REACH,
    DEFAULT_MAX_DAYS,
    DEFAULT_REACH,
    DEFAULT_START_REACH,
    DEFAULT_TOP,
    DEFAULT_VERIFY_AGE,
    MAX_VERIFY_AGE,
    run_journey_find,
)
from cruise.ports import Ports, merge_aliases, port_name
from cruise.queries import QueryError, read_entries
from cruise.repository import CABINS, CHEAPEST, Repository
from cruise.tomlvals import is_int, is_number, key, parse_day, quote

KIND = "journey"
_TOML_KEY = {"window_from": "from", "window_to": "to"}  # field name -> toml key


class InputError(ValueError):
    """A value the tool cannot use (a Port that does not resolve, a name taken)."""


@dataclass(frozen=True)
class SavedJourney:
    """A saved Journey search.

    Attributes:
        name: Identity in the store.
        start: Start Ports as written: an id, a name, a comma list or `country:NAME`.
        window_from: Earliest first departure.
        window_to: Latest first departure.
        end: End Ports as written (as `start`), `"same"`, or None for anywhere.
        latest_arrival: The last Sailing ends by this date.
        max_days: Most days, first departure to last arrival.
        min_days: Fewest total days.
        min_sailings: Fewest Sailings.
        max_sailings: Most Sailings.
        budget: Most total price per person.
        min_ashore: Fewest days ashore.
        max_ashore: Most days ashore.
        min_connect: Fewest days before a change of ship or Port (a Transfer); 0 allows
            same-day changes. Entries saved before it existed get the default.
        ashore_cost: Dollars per person per day ashore between Sailings, added to the
            total; 0 (the default) costs nothing.
        no_filler: Drop filler Sailings (round trips that end at or near their start
            Port) unless one is the whole Journey.
        verify_age: Verify fetches a Sailing's page only when its newest stored price is
            at least this many local calendar days old (0 always fetches).
        revisit: Whether a Port may be visited twice.
        reach: Transfer reach in km between mid-Journey Ports.
        start_reach: km from the start Port the first Sailing may leave (0 = exact).
        end_reach: km from the end Port the last Sailing may end (0 = exact).
        visit: Must-visit entries as written (each as `start`); a Journey touches every
            one, by a Sailing that starts or ends there.
        rank: The objective: `cost-per-night`, `cheapest`, `fastest`, `earliest` or `longest`.
        cabin: What Sailings are priced at: `cheapest` (the site's cheapest class, which
            can be a cabin above inside), or `inside`, `oceanview`, `balcony` or `suite`.
        top: How many Journeys to keep.
        paused: `look` skips it unless named.
    """

    name: str
    start: int | str
    window_from: date
    window_to: date
    end: int | str | None = None
    latest_arrival: date | None = None
    max_days: int | None = None
    min_days: int = 0
    min_sailings: int = 1
    max_sailings: int | None = None
    budget: int | None = None
    min_ashore: int = 0
    max_ashore: int = 7
    min_connect: int = DEFAULT_MIN_CONNECT
    ashore_cost: int = 0
    no_filler: bool = False
    verify_age: int = DEFAULT_VERIFY_AGE
    revisit: bool = True
    reach: float = DEFAULT_REACH
    start_reach: float = DEFAULT_START_REACH
    end_reach: float = DEFAULT_END_REACH
    visit: tuple[int | str, ...] = ()
    rank: str = DEFAULT_RANK
    cabin: str = CHEAPEST
    top: int = DEFAULT_TOP
    paused: bool = False


_KNOWN = {_TOML_KEY.get(f.name, f.name) for f in fields(SavedJourney)} - {"name"}
_HINTS = get_type_hints(SavedJourney)
_INTS = tuple(n for n, hint in _HINTS.items() if hint in (int, int | None))
_BOOLS = tuple(n for n, hint in _HINTS.items() if hint is bool)
_SPEC_FIELDS = tuple(
    f.name
    for f in fields(JourneySpec)
    if f.name in {g.name for g in fields(SavedJourney)}
)


def _date(name: str, table: dict[str, object], toml_key: str) -> date | None:
    value = table.get(toml_key)
    if value is None:
        return None
    try:
        if isinstance(value, str):
            return parse_day(value)
    except ValueError:
        pass
    raise QueryError(f"journey.{name}: {toml_key} must be YYYY-MM-DD")


def _port(name: str, table: dict[str, object], toml_key: str) -> int | str | None:
    value = table.get(toml_key)
    if value is None or is_int(value) or (isinstance(value, str) and value.strip()):
        return value
    raise QueryError(f"journey.{name}: {toml_key} must be a Port id or name")


def _reach(name: str, table: dict[str, object], field: str, default: float) -> float:
    reach = table.get(field, default)
    if not is_number(reach) or reach < 0:
        raise QueryError(f"journey.{name}: {field} must be a number of km, 0 or more")
    return float(reach)


def _visit(name: str, table: dict[str, object]) -> tuple[int | str, ...]:
    value = table.get("visit", [])
    if not isinstance(value, list) or not all(
        is_int(v) or (isinstance(v, str) and v.strip()) for v in value
    ):
        raise QueryError(f"journey.{name}: visit must be a list of Port ids or names")
    if len(value) > MAX_VISIT:
        raise QueryError(f"journey.{name}: visit takes at most {MAX_VISIT} entries")
    return tuple(value)


def _rank(name: str, table: dict[str, object]) -> str:
    value = table.get("rank", DEFAULT_RANK)
    try:
        if isinstance(value, str):
            return objective_named(value).name
    except ValueError as err:
        raise QueryError(f"journey.{name}: {err}") from err
    raise QueryError(f"journey.{name}: rank must be text")


def check_cabin(cabin: str, option: str = "--cabin") -> None:
    """Refuse a cabin that is not `cheapest` or a class.

    Raises:
        InputError: It is not one of `CABINS`.
    """
    if cabin not in CABINS:
        raise InputError(f"{option} must be one of {', '.join(CABINS)}")


def _cabin(name: str, table: dict[str, object]) -> str:
    value = table.get("cabin", CHEAPEST)
    if isinstance(value, str) and value in CABINS:
        return value
    raise QueryError(f"journey.{name}: cabin must be one of {', '.join(CABINS)}")


def _check_types(name: str, table: dict[str, object]) -> None:
    unknown = sorted(set(table) - _KNOWN)
    if unknown:
        raise QueryError(f"journey.{name}: unknown field {', '.join(unknown)}")
    for field in _INTS:
        if field in table and not is_int(table[field]):
            raise QueryError(f"journey.{name}: {field} must be a whole number")
    for field in _BOOLS:
        if field in table and not isinstance(table[field], bool):
            raise QueryError(f"journey.{name}: {field} must be true or false")
    for field in ("min_connect", "ashore_cost", "verify_age"):
        value = table.get(field, 0)
        if is_int(value) and value < 0:
            raise QueryError(f"journey.{name}: {field} must be 0 or more")
    age = table.get("verify_age", 0)
    if is_int(age) and age > MAX_VERIFY_AGE:
        raise QueryError(
            f"journey.{name}: verify_age must be at most {MAX_VERIFY_AGE}: the search"
            " reads nothing older"
        )


def build_journey(name: str, table: object) -> SavedJourney:
    """Build one saved Journey from its raw toml table; QueryError names it."""
    if not isinstance(table, dict):
        raise QueryError(f"journey.{name}: must be a table")
    _check_types(name, table)
    start = _port(name, table, "start")
    window_from, window_to = _date(name, table, "from"), _date(name, table, "to")
    if start is None:
        raise QueryError(f"journey.{name}: start is required")
    if window_from is None or window_to is None:
        missing = "from" if window_from is None else "to"
        raise QueryError(f"journey.{name}: {missing} is required")
    if window_from > window_to:
        raise QueryError(f"journey.{name}: from is after to")
    saved = SavedJourney(
        name,
        start,
        window_from,
        window_to,
        end=_port(name, table, "end"),
        latest_arrival=_date(name, table, "latest_arrival"),
        reach=_reach(name, table, "reach", DEFAULT_REACH),
        start_reach=_reach(name, table, "start_reach", DEFAULT_START_REACH),
        end_reach=_reach(name, table, "end_reach", DEFAULT_END_REACH),
        rank=_rank(name, table),
        cabin=_cabin(name, table),
        visit=_visit(name, table),
    )
    return replace(saved, **{f: table[f] for f in (*_INTS, *_BOOLS) if f in table})


def load_journeys(path: Path) -> list[SavedJourney]:
    """The saved Journeys of `queries.toml`, in file order (empty if no file).

    Raises:
        QueryError: An entry is malformed, naming `journey.NAME` and the reason.
    """
    return [build_journey(n, f) for n, f in read_entries(path, KIND).items()]


def resolve_port(text: str, ports: Ports | None, option: str) -> int:
    """A row port id, or a name from `ports.toml`, as the id of its Port.

    Raises:
        InputError: Nothing, or several Ports, match.
    """
    if text.isdigit():
        return merge_aliases(ports, int(text))
    if ports is None:
        raise InputError(f"{option}: {text!r} is not a port id and no ports.toml")
    wanted = text.casefold()
    exact = [p for p in ports.all() if p.name.casefold() == wanted]
    found = exact or [p for p in ports.all() if wanted in p.name.casefold()]
    merged = {merge_aliases(ports, p.id) for p in found}
    if len(merged) != 1:
        kind = "no Port" if not merged else "several Ports"
        raise InputError(f"{option}: {kind} match {text!r}")
    return merged.pop()


COUNTRY_PREFIX = "country:"


def _list_of(text: str, ports: Ports | None, option: str) -> list[int]:
    """A comma list of Ports; names may hold commas, so the longest match wins."""
    tokens = text.split(",")
    if not all(token.strip() for token in tokens):
        raise InputError(f"{option}: {text!r} has an empty entry")
    found: list[int] = []
    at = 0
    while at < len(tokens):
        for stop in range(len(tokens), at, -1):
            try:
                found.append(
                    resolve_port(",".join(tokens[at:stop]).strip(), ports, option)
                )
            except InputError:
                continue
            at = stop
            break
        else:
            resolve_port(tokens[at].strip(), ports, option)  # raises, saying what
    return list(dict.fromkeys(found))


def resolve_ports(text: str, ports: Ports | None, option: str) -> list[int]:
    """The Ports a start or end names: one Port, a comma list, or `country:NAME`.

    Returns:
        Row port ids (aliases merged), without repeats, in the order given.

    Raises:
        InputError: Nothing, or several Ports, match a name; a country has no Port.
    """
    text = text.strip()
    if text.casefold().startswith(COUNTRY_PREFIX):
        country = text[len(COUNTRY_PREFIX) :].strip()
        found = ports.in_country(country) if ports is not None else []
        if not found:
            raise InputError(f"{option}: no Port has the country {country!r}")
        return found
    return _list_of(text, ports, option)


def _resolve_visit(
    entries: tuple[int | str, ...], ports: Ports | None
) -> tuple[frozenset[int], ...]:
    return tuple(frozenset(resolve_ports(str(e), ports, "visit")) for e in entries)


def to_specs(saved: SavedJourney, ports: Ports | None) -> list[JourneySpec]:
    """One `JourneySpec` per start Port of a saved Journey, Ports resolved.

    Every spec shares the end Ports (`same` is each spec's own start). With no end
    bound given, total days default to `DEFAULT_MAX_DAYS`.

    Raises:
        InputError: A Port or country does not resolve.
    """
    starts = resolve_ports(str(saved.start), ports, "start")
    ends = (
        []
        if saved.end is None or saved.end == "same"
        else resolve_ports(str(saved.end), ports, "end")
    )
    shared = {f: getattr(saved, f) for f in _SPEC_FIELDS}
    if saved.latest_arrival is None and saved.max_days is None:
        shared["max_days"] = DEFAULT_MAX_DAYS
    shared["visit"] = _resolve_visit(saved.visit, ports)
    specs: list[JourneySpec] = []
    for start in starts:
        end = start if saved.end == "same" else ends[0] if ends else None
        base = JourneySpec(
            start,
            end,
            saved.window_from,
            saved.window_to,
            max_days=DEFAULT_MAX_DAYS,
            end_ports=tuple(ends),
        )
        specs.append(replace(base, **shared))
    return specs


def searcher(  # noqa: PLR0913  (each argument is a seam faked in tests)
    repo: Repository,
    saved: SavedJourney,
    specs: list[JourneySpec],
    *,
    ports: Ports | None,
    now: Callable[[], datetime],
    say: Callable[[str], None],
) -> Callable[[], list[Journey]]:
    """The search of a saved Journey over the store, as verify reruns it.

    Args:
        repo: The store.
        saved: The Journey (its rank, top and reaches).
        specs: Its specs (`to_specs`).
        ports: The Ports.
        now: The clock, read on each run.
        say: Prints a progress line.
    """
    objective = objective_named(saved.rank)

    def search() -> list[Journey]:
        return run_journey_find(
            repo,
            specs,
            ports=ports,
            now=now(),
            say=say,
            rank=objective,
            top=saved.top,
            reach=saved.reach,
            start_reach=saved.start_reach,
            end_reach=saved.end_reach,
            cabin=saved.cabin,
        )

    return search


def describe_ports(text: int | str | None, ids: list[int], ports: Ports | None) -> str:
    """How to show a start or end: a lone Port by name, anything else as written."""
    if text is None:
        return "anywhere"
    if len(ids) == 1 and not str(text).casefold().startswith(COUNTRY_PREFIX):
        return port_name(ports, ids[0])
    return str(text)


def unresolved_ports(path: Path, ports: Ports) -> list[str]:
    """Saved Journeys whose Ports do not resolve in `ports`, one line each.

    Entries that are malformed are skipped here: `saved.problems` reports them.
    """
    found: list[str] = []
    try:
        entries = read_entries(path, KIND)
    except QueryError:
        return found
    for name, table in entries.items():
        try:
            to_specs(build_journey(name, table), ports)
        except QueryError:
            continue
        except InputError as err:
            found.append(f"journey.{name}: {err}")
    return found


def _value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, date):
        return quote(value.isoformat())
    if isinstance(value, str):
        return quote(value)
    if isinstance(value, tuple):
        return "[" + ", ".join(_value(v) for v in value) + "]"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


_NOT_WRITTEN = {"name", "start", "window_from", "window_to", "paused"}


def _entry_text(saved: SavedJourney) -> str:
    lines = [f"[{KIND}.{key(saved.name)}]", f"start = {_value(saved.start)}"]
    lines += [f"from = {_value(saved.window_from)}", f"to = {_value(saved.window_to)}"]
    for field in fields(SavedJourney):
        value = getattr(saved, field.name)
        if field.name not in _NOT_WRITTEN and value != field.default:
            lines.append(f"{_TOML_KEY.get(field.name, field.name)} = {_value(value)}")
    return "\n".join(lines) + "\n"


def append_entry(path: Path, saved: SavedJourney) -> None:
    """Add `[journey.NAME]` to `queries.toml`, leaving the rest of the file as it is.

    Raises:
        InputError: The name is already an entry of any kind.
        QueryError: The file cannot be read.
    """
    for kind in ("search", "watch", KIND):
        if saved.name in read_entries(path, kind):
            raise InputError(f"{saved.name!r} is already a saved {kind}")
    text = path.read_text() if path.exists() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    gap = "\n" if text else ""
    path.write_text(f"{text}{gap}{_entry_text(saved)}")
