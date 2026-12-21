"""Journey search on a time-expanded graph. Pure, no I/O.

The graph's nodes are (Port, day) arrivals; its edges are the stored Sailings, Transfers
(a same-day hop to a Port within reach) and waiting (0 to `max_ashore` days, a limit per
stop, never summed). Every Sailing takes at least a night, so time only goes forward and
the graph is a DAG, whatever the zero-length Transfers and 0-day stops do.

An ashore cost (dollars per person per day waiting) turns every wait into money: a label's
price includes the days ashore so far, and a node's `Tail` the waits its cheapest
completion needs, so the bounds, the budget cut and domination all see the same total.
`no_filler` leaves filler Sailings (see `journey.is_filler`) out of the graph, except as a
Journey of one Sailing (`_lone`), which seeds a result and never grows.

Two sweeps:

1. Backward, from the Ports that end a Journey, in reverse time order. It cuts the nodes
   that cannot finish before the deadline and gives each survivor its `Tail`: the least
   price, the most nights and the earliest arrival any completion can have, one tail per
   set of must-visit entries still to touch (a "need"; a node has 2**n of them, and a
   need no completion can meet is None, which cuts the label). These are relaxations
   (counts and budget ignored), so they are bounds, not answers.
2. Forward, in time order, one Sailing at a time. Each node keeps the labels (price,
   nights, must-visit entries touched, start day) no other label at the node beats: more
   entries touched is better, and so is a later start day (the deadline moves out and the
   days shrink) unless `min_days` makes a shorter trip worse, when each start day keeps
   its own set. Labels are also kept apart per Sailing count when a count bound makes
   it matter, and per arrival ship when that ship may leave before `min_connect` is up
   (a change of ship or Port waits that long; the same ship from the same Port does not). A label whose optimistic key (the objective's
   `bound` over the node's `Tail`) is worse than the K-th best Journey found is dropped.

Exactness: the #1 Journey is exact for every objective, because a label is only ever
dropped when another label at its node is at least as good for every completion, or when
no completion can beat K Journeys already found. A sweep per objective with these
bounds does what Dinkelbach's parametric search does for cost per night (the K-th best
ratio plays the part of lambda) without the repeated sweeps. Ranks below #1 are
approximate: only the labels that survive at each node are extended, so a Journey that
another one beats at a node never shows, though its twin on a different path may.
`--no-revisit` needs a visited set the graph cannot hold and uses the label-setting DP
of `journey_dp`; so does the oracle test.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date

from cruise.journey import (
    COST_PER_NIGHT,
    Departure,
    DepartureSource,
    Journey,
    JourneySpec,
    Objective,
    ReachSource,
    Tail,
    ends_of,
    is_filler,
    neighbors_of,
    rank_journeys,
)
from cruise.journey_dp import find_journeys_exact

DEFAULT_TOP = 20
_SHIFT = 20  # node and slot ids pack a Port id above a date ordinal (< 2**20)
_DAY = (1 << _SHIFT) - 1


class _Edge:
    """One Sailing, with its dates as ordinals and the node it ends at."""

    __slots__ = (
        "arrive",
        "bits",
        "dep",
        "depart",
        "end",
        "filler",
        "nights",
        "price",
        "ship",
    )

    def __init__(
        self,
        dep: Departure,
        depart: int,
        arrive: int,
        bits: int,
        ship: int,
    ) -> None:
        self.dep = dep
        self.ship = ship  # an id for the ship (line and name), 1 up
        self.depart = depart
        self.arrive = arrive
        self.end = (dep.end_port << _SHIFT) | arrive
        self.price = dep.price
        self.nights = dep.nights
        self.bits = bits  # must-visit entries the Sailing's two Ports satisfy
        self.filler = False  # goes nowhere, and `no_filler` bars it (but alone)


@dataclass(slots=True)
class _Label:
    """A partial Journey: totals, and the label before it with the Sailing taken.

    `km` is the Transfer taken just before the Sailing, `via` the Port it left.
    """

    cost: int
    nights: int
    legs: int
    first: int
    mask: int
    parent: "_Label | None"
    edge: _Edge
    km: float
    via: int


def _best_of(a: Tail, b: Tail) -> Tail:
    """The better of each part of two tails."""
    return Tail(
        min(a.cost, b.cost),
        max(a.nights, b.nights),
        min(a.arrival, b.arrival),
        a.bits | b.bits,
    )


def _name_of(source: DepartureSource) -> Callable[[int], str]:
    return source.name if isinstance(source, ReachSource) else lambda _: ""


@dataclass
class _Results:
    """The best `top` Journeys found so far, and the key to beat."""

    top: int
    found: list[tuple[tuple[float, ...], _Label, float]]
    worst: tuple[float, ...] | None = None

    def add(self, key: tuple[float, ...], label: _Label, km: float) -> None:
        """Keep a finished Journey; trim to the best `top` now and then."""
        if self.worst is not None and key > self.worst:
            return
        self.found.append((key, label, km))
        if len(self.found) >= max(2 * self.top, 64):
            self.trim()

    def trim(self) -> None:
        """Cut to the best `top` and set the key to beat."""
        self.found.sort(key=lambda item: item[0])
        del self.found[self.top :]
        if len(self.found) == self.top:
            self.worst = self.found[-1][0]


class _Search:
    """One run of the engine over a spec."""

    def __init__(
        self,
        spec: JourneySpec,
        source: DepartureSource,
        start_source: DepartureSource,
        objective: Objective,
        top: int,
    ) -> None:
        self.spec = spec
        self.source = source
        self.objective = objective
        self.top = top
        self.nb = neighbors_of(source)
        self.start_nb = neighbors_of(start_source)
        self.name = _name_of(source)
        self.start_name = _name_of(start_source)
        self.ends = ends_of(spec)
        self.port_bits = spec.visit_bits()
        self.full = spec.visit_full
        self.first_lo = spec.window_from.toordinal()
        self.first_hi = spec.window_to.toordinal()
        self.horizon = self._horizon()
        self.slots: dict[int, list[_Edge]] = {}
        # Per node, its tail for each set of must-visit entries still to touch.
        self.tails: dict[int, list[Tail | None]] = {}
        self._live: dict[int, list[_Edge]] = {}
        self._agg: dict[int, list[Tail | None] | None] = {}
        self._nb_cache: dict[int, list[tuple[int, float]]] = {}
        self.labels: dict[int, dict[tuple[int, int, int], list[_Label]]] = {}
        self._ships: dict[tuple[str, str], int] = {}
        self._exempt: dict[int, frozenset[int]] = {}
        self.results = _Results(top, [])
        # A start day only matters to the bounds when the days a Journey may span, or
        # the key, depend on it; otherwise labels from different days merge.
        self.by_first = (
            spec.max_days is not None or spec.min_days > 0 or objective.uses_first
        )
        # Without `min_days`, a later start is never worse: the deadline moves out and
        # the days shrink. So labels from different start days compare, later wins.
        self.pool_first = self.by_first and spec.min_days == 0

    def _horizon(self) -> int:
        spans: list[int] = []
        if self.spec.latest_arrival is not None:
            spans.append(self.spec.latest_arrival.toordinal())
        if self.spec.max_days is not None:
            spans.append(self.spec.window_to.toordinal() + self.spec.max_days)
        return min(spans)

    def deadline(self, first: int) -> int:
        """The last day a Journey that left on `first` may arrive."""
        found = self.horizon
        if self.spec.max_days is not None:
            found = min(found, first + self.spec.max_days)
        return found

    # --- the graph -------------------------------------------------------------

    def load(self) -> None:
        """Index the Sailings that can matter by (departure Port, day)."""
        lo = date.fromordinal(self.first_lo)
        for dep in self.source.between(lo, date.fromordinal(self.horizon)):
            depart, arrive = dep.depart.toordinal(), dep.arrive.toordinal()
            if arrive > self.horizon or depart < self.first_lo:
                continue
            bits = self.spec.touched(dep, self.port_bits)
            ship = self._ships.setdefault(dep.ship, len(self._ships) + 1)
            edge = _Edge(dep, depart, arrive, bits, ship)
            edge.filler = self.spec.no_filler and is_filler(dep, self.neighbors)
            self.slots.setdefault((dep.start_port << _SHIFT) | depart, []).append(edge)

    def neighbors(self, port: int) -> list[tuple[int, float]]:
        """Ports a Transfer from `port` may leave from (cached)."""
        found = self._nb_cache.get(port)
        if found is None:
            found = self._nb_cache[port] = self.nb(port)
        return found

    def live(self, slot: int) -> list[_Edge]:
        """The Sailings of a slot that can still finish.

        Filler Sailings under `no_filler` are left out: only a lone one is allowed, and
        `seed` handles that.
        """
        found = self._live.get(slot)
        if found is None:
            found = self._live[slot] = [
                edge
                for edge in self.slots.get(slot, ())
                if not edge.filler and edge.end in self.tails
            ]
        return found

    def _slot_tail(self, slot: int) -> list[Tail | None] | None:
        """Per need, the best any Sailing of the slot gives: price in, nights, arrival.

        A need is a set of must-visit entries (a bitmask) still to touch on the way.
        """
        if slot in self._agg:
            return self._agg[slot]
        best: list[Tail | None] | None = None
        for edge in self.live(slot):
            ends = self.tails[edge.end]
            if best is None:
                best = [None] * len(ends)
            keep = ~edge.bits
            for need, old in enumerate(best):
                tail = ends[need & keep]
                if tail is None:
                    continue
                via = Tail(
                    edge.price + tail.cost,
                    edge.nights + tail.nights,
                    tail.arrival,
                )
                best[need] = via if old is None else _best_of(old, via)
        self._agg[slot] = best
        return best

    def is_end(self, port: int) -> bool:
        """Whether a Journey may stop in `port`."""
        return self.spec.end_port is None or port in self.ends

    def _tail_of(self, port: int, day: int) -> list[Tail | None] | None:
        """The node's tail for each need; None when it cannot finish at all."""
        best: list[Tail | None] = [None] * (self.full + 1)
        if self.is_end(port):
            best[0] = Tail(0, 0, day)
        last = min(day + self.spec.max_ashore, self.horizon)
        rate = self.spec.ashore_cost
        for near, _ in self.neighbors(port):
            first = day + self.spec.ashore_before(near != port)
            for t in range(first, last + 1):
                got = self._slot_tail((near << _SHIFT) | t)
                if got is None:
                    continue
                wait = rate * (t - day)
                for need, tail in enumerate(got):
                    if tail is None:
                        continue
                    if wait:  # the wait before the Sailing is part of the completion
                        tail = tail._replace(cost=tail.cost + wait)  # noqa: PLW2901
                    old = best[need]
                    best[need] = tail if old is None else _best_of(old, tail)
        return best if best[0] is not None else None

    def sweep_back(self) -> list[int]:
        """Fill `tails` for every node that can finish; return them in time order."""
        nodes = sorted(
            {edge.end for edges in self.slots.values() for edge in edges},
            key=lambda node: node & _DAY,
            reverse=True,
        )
        for node in nodes:
            tails = self._tail_of(node >> _SHIFT, node & _DAY)
            if tails is not None:
                self.tails[node] = tails
        return [node for node in reversed(nodes) if node in self.tails]

    # --- the labels ------------------------------------------------------------

    def _beaten(self, cost: int, nights: int, first: int, tail: Tail | None) -> bool:
        """Whether no completion can get into the best `top` results."""
        if tail is None:
            return True
        worst = self.results.worst
        if worst is None:
            return False
        cap = self.deadline(first) - first
        return self.objective.bound((cost, nights, first), tail, cap) > worst

    def exempt(self, node: int) -> frozenset[int]:
        """Ships whose own Sailing may leave this node's Port before `min_connect` is up."""
        found = self._exempt.get(node)
        if found is None:
            port, day = node >> _SHIFT, node & _DAY
            spec = self.spec
            last = min(day + spec.max_ashore, day + spec.min_connect - 1, self.horizon)
            found = self._exempt[node] = frozenset(
                edge.ship
                for t in range(day + spec.min_ashore, last + 1)
                for edge in self.live((port << _SHIFT) | t)
            )
        return found

    def _add(self, label: _Label, key: tuple[int, int, int]) -> None:
        """Put a label at its node unless one there beats it; drop those it beats."""
        node = label.edge.end
        by_key = self.labels.setdefault(node, {})
        group = by_key.setdefault(key, [])
        cost, nights, mask, first = label.cost, label.nights, label.mask, label.first
        pool = self.pool_first
        ties = 0
        for other in group:
            if (
                other.cost <= cost
                and other.nights >= nights
                and other.mask & mask == mask
                and (not pool or other.first >= first)
            ):
                if (
                    other.cost < cost
                    or other.nights > nights
                    or other.mask != mask
                    or (pool and other.first > first)
                ):
                    return
                ties += 1
        if ties >= self.top:
            return
        group[:] = [
            o
            for o in group
            if not (
                cost <= o.cost
                and nights >= o.nights
                and mask & o.mask == o.mask
                and (not pool or first >= o.first)
                and (
                    cost < o.cost
                    or nights > o.nights
                    or mask != o.mask
                    or (pool and first > o.first)
                )
            )
        ]
        group.append(label)
        self._finish(label, node)

    def _key(self, label: _Label) -> tuple[int, int, int]:
        """What labels at a node must share to be compared.

        The count of Sailings (when a bound or minimum makes it matter), the start day
        (when the key or a days bound reads it and a later one is not simply better),
        and the ship it arrived on when that ship could leave early (`min_connect`).
        The must-visit mask and a better start day compare inside the group instead.
        """
        spec = self.spec
        legs = label.legs
        count = legs if spec.max_sailings is not None else min(legs, spec.min_sailings)
        ship = label.edge.ship
        return (
            count,
            label.first if self.by_first and not self.pool_first else 0,
            ship if ship in self.exempt(label.edge.end) else 0,
        )

    def _finish(self, label: _Label, node: int) -> None:
        """Record the Journey a label makes when it ends where one may end."""
        port = node >> _SHIFT
        arrival = node & _DAY
        if not self.spec.finishes(port, label.legs, label.mask, arrival - label.first):
            return
        key = self.objective.rank(label.cost, label.nights, label.first, arrival)
        self.results.add(key, label, self.ends.get(port, 0.0))

    def _step(
        self,
        parent: _Label | None,
        edge: _Edge,
        transfer: tuple[float, int],
        first: int,
    ) -> None:
        """Take `edge` after `parent` (None for the first Sailing), if bounds allow."""
        spec = self.spec
        mask = (parent.mask if parent else 0) | edge.bits
        tail = self.tails[edge.end][self.full & ~mask]
        if tail is None:
            return  # no way on from here touches every must-visit entry
        cost = edge.price
        if parent is not None:
            cost += parent.cost + spec.ashore_cost * (edge.depart - parent.edge.arrive)
        legs = (parent.legs if parent else 0) + 1
        deadline = self.deadline(first)
        if (
            edge.arrive > deadline
            or tail.arrival > deadline
            or (spec.budget is not None and cost + tail.cost > spec.budget)
            or (spec.max_sailings is not None and legs > spec.max_sailings)
        ):
            return
        nights = edge.nights + (parent.nights if parent else 0)
        if self._beaten(cost, nights, first, tail):
            return
        label = _Label(cost, nights, legs, first, mask, parent, edge, *transfer)
        self._add(label, self._key(label))

    def _lone(self, edge: _Edge, transfer: tuple[float, int], first: int) -> None:
        """A filler Sailing that is the whole Journey, if it fits the bounds."""
        spec = self.spec
        if (
            edge.arrive > self.deadline(first)
            or (spec.budget is not None and edge.price > spec.budget)
            or (spec.max_sailings is not None and spec.max_sailings < 1)
        ):
            return
        label = _Label(
            edge.price, edge.nights, 1, first, edge.bits, None, edge, *transfer
        )
        self._finish(label, edge.end)

    def seed(self) -> None:
        """The first Sailings: from the start Port or a start Transfer away, in the window."""
        spec = self.spec
        for near, km in self.start_nb(spec.start_port):
            transfer = (km, spec.start_port)
            for day in range(self.first_lo, self.first_hi + 1):
                slot = (near << _SHIFT) | day
                for edge in self.live(slot):
                    self._step(None, edge, transfer, day)
                if spec.no_filler:
                    for edge in self.slots.get(slot, ()):
                        if edge.filler:
                            self._lone(edge, transfer, day)

    def _options(
        self, port: int, day: int
    ) -> list[tuple[_Edge, tuple[float, int], bool]]:
        """The Sailings that may follow arriving at (`port`, `day`).

        Each comes with the Transfer taken (km, Port left), and whether only
        the ship the label arrived on may take it: a Sailing from this Port before
        `min_connect` is up.
        """
        spec = self.spec
        found: list[tuple[_Edge, tuple[float, int], bool]] = []
        last = min(day + spec.max_ashore, self.horizon)
        for near, km in self.neighbors(port):
            same_port = near == port
            for t in range(day + spec.ashore_before(not same_port), last + 1):
                early = same_port and t < day + spec.min_connect
                found.extend(
                    (edge, (km, port), early)
                    for edge in self.live((near << _SHIFT) | t)
                )
        return found

    def sweep_forward(self, order: list[int]) -> None:
        """Extend the labels node by node in time order."""
        for node in order:
            by_key = self.labels.pop(node, None)
            if not by_key:
                continue
            options = self._options(node >> _SHIFT, node & _DAY)
            if not options:
                continue
            for group in by_key.values():
                for label in group:
                    if self._beaten(
                        label.cost,
                        label.nights,
                        label.first,
                        self.tails[node][self.full & ~label.mask],
                    ):
                        continue
                    for edge, transfer, early in options:
                        if early and edge.ship != label.edge.ship:
                            continue
                        self._step(label, edge, transfer, label.first)

    # --- the answer ------------------------------------------------------------

    def journey(self, label: _Label, end_km: float) -> Journey:
        """Rebuild a Journey from its label chain, tagging each Transfer."""
        legs: list[Departure] = []
        at: _Label | None = label
        while at is not None:
            dep = at.edge.dep
            if at.km:
                name = self.start_name if at.parent is None else self.name
                dep = replace(dep, transfer_km=at.km, transfer_from=name(at.via))
            legs.append(dep)
            at = at.parent
        legs.reverse()
        port = legs[-1].end_port
        end_name = self.spec.end_names.get(port, self.spec.end_name)
        return Journey(
            tuple(legs), end_km, end_name if end_km else "", self.spec.ashore_cost
        )

    def run(self) -> list[Journey]:
        """Sweep back, seed, sweep forward, and return the best Journeys ranked."""
        self.load()
        order = self.sweep_back()
        self.seed()
        self.sweep_forward(order)
        self.results.trim()
        journeys = [self.journey(label, km) for _, label, km in self.results.found]
        return rank_journeys(journeys, self.objective.key, self.top)


def find_journeys(
    spec: JourneySpec,
    source: DepartureSource,
    start_source: DepartureSource | None = None,
    *,
    objective: Objective = COST_PER_NIGHT,
    top: int = DEFAULT_TOP,
) -> list[Journey]:
    """The best `top` Journeys the bounds allow, ranked by `objective`.

    Args:
        spec: The search.
        source: Where Sailings come from; a `ReachSource` adds mid-Journey Transfers.
        start_source: How the first Sailing's Port may differ from the start Port (a
            `ReachSource` with the start reach); defaults to `source`.
        objective: What better means; the #1 Journey is exact for every objective.
        top: How many Journeys to return.

    Returns:
        At most `top` Journeys, best first.
    """
    if not spec.revisit:
        found = find_journeys_exact(
            spec, source, start_source, by_first=objective.uses_first
        )
        return rank_journeys(found, objective.key, top)
    return _Search(spec, source, start_source or source, objective, top).run()
