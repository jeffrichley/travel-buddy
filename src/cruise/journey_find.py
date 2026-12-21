"""`journey find`: wire the DP to the ticker source and rank what it finds."""

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from functools import partial

from cruise.catalog import LABEL as CATALOG_LABEL
from cruise.journey import (
    COST_PER_NIGHT,
    Journey,
    JourneySpec,
    Objective,
    ReachSource,
    rank_journeys,
)
from cruise.journey_graph import find_journeys
from cruise.journey_source import FRESH_DAYS, StoreSource, stale_warning
from cruise.ports import Ports, merge_aliases, port_name
from cruise.repository import CHEAPEST, Repository

DEFAULT_MAX_DAYS = 60
DEFAULT_TOP = 20
DEFAULT_REACH = 200.0
DEFAULT_START_REACH = 0.0
DEFAULT_END_REACH = 0.0
DEFAULT_VERIFY_AGE = 1  # days: nothing seen today is refetched
# Data older than `FRESH_DAYS` no longer prices a Journey, so a Sailing can be at most
# that many local days old to be in a list: a larger age would never fetch anything.
MAX_VERIFY_AGE = FRESH_DAYS


def _with_end(
    spec: JourneySpec,
    within: Callable[[int], list[tuple[int, float]]],
    name: Callable[[int], str],
) -> JourneySpec:
    """`spec` with every Port that counts as its end, and the Transfer's target name."""
    if spec.end_port is None:
        return spec
    km: dict[int, float] = {}
    goes_to: dict[int, str] = {}
    for end in spec.end_ports or (spec.end_port,):
        for port, away in within(end):
            if port not in km or away < km[port]:
                km[port], goes_to[port] = away, name(end)
    return replace(spec, end_within=km, end_name=name(spec.end_port), end_names=goes_to)


def search_months(specs: Sequence[JourneySpec]) -> tuple[date, date]:
    """The first and last first-of-month a search over `specs` can touch.

    Later Sailings leave up to `max_days` (or until `latest_arrival`) after the window.
    """
    first = min(spec.window_from for spec in specs)
    last = max(
        spec.latest_arrival
        or spec.window_to + timedelta(days=spec.max_days or DEFAULT_MAX_DAYS)
        for spec in specs
    )
    return first.replace(day=1), last.replace(day=1)


def catalog_notice(
    repo: Repository,
    now: datetime,
    cabin: str = CHEAPEST,
    specs: Sequence[JourneySpec] = (),
) -> str | None:
    """The warning to show once before Journeys run: no recent catalog of the class.

    It names the age and the `catalog refresh` to run for the class and the search's
    months (a narrow crawl is far quicker than a full one).
    """
    return stale_warning(
        repo.newest_run_with_page(CATALOG_LABEL, cabin),
        now,
        cabin=cabin,
        months=search_months(specs) if specs else None,
    )


def run_journey_find(  # noqa: PLR0913  (each argument is a seam faked in tests)
    repo: Repository,
    specs: Sequence[JourneySpec],
    *,
    ports: Ports | None,
    now: datetime,
    say: Callable[[str], None],
    rank: Objective = COST_PER_NIGHT,
    top: int = DEFAULT_TOP,
    reach: float = DEFAULT_REACH,
    start_reach: float = DEFAULT_START_REACH,
    end_reach: float = DEFAULT_END_REACH,
    cabin: str = CHEAPEST,
) -> list[Journey]:
    """Find over the stored catalog (no fetching) and return the top Journeys by `rank`.

    `specs` holds one spec per start Port (a country or list of starts); each is
    searched on its own and the Journeys are ranked together. `rank` is the objective;
    the #1 Journey is exact for each.

    Chaining is on the Port (aliases from `ports` merged) or a Transfer away: any Port
    within `reach` km (0 = exact) for every mid-Journey hop. The start and the end
    match the exact Port unless `start_reach` / `end_reach` km relax them.
    Sailings are each at their latest observation of the last `FRESH_DAYS` days, in
    `cabin`: the site's cheapest class, or one class, which leaves out a Sailing with no
    available price in it.
    """

    def members(port: int) -> list[int]:
        aliases = [p.id for p in ports.all() if p.alias_of == port] if ports else []
        return [port, *aliases]

    source = StoreSource(
        repo,
        since=now - timedelta(days=FRESH_DAYS),
        members=members,
        resolve=lambda port: merge_aliases(ports, port),
        cabin=cabin,
    )

    def within(km: float) -> Callable[[int], list[tuple[int, float]]]:
        return lambda port: ports.within_reach(port, km) if ports else [(port, 0.0)]

    name = partial(port_name, ports)
    first_leg = within(start_reach)
    found: dict[tuple[object, ...], Journey] = {}
    say("Finding Journeys ...")
    for spec in specs:
        for journey in find_journeys(
            _with_end(spec, within(end_reach), name),
            ReachSource(source, within(reach), name),
            ReachSource(source, first_leg, name),
            objective=rank,
            top=top,
        ):
            journey = spec.name_calls(journey)  # noqa: PLW2901
            # Two start Ports in reach of each other may find the same Journey.
            same = tuple(leg.sailing_id for leg in journey.legs)
            old = found.get(same)
            if old is None or journey.transfer_km < old.transfer_km:
                found[same] = journey
    return rank_journeys(list(found.values()), rank.key, top)
