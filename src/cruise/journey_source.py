"""The Journey DP's Sailings, read from the stored catalog.

Journeys never fetch the ticker. `catalog refresh` stores every row the site lists, and
`StoreSource.departures` reads each Sailing's latest observation from the last
`FRESH_DAYS` days (a run of any kind). Only `--verify` goes to the site.
"""

from collections.abc import Callable
from datetime import date, datetime, timedelta

from cruise.detail import Package, Stop
from cruise.journey import Call, Departure
from cruise.repository import CHEAPEST, CLASS_CABINS, Repository, StoredRow
from cruise.ticker import is_resident, is_sold_out

PACKAGE_CHUNK = 500  # Sailings per package lookup
FRESH_DAYS = 2  # how old an observation may be and still price a Journey
# Old stores hold hop-by-hop pages named `journey:<port>`; reparse and the report know them.
JOURNEY_PREFIX = "journey:"


class StoreSource:
    """A `DepartureSource` over the stored observations."""

    def __init__(
        self,
        repo: Repository,
        *,
        since: datetime,
        members: Callable[[int], list[int]],
        resolve: Callable[[int], int],
        cabin: str = CHEAPEST,
    ) -> None:
        """Wire the source.

        Args:
            repo: Where the observations live.
            since: Observations from runs started before this are ignored.
            members: Row port ids that make up a Port (itself plus its aliases).
            resolve: Row port id to Port id.
            cabin: What to price Sailings at: `cheapest`, or one cabin class.
        """
        self._repo = repo
        self._since = since
        self._members = members
        self._resolve = resolve
        self._cabin = cabin

    def prefetch(self, requests: list[tuple[int, date, date]]) -> None:
        """Do nothing: the store already holds everything."""

    def departures(self, port: int, lo: date, hi: date) -> list[Departure]:
        """Available Sailings from the Port on `lo..hi`, at their latest price."""
        rows = self._repo.rows_since(
            self._since, self._members(port), lo, hi, self._cabin
        )
        return self._departures(rows)

    def between(self, lo: date, hi: date) -> list[Departure]:
        """Every available Sailing on `lo..hi` from any Port: one read, not one a Port."""
        return self._departures(
            self._repo.rows_between(self._since, lo, hi, self._cabin)
        )

    def _calls(self, stops: list[Stop]) -> tuple[Call, ...]:
        """The ports of call of an itinerary, each as its Port (aliases merged) and name."""
        return tuple(
            Call(self._resolve(stop.port_id), stop.port)
            for stop in stops
            if stop.is_call and stop.port_id is not None
        )

    def _departures(self, rows: list[StoredRow]) -> list[Departure]:
        packages: dict[int, Package] = {}
        for at in range(
            0, len(rows), PACKAGE_CHUNK
        ):  # stay under SQLite's variable cap
            ids = [row.sailing_id for row in rows[at : at + PACKAGE_CHUNK]]
            packages.update(self._repo.packages(ids))
        # One call for all: it reads the stored itineraries once, and chunks its own ids.
        itineraries = self._repo.itineraries([row.sailing_id for row in rows])
        return [
            Departure(
                sailing_id=row.sailing_id,
                start_port=self._resolve(row.start_port_id),
                end_port=self._resolve(row.end_port_id),
                depart=row.start_date,
                nights=row.nights,
                price=row.price,
                line=row.line,
                ship_name=row.ship_name,
                start_port_name=row.start_port_name,
                end_port_name=row.end_port_name,
                resident=is_resident(row.status_tags),
                package=packages.get(row.sailing_id),
                cabin=row.cabin,
                calls=self._calls(itineraries.get(row.sailing_id, [])),
            )
            for row in _cheapest_per_route(rows)
        ]


def _cheapest_per_route(rows: list[StoredRow]) -> list[StoredRow]:
    """The available deals, one per ship, date, Ports and nights: the cheapest.

    Each FastDeal # is its own Sailing, but deals that only differ in package and price
    (same Ports, dates and ship) make near-identical Journeys; a dearer one never beats
    the cheapest, and would fill the top list with copies. A deal that ends elsewhere
    stays. Sold Out deals go first, so one never hides an available sibling. Deals of
    equal price tie to the oldest stored one (the lowest Sailing id), whatever order the
    rows come in, so a Journey does not change between runs.
    """
    best: dict[tuple[object, ...], StoredRow] = {}
    for row in rows:
        if is_sold_out(row.status_tags) or row.nights < 1:
            continue
        key = (
            row.line,
            row.ship_name,
            row.start_date,
            row.start_port_id,
            row.end_port_id,
            row.nights,
        )
        kept = best.get(key)
        if kept is None or (row.price, row.sailing_id) < (kept.price, kept.sailing_id):
            best[key] = row
    return list(best.values())


def refresh_command(cabin: str, months: tuple[date, date] | None = None) -> str:
    """The `catalog refresh` that brings a class's prices up to date for these months."""
    flag = f" --cabin {cabin}" if cabin in CLASS_CABINS else ""
    span = "" if months is None else f" --from {months[0]:%Y-%m} --to {months[1]:%Y-%m}"
    return f"cruise catalog refresh{flag}{span}"


def stale_warning(
    newest_catalog: datetime | None,
    now: datetime,
    *,
    cabin: str = CHEAPEST,
    months: tuple[date, date] | None = None,
    fresh_days: int = FRESH_DAYS,
) -> str | None:
    """The line to print when no `catalog refresh` of the class ran lately; None if one did.

    Args:
        newest_catalog: When the newest catalog run of the class started, or None.
        now: The current time.
        cabin: The class searched; the default crawl serves `cheapest` and `inside`.
        months: The first and last month the search covers, for the command to run.
        fresh_days: How many days back a catalog run still counts.
    """
    command = refresh_command(cabin, months)
    kind = f"{cabin} " if cabin in CLASS_CABINS else ""
    if newest_catalog is None:
        return f"No {kind}catalog yet: run `{command}`; Journeys may come back empty."
    age = now - newest_catalog
    if age <= timedelta(days=fresh_days):
        return None
    return f"{kind}catalog is {age.days} days old: run `{command}`"
