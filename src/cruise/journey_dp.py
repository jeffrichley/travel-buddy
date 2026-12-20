"""The label-setting DP: the old Journey engine, kept as the test oracle.

`journey_graph.find_journeys` answers every search except `--no-revisit`, which needs a
visited set the time-expanded graph cannot hold; that case, and the oracle tests, use
this module. It works in rounds, one Sailing per round (breadth first), keeping labels at
each (Port, arrival date) node that no other label beats on cost, nights and the extra
dimensions a bound makes matter: a later first departure (a `max_days` bound or a
ranking that reads it) or an earlier one (`min_days`), fewer Sailings (count cap) or
enough of them (`min_sailings`), fewer visited Ports (revisit off; a Transfer's
departure Port counts as visited) and, when `min_connect` exceeds `min_ashore`, the ship
it arrived on. Only strict domination prunes, so ties stay.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta

from cruise.journey import (
    Departure,
    DepartureSource,
    Journey,
    JourneySpec,
    ends_of,
    is_filler,
    neighbors_of,
)


@dataclass(frozen=True)
class _Label:
    legs: tuple[Departure, ...]
    cost: int
    nights: int
    first: date
    visited: frozenset[int] = field(default_factory=frozenset)
    hit: int = 0  # must-visit entries touched so far


def _by_first(
    a: _Label, b: _Label, spec: JourneySpec, by_first: bool
) -> tuple[bool, bool]:
    """(`a` is not worse, `a` is better) on the first departure."""
    if a.first == b.first:
        return True, False
    # A later first departure shortens the total: good for `max_days` or a ranking that
    # reads it, bad for `min_days`. An earlier one is the reverse; with none it is neutral.
    later = a.first > b.first
    shorter_wins = spec.max_days is not None or by_first
    if (later and spec.min_days > 0) or (not later and shorter_wins):
        return False, False
    return True, shorter_wins if later else spec.min_days > 0


def _by_count(a: _Label, b: _Label, spec: JourneySpec) -> tuple[bool, bool]:
    """(`a` is not worse, `a` is better) on the number of Sailings."""
    # Fewer Sailings than `min_sailings` still falls short of it: not comparable upward.
    if min(len(a.legs), spec.min_sailings) < min(len(b.legs), spec.min_sailings):
        return False, False
    if spec.max_sailings is None:
        return True, False
    return len(a.legs) <= len(b.legs), len(a.legs) < len(b.legs)


def _dominates(a: _Label, b: _Label, spec: JourneySpec, *, by_first: bool) -> bool:
    """Whether `a` is at least as good as `b` everywhere and better somewhere.

    `by_first` says the ranking reads the first departure (a later one is better).
    """
    if a.cost > b.cost or a.nights < b.nights:
        return False
    # Arriving on another ship changes which Sailings may leave early (`min_connect`),
    # so labels that arrived on different ships never compare.
    if spec.min_connect > spec.min_ashore and a.legs[-1].ship != b.legs[-1].ship:
        return False
    # Equal (cost, nights) at one node means the same arrival date; the Sailings used
    # never matter, since a later Sailing departs after every earlier one has ended.
    better = a.cost < b.cost or a.nights > b.nights
    # (not worse, better) per extra dimension: first departure, count, visited, hits
    dimensions = [
        _by_first(a, b, spec, by_first),
        _by_count(a, b, spec),
        (a.visited <= b.visited, a.visited < b.visited)
        if not spec.revisit
        else (True, False),
        (not b.hit & ~a.hit, a.hit != b.hit) if spec.visit else (True, False),
    ]
    for not_worse, gain in dimensions:
        if not not_worse:
            return False
        better = better or gain
    return better


def _window(label: _Label, arrived: date, spec: JourneySpec) -> tuple[date, date]:
    hi = arrived + timedelta(days=spec.max_ashore)
    if spec.latest_arrival is not None:
        hi = min(hi, spec.latest_arrival)
    if spec.max_days is not None:
        hi = min(hi, label.first + timedelta(days=spec.max_days))
    return arrived + timedelta(days=spec.min_ashore), hi


def _cost_after(label: _Label, d: Departure, spec: JourneySpec) -> int:
    """The label's total once `d` is taken: its price and the days ashore before it."""
    if not label.legs:
        return d.price
    ashore = (d.depart - label.legs[-1].arrive).days
    return label.cost + d.price + spec.ashore_cost * ashore


def _breaks_bounds(label: _Label, d: Departure, first: date, spec: JourneySpec) -> bool:
    cost = _cost_after(label, d, spec)
    return (
        (spec.budget is not None and cost > spec.budget)
        or (spec.latest_arrival is not None and d.arrive > spec.latest_arrival)
        or (spec.max_days is not None and (d.arrive - first).days > spec.max_days)
        or (spec.max_sailings is not None and len(label.legs) + 1 > spec.max_sailings)
        or any(leg.sailing_id == d.sailing_id for leg in label.legs)
    )


def _connects(label: _Label, d: Departure, spec: JourneySpec) -> bool:
    """Whether `d` leaves late enough after the label's last Sailing (`min_connect`)."""
    if not label.legs:
        return True
    last = label.legs[-1]
    return (d.depart - last.arrive).days >= spec.ashore_before(d.is_change_from(last))


def _extend(label: _Label, d: Departure, spec: JourneySpec) -> _Label | None:
    """The label after taking `d`, or None when a bound forbids it."""
    first = label.first if label.legs else d.depart
    if _breaks_bounds(label, d, first, spec) or not _connects(label, d, spec):
        return None
    visited = label.visited
    if not spec.revisit:
        returning_home = d.end_port == spec.start_port and (
            spec.start_port in ends_of(spec)
        )
        if d.end_port in visited and not returning_home:
            return None
        departing_by_transfer = bool(label.legs) and d.start_port != (
            label.legs[-1].end_port
        )
        if departing_by_transfer and d.start_port in visited:
            return None
        visited = visited | {d.end_port, d.start_port}
    cost = _cost_after(label, d, spec)
    hit = label.hit
    if spec.visit:
        bits = spec.visit_bits()
        hit |= bits.get(d.start_port, 0) | bits.get(d.end_port, 0)
    return _Label((*label.legs, d), cost, label.nights + d.nights, first, visited, hit)


def _take(
    label: _Label,
    d: Departure,
    spec: JourneySpec,
    nb: Callable[[int], list[tuple[int, float]]],
) -> tuple[_Label | None, Journey | None]:
    """The label to grow from after `d`, and the lone Journey `d` alone may make.

    Under `no_filler` a filler Sailing is never a stem: it counts only as the whole
    Journey, which `lone` carries when it satisfies the spec.
    """
    filler = spec.no_filler and is_filler(d, nb)
    if filler and label.legs:
        return None, None
    new = _extend(label, d, spec)
    if new is None:
        return None, None
    return (None, _finish(new, spec)) if filler else (new, None)


def _finish(label: _Label, spec: JourneySpec) -> Journey | None:
    """The Journey the label makes, or None when it does not satisfy the spec."""
    port = label.legs[-1].end_port
    journey = Journey(label.legs, ashore_rate=spec.ashore_cost)
    if not spec.finishes(port, len(label.legs), label.hit, journey.total_days):
        return None
    km = ends_of(spec).get(port, 0.0)
    name = spec.end_names.get(port, spec.end_name)
    return Journey(label.legs, km, name if km else "", spec.ashore_cost)


def find_journeys_exact(
    spec: JourneySpec,
    source: DepartureSource,
    start_source: DepartureSource | None = None,
    *,
    by_first: bool = False,
) -> list[Journey]:
    """Every non-dominated Journey the bounds allow, unranked.

    Works in rounds, one Sailing per round (breadth first): each round asks the source
    to prefetch every Port and date range the frontier could depart from, then extends.

    Args:
        spec: The search.
        source: Where Sailings come from.
        start_source: Where the first Sailing comes from; defaults to `source`.
            Lets the start Port match more or less loosely than a mid-Journey Transfer.
        by_first: The ranking reads the first departure (`Objective.uses_first`), so
            Journeys that left on different days are kept apart.

    Returns:
        The finished Journeys; pass them to `rank_journeys`.
    """
    nodes: dict[tuple[int, date], list[_Label]] = {}
    nb = neighbors_of(source)
    results: list[Journey] = []
    start = _Label((), 0, 0, spec.window_from, frozenset({spec.start_port}))
    # frontier: (label, port it stands at, window of departures it may take)
    frontier: list[tuple[_Label, int, tuple[date, date]]] = [
        (start, spec.start_port, (spec.window_from, spec.window_to))
    ]
    while frontier:
        spans: dict[int, tuple[date, date]] = {}
        for _, port, (lo, hi) in frontier:
            old = spans.get(port)
            spans[port] = (
                (lo, hi) if old is None else (min(old[0], lo), max(old[1], hi))
            )
        here = start_source if start_source and not frontier[0][0].legs else source
        here.prefetch([(p, lo, hi) for p, (lo, hi) in sorted(spans.items())])
        grown: list[tuple[_Label, int, tuple[date, date]]] = []
        for label, port, (lo, hi) in frontier:
            if lo > hi:
                continue
            for d in here.departures(port, lo, hi):
                new, lone = _take(label, d, spec, nb)
                if lone is not None:
                    results.append(lone)
                if new is None:
                    continue
                labels = nodes.setdefault((d.end_port, d.arrive), [])
                if any(
                    _dominates(other, new, spec, by_first=by_first) for other in labels
                ):
                    continue
                labels[:] = [
                    o for o in labels if not _dominates(new, o, spec, by_first=by_first)
                ]
                labels.append(new)
                finished = _finish(new, spec)
                if finished is not None:
                    results.append(finished)
                grown.append((new, d.end_port, _window(new, d.arrive, spec)))
        frontier = grown
    return results
