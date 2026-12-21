"""`ports.toml`: where each site port id is, and which ids are one Port.

The file is hand-edited and lives in the repo. Entries are `[ports.ID]` tables with
`name`, optional `country`, `lat`/`lon`, `source`, `checked` and optional `alias_of`. An entry with
`alias_of` is a Port Alias: everywhere a Port is used, go through `Ports.resolve` (or
`Ports.get`) so the alias and its dock id are one Port.

New port ids are geocoded on first sight and appended to the file unchecked; the rest of
the file is never rewritten, so hand edits and comments stay.
"""

import math
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from cruise.port_country import place_country
from cruise.tomlvals import is_int, is_number, quote


class PortsError(ValueError):
    """`ports.toml` has an entry the tool cannot use."""


@dataclass(frozen=True)
class Place:
    """A geocoder's answer.

    Attributes:
        lat: Latitude.
        lon: Longitude.
        label: What the geocoder called the place.
        country: The country's English name, when the geocoder gave one.
        region: The state or region it gave (Hawaii, Martinique), when it did.
    """

    lat: float
    lon: float
    label: str
    country: str | None = None
    region: str | None = None


class Geocoder(Protocol):
    """Looks a place name up; Nominatim in production, a fake in tests."""

    def geocode(self, query: str) -> Place | None:
        """The settlement matching `query`, or None."""
        ...


@dataclass(frozen=True)
class Port:
    """One `ports.toml` entry.

    Attributes:
        id: The site's row port id.
        name: The site's name for it.
        lat: Latitude, or None when unknown.
        lon: Longitude, or None when unknown.
        source: Where the coordinate came from.
        checked: Whether someone has reviewed the coordinate.
        alias_of: The dock id this one is merged into, if it is a Port Alias.
        country: The country's English name (an alias takes its dock id's), if known.
    """

    id: int
    name: str
    lat: float | None
    lon: float | None
    source: str
    checked: bool
    alias_of: int | None = None
    country: str | None = None


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in km (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371.0088 * math.asin(math.sqrt(a))


class Ports:
    """The loaded file."""

    def __init__(self, entries: list[Port]) -> None:
        """Index `entries` by id."""
        self._by_id = {p.id: p for p in entries}

    def all(self) -> list[Port]:
        """Every entry, aliases included, in file order."""
        return list(self._by_id.values())

    def has(self, port_id: int) -> bool:
        """Whether the file lists `port_id`."""
        return port_id in self._by_id

    def resolve(self, port_id: int) -> int:
        """The Port id after merging aliases; an unlisted id is its own Port."""
        entry = self._by_id.get(port_id)
        if entry is not None and entry.alias_of is not None:
            return entry.alias_of
        return port_id

    def get(self, port_id: int) -> Port | None:
        """The Port for an id, after merging aliases; None when unlisted."""
        return self._by_id.get(self.resolve(port_id))

    def in_country(self, country: str) -> list[int]:
        """Ids of the Ports (aliases merged) whose country is `country`, case-insensitive."""
        wanted = country.strip().casefold()
        return sorted(
            p.id
            for p in self._by_id.values()
            if p.alias_of is None
            and p.country is not None
            and p.country.casefold() == wanted
        )

    def countries(self) -> list[str]:
        """Every country some Port lists, sorted."""
        return sorted({p.country for p in self._by_id.values() if p.country})

    def missing_country(self) -> list[Port]:
        """Ports (aliases excluded) with no country, in id order."""
        return sorted(
            (p for p in self._by_id.values() if p.alias_of is None and not p.country),
            key=lambda p: p.id,
        )

    def within_reach(self, port_id: int, reach_km: float) -> list[tuple[int, float]]:
        """Ports a Transfer from `port_id` can reach, with great-circle km, nearest first.

        The Port itself is always first at 0 km. A Port without coordinates, an
        unlisted id, or a reach of 0 or less reaches only itself. Aliases are merged.
        """
        home = self.get(port_id)
        me = self.resolve(port_id)
        found = [(me, 0.0)]
        if home is None or home.lat is None or home.lon is None or reach_km <= 0:
            return found
        for other in self._by_id.values():
            if other.alias_of is not None or other.id == me:
                continue
            if other.lat is None or other.lon is None:
                continue
            km = _km(home.lat, home.lon, other.lat, other.lon)
            if km <= reach_km:
                found.append((other.id, km))
        return [found[0], *sorted(found[1:], key=lambda pair: pair[1])]

    def needs_review(self) -> list[Port]:
        """Ports that are unchecked or lack coordinates, in id order.

        Aliases are not Ports, so they are left out.
        """
        return sorted(
            (
                p
                for p in self._by_id.values()
                if p.alias_of is None
                and (not p.checked or p.lat is None or p.lon is None)
            ),
            key=lambda p: p.id,
        )


def _entry(key: str, fields: object) -> Port:
    label = f"ports.{key}"
    if not key.isdigit():
        raise PortsError(f"{label}: the id must be a number")
    if not isinstance(fields, dict):
        raise PortsError(f"{label}: must be a table")
    name = fields.get("name")
    if not isinstance(name, str) or not name:
        raise PortsError(f"{label}: needs a name")
    lat, lon = fields.get("lat"), fields.get("lon")
    if (lat is None) != (lon is None):
        raise PortsError(f"{label}: lat and lon go together")
    for value in (lat, lon):
        if value is not None and not is_number(value):
            raise PortsError(f"{label}: lat/lon must be numbers")
    checked = fields.get("checked", False)
    if not isinstance(checked, bool):
        raise PortsError(f"{label}: checked must be true or false")
    alias_of = fields.get("alias_of")
    if alias_of is not None and not is_int(alias_of):
        raise PortsError(f"{label}: alias_of must be a port id")
    country = fields.get("country")
    if country is not None and (not isinstance(country, str) or not country.strip()):
        raise PortsError(f"{label}: country must be a name")
    return Port(
        int(key),
        name,
        None if lat is None else float(lat),
        None if lon is None else float(lon),
        str(fields.get("source", "")),
        checked,
        alias_of,
        None if country is None else country.strip(),
    )


def _check_aliases(entries: list[Port]) -> None:
    by_id = {p.id: p for p in entries}
    for port in entries:
        if port.alias_of is None:
            continue
        target = by_id.get(port.alias_of)
        if target is None:
            raise PortsError(f"ports.{port.id}: alias_of {port.alias_of} is not listed")
        if target.alias_of is not None:
            raise PortsError(
                f"ports.{port.id}: alias_of {port.alias_of} is itself an alias"
            )


def merge_aliases(ports: Ports | None, port_id: int) -> int:
    """The Port id after merging aliases; the id itself when there are no Ports."""
    return port_id if ports is None else ports.resolve(port_id)


def port_name(ports: Ports | None, port_id: int) -> str:
    """The Port's display name, or the id as text when it is unlisted."""
    port = None if ports is None else ports.get(port_id)
    return port.name if port is not None else str(port_id)


def read_ports(path: Path | None) -> tuple[Ports | None, str | None]:
    """Load `ports.toml` if there is one: (the Ports, the problem with the file).

    The one place a bad file is caught. No path is neither Ports nor a problem; a
    missing file is no Ports yet (empty). Callers choose what a problem means: `look`, `report` and `reparse` warn
    and carry on without Ports; `journey find` stops, since names need them.
    """
    if path is None:
        return None, None
    try:
        return load_ports(path), None
    except PortsError as err:
        return None, f"ports.toml: {err}"


def load_ports(path: Path) -> Ports:
    """Read `ports.toml`.

    Args:
        path: The file; it may not exist.

    Returns:
        The Ports; empty when the file is missing.

    Raises:
        PortsError: An entry is malformed or an alias does not point at a listed dock
            id, naming the entry.
    """
    if not path.exists():
        return Ports([])
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as err:
        raise PortsError(f"{path.name}: {err}") from err
    table = data.get("ports", {})
    if not isinstance(table, dict):
        raise PortsError("ports: must hold named tables, like [ports.ID]")
    entries = [_entry(key, fields) for key, fields in table.items()]
    _check_aliases(entries)
    return Ports(entries)


_DOCK = re.compile(r"^(?P<head>.*?)\s*\((?P<dock>[^)]*)\)(?P<tail>.*)$")


def _queries(name: str) -> list[str]:
    """Dock name first ("Seward, AK" for "Anchorage (Seward), AK"), then the raw name."""
    match = _DOCK.match(name)
    if match is None:
        return [name]
    return [f"{match['dock']}{match['tail']}".strip(), name]


def _block(
    port_id: int, name: str, place: Place | None, country: str | None, source: str
) -> str:
    lines = [f"[ports.{port_id}]", f"name = {quote(name)}"]
    if country:
        lines.append(f"country = {quote(country)}")
    if place is not None:
        lines += [f"lat = {place.lat:.4f}", f"lon = {place.lon:.4f}"]
    lines += [f"source = {quote(source)}", "checked = false"]
    return "\n".join(lines) + "\n"


def add_new_ports(
    path: Path, ports: Ports, seen: dict[int, str], geocoder: Geocoder
) -> list[Port]:
    """Geocode port ids the file does not list and append them, unchecked.

    A failed geocode still writes the entry, without coordinates, so it shows up for
    review instead of being retried every run. A place in a territory stores the
    territory, not its sovereign, and one the geocoder gave no country takes the one its
    name states (`place_country`).

    Args:
        path: The `ports.toml` to append to.
        ports: What is already listed.
        seen: Port id to the site's name, for ids seen this run.
        geocoder: Looks names up.

    Returns:
        The new Ports, in id order.
    """
    blocks: list[str] = []
    added: list[Port] = []
    known = set(ports.countries())
    for port_id in sorted(set(seen) - {p.id for p in ports.all()}):
        name = seen[port_id]
        place, used = None, "none"
        for query in _queries(name):
            place = geocoder.geocode(query)
            if place is not None:
                used = f"nominatim: {query}"
                break
        country = place_country(
            None if place is None else place.country,
            None if place is None else place.region,
            name,
            known,
        )
        if country:
            known.add(country)
        blocks.append(_block(port_id, name, place, country, used))
        added.append(
            Port(
                port_id,
                name,
                None if place is None else place.lat,
                None if place is None else place.lon,
                used,
                False,
                None,
                country,
            )
        )
    if blocks:
        existing = path.read_text() if path.exists() else ""
        lead = "" if not existing or existing.endswith("\n\n") else "\n"
        if existing and not existing.endswith("\n"):
            lead = "\n\n"
        with path.open("a") as handle:
            handle.write(lead + "\n".join(blocks))
    return added


def review_lines(ports: Ports) -> list[str]:
    """Lines naming the Ports to check, for `look` output and the top of the report.

    Empty when every Port is checked and has coordinates.
    """
    todo = sorted(
        {p.id: p for p in [*ports.needs_review(), *ports.missing_country()]}.values(),
        key=lambda p: p.id,
    )
    if not todo:
        return []
    lines = [f"{len(todo)} Ports to check in ports.toml:"]
    for port in todo:
        why = ["no coordinates"] if port.lat is None or port.lon is None else []
        if not why:
            why.append("unchecked")
        if not port.country:
            why.append("no country")
        lines.append(f"  {port.id} {port.name} ({', '.join(why)})")
    return lines
