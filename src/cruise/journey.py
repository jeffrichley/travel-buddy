"""Journey types and seams. Pure, no I/O.

- `Departure`, `JourneySpec` and `Journey` are the vocabulary.
- Edges come from a `DepartureSource`: `between` hands over every available Sailing of a
  date range in one read (the graph engine), `departures` those leaving one Port (the
  oracle DP). `ReachSource` wraps one to add Transfers: Sailings from every Port within
  reach, tagged with km.
- An `Objective` says what better means: its ranking key, plus an optimistic key for a
  partial Journey, which lets the engine cut what cannot reach the top.

The engines: `journey_graph.find_journeys` (time-expanded graph) and `journey_dp` (the
label-setting DP, for `--no-revisit` and as the test oracle).
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import NamedTuple, Protocol

from cruise.detail import Package


class Call(NamedTuple):
    """A port of call: the Port (aliases merged) and the itinerary's name for it."""

    port: int
    name: str


@dataclass(frozen=True)
class Departure:
    """One priced, available Sailing, ready to chain.

    Attributes:
        sailing_id: Store id.
        start_port: The Port it departs from (aliases already merged).
        end_port: The Port it ends in (aliases already merged).
        depart: Departure date.
        nights: Nights aboard (the whole package for a Cruisetour).
        price: Price per person, USD, in the cabin below.
        line: Cruise line.
        ship_name: Ship.
        start_port_name: Departs-from label.
        end_port_name: Ends-in label.
        resident: Whether the row carries a Resident Rate tag.
        standard_price: The standard price beside a resident one (known after verify).
        package: The Cruisetour split, once the detail page was read.
        transfer_km: Km of the Transfer taken just before this Sailing (0 = none).
        transfer_from: Name of the Port that Transfer left, when there was one.
        cabin: The cabin class the price is for ("" when a saved snapshot predates it).
        calls: The ports of call of a stored itinerary; empty when none is stored.
        met: Ports of call that were a Journey's first contact with a must-visit entry
            (names; set on the Journeys found, not on Sailings).
    """

    sailing_id: int
    start_port: int
    end_port: int
    depart: date
    nights: int
    price: int
    line: str
    ship_name: str
    start_port_name: str
    end_port_name: str
    resident: bool = False
    standard_price: int | None = None
    package: Package | None = None
    transfer_km: float = 0.0
    transfer_from: str = ""
    cabin: str = ""
    calls: tuple[Call, ...] = ()
    met: tuple[str, ...] = ()

    @property
    def arrive(self) -> date:
        """Departure plus nights."""
        return self.depart + timedelta(days=self.nights)

    @property
    def ship(self) -> tuple[str, str]:
        """The ship, by line and name."""
        return (self.line, self.ship_name)

    def is_change_from(self, prev: "Departure") -> bool:
        """Whether this Sailing after `prev` is a change of ship or of Port.

        Staying on the same ship from the Port it ended in is not a change; anything
        else (another ship, or a Transfer to another Port) is, and needs `min_connect`.
        """
        return self.start_port != prev.end_port or self.ship != prev.ship


class DepartureSource(Protocol):
    """Where the DP gets Sailings from."""

    def prefetch(self, requests: list[tuple[int, date, date]]) -> None:
        """Get ready for `departures` calls: (port, earliest, latest departure)."""
        ...

    def between(self, lo: date, hi: date) -> list[Departure]:
        """Every available Sailing departing on `lo..hi` inclusive, from any Port."""
        ...

    def departures(self, port: int, lo: date, hi: date) -> list[Departure]:
        """Available Sailings leaving `port` on `lo..hi` inclusive."""
        ...


class ReachSource:
    """A `DepartureSource` that adds Transfers: Sailings from any Port within reach.

    `departures(port, ...)` returns the inner source's Sailings from every Port within
    reach of `port`, each tagged with the km of the Transfer it needs. `prefetch` asks
    the inner source for every such Port, so fetching widens with reach.
    """

    def __init__(
        self,
        inner: DepartureSource,
        neighbors: Callable[[int], list[tuple[int, float]]],
        name: Callable[[int], str],
    ) -> None:
        """Wrap `inner`.

        Args:
            inner: Where exact-Port Sailings come from.
            neighbors: Port to (Port, km) pairs within reach, itself first at 0 km.
            name: Port id to its display name.
        """
        self._inner = inner
        self._neighbors = neighbors
        self._name = name

    def neighbors(self, port: int) -> list[tuple[int, float]]:
        """The Ports a Transfer from `port` may leave from, itself first at 0 km."""
        return self._neighbors(port)

    def name(self, port: int) -> str:
        """The display name of a Port."""
        return self._name(port)

    def between(self, lo: date, hi: date) -> list[Departure]:
        """Every Sailing on `lo..hi`, untagged (the engine tags Transfers itself)."""
        return self._inner.between(lo, hi)

    def prefetch(self, requests: list[tuple[int, date, date]]) -> None:
        """Prefetch every Port within reach of each requested Port."""
        spans: dict[int, tuple[date, date]] = {}
        for port, lo, hi in requests:
            for near, _ in self._neighbors(port):
                old = spans.get(near)
                spans[near] = (
                    (lo, hi) if old is None else (min(old[0], lo), max(old[1], hi))
                )
        self._inner.prefetch([(p, lo, hi) for p, (lo, hi) in sorted(spans.items())])

    def departures(self, port: int, lo: date, hi: date) -> list[Departure]:
        """Sailings leaving `port` or any Port within reach of it."""
        out: list[Departure] = []
        for near, km in self._neighbors(port):
            found = self._inner.departures(near, lo, hi)
            if km:
                found = [
                    replace(d, transfer_km=km, transfer_from=self._name(port))
                    for d in found
                ]
            out.extend(found)
        return out


def neighbors_of(source: DepartureSource) -> Callable[[int], list[tuple[int, float]]]:
    """The Ports a Transfer from a Port may leave from: the source's, or the Port alone."""
    if isinstance(source, ReachSource):
        return source.neighbors
    return lambda port: [(port, 0.0)]


def is_filler(
    dep: Departure, neighbors: Callable[[int], list[tuple[int, float]]]
) -> bool:
    """Whether a Sailing goes nowhere: it ends at its start Port or within Transfer reach."""
    return any(near == dep.end_port for near, _ in neighbors(dep.start_port))


MAX_VISIT = 8  # must-visit entries a Journey search takes
DEFAULT_MIN_CONNECT = 1  # days before a change of ship or Port


@dataclass(frozen=True)
class JourneySpec:
    """What to find. An end bound (`latest_arrival` or `max_days`) is required.

    Attributes:
        start_port: Start Port (alias-resolved).
        end_port: End Port, or None for anywhere.
        window_from: Earliest first departure.
        window_to: Latest first departure.
        latest_arrival: The last Sailing must end by this date.
        max_days: First departure to last arrival, at most.
        min_days: First departure to last arrival, at least.
        min_sailings: Fewest Sailings.
        max_sailings: Most Sailings, or None.
        budget: Most total price per person, or None.
        min_ashore: Fewest days ashore between Sailings.
        max_ashore: Most days ashore between Sailings.
        min_connect: Fewest days between arriving and the next departure when the next
            Sailing is on another ship or leaves from another Port; the larger of this
            and `min_ashore` applies then. Not before the first Sailing or after the
            last. 0 allows a same-day change.
        revisit: Whether a Port may appear twice (home at the end excepted).
        end_ports: Every Port that counts as the end when there are several (a country
            or a list); empty means `end_port` alone. `end_port` is the first of them.
        end_within: Ports that count as the end, each with its km from the nearest end
            Port; empty means only `end_port` itself.
        end_name: Display name of `end_port`, for the final Transfer.
        end_names: Per end-within Port, the name of the end Port its Transfer goes to.
        ashore_cost: Dollars per person per day ashore between Sailings, added to the
            Journey's total (so to every ranking and to `budget`); 0 or more.
        no_filler: Drop every filler Sailing (`is_filler`) unless it is the Journey's
            only one.
        visit: Must-visit entries; each is the set of Ports (aliases merged) of which a
            Journey must touch any one. A Port is touched when a Sailing starts or ends
            there, or calls there (when its itinerary is stored). At most `MAX_VISIT`
            entries.
    """

    start_port: int
    end_port: int | None
    window_from: date
    window_to: date
    latest_arrival: date | None = None
    max_days: int | None = None
    min_days: int = 0
    min_sailings: int = 1
    max_sailings: int | None = None
    budget: int | None = None
    min_ashore: int = 0
    max_ashore: int = 7
    min_connect: int = DEFAULT_MIN_CONNECT
    revisit: bool = True
    ashore_cost: int = 0
    no_filler: bool = False
    end_ports: tuple[int, ...] = ()
    end_within: Mapping[int, float] = field(default_factory=dict)
    end_name: str = ""
    end_names: Mapping[int, str] = field(default_factory=dict)
    visit: tuple[frozenset[int], ...] = ()

    def __post_init__(self) -> None:
        """Insist on an end bound and a sane number of must-visit entries."""
        if self.latest_arrival is None and self.max_days is None:
            raise ValueError("a Journey search needs latest_arrival or max_days")
        if self.ashore_cost < 0:
            raise ValueError("ashore_cost must be 0 or more")
        if len(self.visit) > MAX_VISIT:
            raise ValueError(f"at most {MAX_VISIT} must-visit entries")

    def ashore_before(self, change: bool) -> int:
        """Fewest days ashore before a Sailing: `min_connect` too when it is a change."""
        return max(self.min_ashore, self.min_connect) if change else self.min_ashore

    def visit_bits(self) -> dict[int, int]:
        """Per Port, the bits of the must-visit entries it satisfies."""
        bits: dict[int, int] = {}
        for index, ports in enumerate(self.visit):
            for port in ports:
                bits[port] = bits.get(port, 0) | (1 << index)
        return bits

    def touched(self, dep: Departure, bits: dict[int, int] | None = None) -> int:
        """The must-visit entries a Sailing touches: its two Ports and its ports of call.

        Args:
            dep: The Sailing.
            bits: `visit_bits()` when the caller already has it.
        """
        found = self.visit_bits() if bits is None else bits
        touched = found.get(dep.start_port, 0) | found.get(dep.end_port, 0)
        for call in dep.calls:
            touched |= found.get(call.port, 0)
        return touched

    def name_calls(self, journey: "Journey") -> "Journey":
        """`journey` with each must-visit entry's port of call named, where one met it.

        An entry is met at the first Sailing, in order, that starts there, calls there
        or ends there. When that is a call, the stop's name goes on the Sailing's `met`.
        A call at the Sailing's own start or end Port is that Port, not a call.
        """
        met: dict[int, list[str]] = {}
        for entry in self.visit:
            for index, leg in enumerate(journey.legs):
                if leg.start_port in entry:
                    break
                call = next(
                    (
                        name
                        for port, name in leg.calls
                        if port in entry and port not in (leg.start_port, leg.end_port)
                    ),
                    None,
                )
                if call is not None:
                    named = met.setdefault(index, [])
                    if call not in named:  # one stop may meet several entries
                        named.append(call)
                    break
                if leg.end_port in entry:
                    break
        if not met:
            return journey
        legs = tuple(
            replace(leg, met=tuple(met[i])) if i in met else leg
            for i, leg in enumerate(journey.legs)
        )
        return replace(journey, legs=legs)

    @property
    def visit_full(self) -> int:
        """The mask of a Journey that touched every must-visit entry."""
        return (1 << len(self.visit)) - 1

    def finishes(self, port: int, legs: int, mask: int, days: int) -> bool:
        """Whether a chain ending at `port` is a Journey: the one end check both engines use.

        Args:
            port: Where the last Sailing ends.
            legs: Sailings so far.
            mask: Must-visit entries touched so far.
            days: First departure to last arrival.
        """
        return (
            (self.end_port is None or port in ends_of(self))
            and legs >= self.min_sailings
            and mask == self.visit_full
            and days >= self.min_days
        )


@dataclass(frozen=True)
class Journey:
    """A chain of Sailings.

    `ashore_rate` is dollars per person per day ashore between Sailings; it makes
    `ashore_cost` and so `cost`. Cost per night is that total over nights aboard.
    """

    legs: tuple[Departure, ...]
    end_transfer_km: float = 0.0
    end_name: str = ""
    ashore_rate: int = 0

    @property
    def transfer_km(self) -> float:
        """Total km of Transfers, including the one to the end Port."""
        return sum(leg.transfer_km for leg in self.legs) + self.end_transfer_km

    @property
    def sailings_cost(self) -> int:
        """Price per person of the Sailings alone."""
        return sum(leg.price for leg in self.legs)

    @property
    def ashore_cost(self) -> int:
        """What the days ashore between Sailings cost per person."""
        return self.ashore_rate * sum(self.days_ashore)

    @property
    def cost(self) -> int:
        """Total per person: Sailings plus days ashore."""
        return self.sailings_cost + self.ashore_cost

    @property
    def nights(self) -> int:
        """Nights aboard (days ashore excluded)."""
        return sum(leg.nights for leg in self.legs)

    @property
    def cost_per_night(self) -> float:
        """Total (days ashore included) over nights aboard."""
        return self.cost / self.nights

    @property
    def first_departure(self) -> date:
        """When the first Sailing leaves."""
        return self.legs[0].depart

    @property
    def arrival(self) -> date:
        """When the last Sailing ends."""
        return self.legs[-1].arrive

    @property
    def total_days(self) -> int:
        """First departure to last arrival."""
        return (self.arrival - self.first_departure).days

    @property
    def days_ashore(self) -> list[int]:
        """Days between each arrival and the next departure."""
        return [
            (nxt.depart - prev.arrive).days
            for prev, nxt in zip(self.legs, self.legs[1:], strict=False)
        ]

    @property
    def has_resident(self) -> bool:
        """Whether any Sailing is on a Resident Rate."""
        return any(leg.resident for leg in self.legs)


RankKey = Callable[[Journey], tuple[float, ...]]


def cost_per_night(journey: Journey) -> tuple[float, ...]:
    """The default ranking: cost per night, ties by total price."""
    return (journey.cost_per_night, float(journey.cost))


def rank_journeys(
    journeys: list[Journey], key: RankKey = cost_per_night, top: int | None = None
) -> list[Journey]:
    """Sort by `key` ascending and keep the first `top` (all when None)."""
    ranked = sorted(journeys, key=key)
    return ranked if top is None else ranked[:top]


def ends_of(spec: JourneySpec) -> Mapping[int, float]:
    """The Ports that end a Journey, with their km from the end Port."""
    if spec.end_port is None:
        return {}
    return spec.end_within or {spec.end_port: 0.0}


class Tail(NamedTuple):
    """The best any completion of a partial Journey can do.

    Attributes:
        cost: Least price a completion adds.
        nights: Most nights a completion adds.
        arrival: Earliest arrival (date ordinal) of a completion.
        bits: Must-visit entries some completion touches (the union over completions).
    """

    cost: int
    nights: int
    arrival: int
    bits: int = 0


class Objective:
    """What a better Journey is: a strategy the engine and the report share.

    `rank` is the ranking key (lower is better) of a Journey with these totals. `bound`
    is a key no completion of a partial Journey can beat; the engine drops a partial
    Journey whose bound is already worse than the best results it holds.
    """

    name = ""
    uses_first = (
        False  # whether the key reads the first departure (fastest and earliest do)
    )

    def rank(
        self, cost: int, nights: int, first: int, arrival: int
    ) -> tuple[float, ...]:
        """Ranking key from totals; `first` and `arrival` are date ordinals."""
        raise NotImplementedError

    def bound(
        self, so_far: tuple[int, int, int], tail: Tail, cap_nights: int
    ) -> tuple[float, ...]:
        """A key at least as good as any completion's.

        Args:
            so_far: Price, nights and first departure (ordinal) of the partial Journey.
            tail: The best its completions can add.
            cap_nights: Most nights the whole Journey can have (the days it may span).
        """
        raise NotImplementedError

    def key(self, journey: Journey) -> tuple[float, ...]:
        """Ranking key of a Journey."""
        return self.rank(
            journey.cost,
            journey.nights,
            journey.first_departure.toordinal(),
            journey.arrival.toordinal(),
        )


class CostPerNight(Objective):
    """Lowest cost per night, ties by total price (the default)."""

    name = "cost-per-night"

    def rank(
        self,
        cost: int,
        nights: int,
        first: int,  # noqa: ARG002
        arrival: int,  # noqa: ARG002
    ) -> tuple[float, ...]:
        """Cost over nights, then cost."""
        return (cost / nights, float(cost))

    def bound(
        self, so_far: tuple[int, int, int], tail: Tail, cap_nights: int
    ) -> tuple[float, ...]:
        """Least cost over most nights."""
        cost, nights, _ = so_far
        most = min(nights + tail.nights, cap_nights)
        return ((cost + tail.cost) / max(most, 1), 0.0)


class Cheapest(Objective):
    """Lowest total price, ties by cost per night."""

    name = "cheapest"

    def rank(
        self,
        cost: int,
        nights: int,
        first: int,  # noqa: ARG002
        arrival: int,  # noqa: ARG002
    ) -> tuple[float, ...]:
        """Cost, then cost per night."""
        return (float(cost), cost / nights)

    def bound(
        self,
        so_far: tuple[int, int, int],
        tail: Tail,
        cap_nights: int,  # noqa: ARG002
    ) -> tuple[float, ...]:
        """Least cost."""
        return (float(so_far[0] + tail.cost), 0.0)


class Fastest(Objective):
    """Fewest total days (first departure to last arrival), ties by lower price."""

    name = "fastest"
    uses_first = True

    def rank(
        self,
        cost: int,
        nights: int,  # noqa: ARG002
        first: int,
        arrival: int,
    ) -> tuple[float, ...]:
        """Days from first departure, then cost."""
        return (float(arrival - first), float(cost))

    def bound(
        self,
        so_far: tuple[int, int, int],
        tail: Tail,
        cap_nights: int,  # noqa: ARG002
    ) -> tuple[float, ...]:
        """Days to the earliest arrival, then the least price."""
        return (float(tail.arrival - so_far[2]), float(so_far[0] + tail.cost))


class Earliest(Objective):
    """Earliest final arrival, ties by fewest total days."""

    name = "earliest"
    uses_first = True

    def rank(
        self,
        cost: int,  # noqa: ARG002
        nights: int,  # noqa: ARG002
        first: int,
        arrival: int,
    ) -> tuple[float, ...]:
        """Arrival, then days from first departure."""
        return (float(arrival), float(arrival - first))

    def bound(
        self,
        so_far: tuple[int, int, int],
        tail: Tail,
        cap_nights: int,  # noqa: ARG002
    ) -> tuple[float, ...]:
        """Earliest arrival."""
        return (float(tail.arrival), float(tail.arrival - so_far[2]))


class Longest(Objective):
    """Most nights aboard, ties by lower price."""

    name = "longest"

    def rank(
        self,
        cost: int,
        nights: int,
        first: int,  # noqa: ARG002
        arrival: int,  # noqa: ARG002
    ) -> tuple[float, ...]:
        """Negative nights, then cost."""
        return (float(-nights), float(cost))

    def bound(
        self, so_far: tuple[int, int, int], tail: Tail, cap_nights: int
    ) -> tuple[float, ...]:
        """Most nights."""
        return (float(-min(so_far[1] + tail.nights, cap_nights)), 0.0)


COST_PER_NIGHT = CostPerNight()
OBJECTIVES: dict[str, Objective] = {
    o.name: o for o in (COST_PER_NIGHT, Cheapest(), Fastest(), Earliest(), Longest())
}
DEFAULT_RANK = COST_PER_NIGHT.name


def objective_named(name: str) -> Objective:
    """The objective called `name` (`--rank`).

    Raises:
        ValueError: There is none; the message lists the choices.
    """
    found = OBJECTIVES.get(name)
    if found is None:
        raise ValueError(f"rank must be one of {', '.join(OBJECTIVES)}, not {name!r}")
    return found
