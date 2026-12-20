"""`queries.toml`: the user's named Searches, and how a Search becomes a ticker URL.

Layout: one table per entry, under a kind: `[search.NAME]`. (Watches and Journeys will
sit under `[watch.NAME]` and `[journey.NAME]`.) The name is the entry's identity in the
store. To add a filter: a field on `Search`, a line in `build_search`, a param in
`ticker_params`.
"""

import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import cast
from urllib.parse import parse_qs, urlencode, urlparse

from cruise.http import SITE
from cruise.ticker import TAG_NAMES
from cruise.tomlvals import is_int, parse_day

_DATE = re.compile(r"\d{4}-\d{2}(-\d{2})?")

# Cabin class -> the ticker's `rm` value (None: no param, the site's default). The site
# numbering past balcony=2 is inferred; verify against the live site.
CABIN_RM: dict[str, int | None] = {
    "inside": None,
    "oceanview": 1,
    "balcony": 2,
    "suite": 3,
}
_SITE_IDS = {  # toml field -> ticker param, each a list of ids (OR within a filter)
    "line": "l",
    "ship": "s",
    "length": "n",
    "depart_from": "d",
    "visits": "v",
}
_KNOWN = {
    "from",
    "to",
    "region",
    "cabin",
    "round_trip",
    "one_way",
    "start_port",
    "end_port",
    "max_price",
    "max_per_night",
    "min_discount",
    "min_nights",
    "max_nights",
    "status",
    "include_sold_out",
    "paused",
    "sailing",
    *_SITE_IDS,
}
_SAILING_FIELDS = {"ship", "date", "port", "nights"}


class QueryError(ValueError):
    """`queries.toml` has an entry the tool cannot use."""


@dataclass(frozen=True)
class SailingFilter:
    """The Sailing key of one Sailing: a Search keeps only it.

    Attributes:
        ship: Site ship id.
        date: Start date.
        port: Start row port id.
        nights: Nights.
    """

    ship: int
    date: date
    port: int
    nights: int


@dataclass(frozen=True)
class Search:
    """A saved Search: AND across its filters, OR within a list.

    Attributes:
        name: Identity in the store.
        from_date: Earliest sail date; day 1 when only a month was given.
        from_has_day: Whether the file gave a day (so `sd` is sent).
        to_date: Latest sail date; same convention.
        to_has_day: Whether the file gave a day (so `td` is sent).
        region: The site's region id (`r`), or None for all.
        cabins: Cabin classes, each its own fetch and series (default inside).
        lines: Site line ids (`l`).
        ships: Site ship ids (`s`).
        lengths: Site length codes (`n`).
        depart_from: Site departure port group ids (`d`).
        visits: Site port-visited ids (`v`).
        round_trip: Send `rt=1`.
        one_way: Keep only Sailings that end at another port (post-parse).
        start_ports: Keep these start row port ids (post-parse).
        end_ports: Keep these end row port ids (post-parse).
        max_price: Keep prices at or under this.
        max_per_night: Keep per-night prices at or under this.
        min_discount: Keep discounts at or over this percent.
        min_nights: Keep Sailings of at least this many nights.
        max_nights: Keep Sailings of at most this many nights.
        status: Keep rows carrying any of these status tags.
        include_sold_out: Keep Sold Out rows in the results.
        paused: `look` skips it unless it is named.
        sailing: Keep only this Sailing (post-parse); the fetch is narrowed to its
            ship and start date, replacing `from`, `to` and `ship`.
    """

    name: str
    from_date: date | None = None
    from_has_day: bool = False
    to_date: date | None = None
    to_has_day: bool = False
    region: int | None = None
    cabins: tuple[str, ...] = ("inside",)
    lines: tuple[int, ...] = ()
    ships: tuple[int, ...] = ()
    lengths: tuple[int, ...] = ()
    depart_from: tuple[int, ...] = ()
    visits: tuple[int, ...] = ()
    round_trip: bool = False
    one_way: bool = False
    start_ports: tuple[int, ...] = ()
    end_ports: tuple[int, ...] = ()
    max_price: int | None = None
    max_per_night: int | None = None
    min_discount: int | None = None
    min_nights: int | None = None
    max_nights: int | None = None
    status: tuple[str, ...] = ()
    include_sold_out: bool = False
    paused: bool = False
    sailing: SailingFilter | None = None


def _parse_date(entry: str, field: str, value: object) -> tuple[date, bool]:
    match = _DATE.fullmatch(value) if isinstance(value, str) else None
    if match is None or not isinstance(value, str):
        raise QueryError(f"search.{entry}: {field} must be YYYY-MM or YYYY-MM-DD")
    has_day = match.group(1) is not None
    try:
        return parse_day(value if has_day else f"{value}-01"), has_day
    except ValueError as err:
        raise QueryError(f"search.{entry}: {field}: {err}") from err


def _int(name: str, fields: dict[str, object], key: str) -> int | None:
    value = fields.get(key)
    if value is not None and not is_int(value):
        raise QueryError(f"search.{name}: {key} must be a whole number")
    return value


def _bool(name: str, fields: dict[str, object], key: str) -> bool:
    value = fields.get(key, False)
    if not isinstance(value, bool):
        raise QueryError(f"search.{name}: {key} must be true or false")
    return value


def _ids(name: str, fields: dict[str, object], key: str) -> tuple[int, ...]:
    value = fields.get(key)
    if value is None:
        return ()
    items = value if isinstance(value, list) else [value]
    if not items or not all(is_int(i) for i in items):
        raise QueryError(f"search.{name}: {key} must be a number or a list of numbers")
    return tuple(cast("list[int]", items))


def _words(
    name: str, fields: dict[str, object], key: str, allowed: Iterable[str]
) -> tuple[str, ...]:
    value = fields.get(key)
    if value is None:
        return ()
    items = value if isinstance(value, list) else [value]
    bad = [i for i in items if i not in set(allowed)]
    if not items or bad:
        raise QueryError(
            f"search.{name}: {key} must be from {', '.join(sorted(allowed))}"
        )
    return tuple(cast("list[str]", items))


def _sailing(name: str, value: object) -> SailingFilter | None:
    if value is None:
        return None
    where = f"search.{name}: sailing"
    if not isinstance(value, dict) or set(value) != _SAILING_FIELDS:
        raise QueryError(
            f"{where} must be a table of ship, date, port and nights, "
            'like {ship = 932, date = "2027-06-02", port = 8, nights = 7}'
        )
    numbers = [value[k] for k in ("ship", "port", "nights")]
    if not all(is_int(n) for n in numbers) or value["nights"] < 1:
        raise QueryError(f"{where}: ship, port and nights must be whole numbers")
    raw = value["date"]
    try:
        if not isinstance(raw, str):
            raise ValueError("date must be YYYY-MM-DD")
        day = parse_day(raw)
    except ValueError as err:
        raise QueryError(f"{where}: {err}") from err
    return SailingFilter(value["ship"], day, value["port"], value["nights"])


def build_search(name: str, fields: object) -> Search:
    """Build one Search from its raw toml table; QueryError names `search.NAME`."""
    if not isinstance(fields, dict):
        raise QueryError(f"search.{name}: must be a table")
    unknown = sorted(set(fields) - _KNOWN)
    if unknown:
        raise QueryError(f"search.{name}: unknown field {', '.join(unknown)}")
    from_date, from_day = (
        _parse_date(name, "from", fields["from"]) if "from" in fields else (None, False)
    )
    to_date, to_day = (
        _parse_date(name, "to", fields["to"]) if "to" in fields else (None, False)
    )
    region = fields.get("region")
    if region is not None and not is_int(region):
        raise QueryError(f"search.{name}: region must be the site's region number")
    round_trip = _bool(name, fields, "round_trip")
    one_way = _bool(name, fields, "one_way")
    if round_trip and one_way:
        raise QueryError(f"search.{name}: round_trip and one_way exclude each other")
    min_nights = _int(name, fields, "min_nights")
    max_nights = _int(name, fields, "max_nights")
    if min_nights is not None and max_nights is not None and min_nights > max_nights:
        raise QueryError(f"search.{name}: min_nights is above max_nights")
    ids = {key: _ids(name, fields, key) for key in _SITE_IDS}
    return Search(
        name,
        from_date,
        from_day,
        to_date,
        to_day,
        region,
        cabins=_words(name, fields, "cabin", CABIN_RM) or ("inside",),
        lines=ids["line"],
        ships=ids["ship"],
        lengths=ids["length"],
        depart_from=ids["depart_from"],
        visits=ids["visits"],
        round_trip=round_trip,
        one_way=one_way,
        start_ports=_ids(name, fields, "start_port"),
        end_ports=_ids(name, fields, "end_port"),
        max_price=_int(name, fields, "max_price"),
        max_per_night=_int(name, fields, "max_per_night"),
        min_discount=_int(name, fields, "min_discount"),
        min_nights=min_nights,
        max_nights=max_nights,
        status=_words(name, fields, "status", TAG_NAMES),
        include_sold_out=_bool(name, fields, "include_sold_out"),
        paused=_bool(name, fields, "paused"),
        sailing=_sailing(name, fields.get("sailing")),
    )


def read_entries(path: Path, kind: str = "search") -> dict[str, object]:
    """The raw `[KIND.NAME]` tables of `queries.toml` (empty when the file is missing)."""
    if not path.exists():
        return {}
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as err:
        raise QueryError(f"{path.name}: {err}") from err
    table = data.get(kind, {})
    if not isinstance(table, dict):
        raise QueryError(f"{kind}: must hold named tables, like [{kind}.NAME]")
    return table


def load_searches(path: Path) -> list[Search]:
    """Read the Searches from `queries.toml`.

    Args:
        path: The file; it may not exist.

    Returns:
        The Searches in file order; empty when the file is missing.

    Raises:
        QueryError: An entry is malformed, naming the entry and the reason.
    """
    table = read_entries(path)
    return [build_search(name, fields) for name, fields in table.items()]


def problems(path: Path) -> list[str]:
    """Every problem in `queries.toml`, one line each, for `cruise check`.

    Args:
        path: The file; it may not exist.

    Returns:
        "search.NAME: reason" per invalid entry, or one line if the file is unreadable.
        Empty when all is well.
    """
    try:
        table = read_entries(path)
    except QueryError as err:
        return [str(err)]
    found: list[str] = []
    for name, fields in table.items():
        try:
            build_search(name, fields)
        except QueryError as err:
            found.append(str(err))
    return found


def _month(value: date) -> str:
    return f"{value.year}{value.month}"


def _narrowed(search: Search) -> Search:
    """A One-Sailing Search fetches just its ship and start day."""
    one = search.sailing
    if one is None:
        return search
    return replace(
        search,
        from_date=one.date,
        to_date=one.date,
        from_has_day=True,
        to_has_day=True,
        ships=(one.ship,),
    )


def ticker_params(search: Search, cabin: str | None = None) -> dict[str, list[str]]:
    """The site-side ticker params for a Search, in URL order.

    Args:
        search: The Search.
        cabin: The cabin class to fetch; the Search's first when None.

    Returns:
        Param name to its values (several values mean OR).
    """
    params: dict[str, list[str]] = {}
    search = _narrowed(search)
    if search.from_date:
        params["sm"] = [_month(search.from_date)]
    if search.to_date:
        params["tm"] = [_month(search.to_date)]
    if search.from_date and search.from_has_day:
        params["sd"] = [str(search.from_date.day)]
    if search.to_date and search.to_has_day:
        params["td"] = [str(search.to_date.day)]
    if search.region is not None:
        params["r"] = [str(search.region)]
    for param, values in (
        ("l", search.lines),
        ("s", search.ships),
        ("n", search.lengths),
        ("d", search.depart_from),
        ("v", search.visits),
    ):
        if values:
            params[param] = [str(v) for v in values]
    if search.round_trip:
        params["rt"] = ["1"]
    rm = CABIN_RM[cabin or search.cabins[0]]
    if rm is not None:
        params["rm"] = [str(rm)]
    return params


def cabin_for_url(url: str) -> str:
    """The cabin class a ticker URL fetched (by its `rm`; inside when absent)."""
    rm = parse_qs(urlparse(url).query).get("rm", [None])[0]
    by_rm = {str(v): k for k, v in CABIN_RM.items() if v is not None}
    return by_rm.get(rm or "", "inside")


def ticker_url(search: Search, cabin: str | None = None) -> str:
    """The `ticker.cfm` URL that fetches a Search's rows for one cabin class."""
    query = urlencode(ticker_params(search, cabin), doseq=True)
    base = f"{SITE}/ticker.cfm"
    return f"{base}?{query}" if query else base
