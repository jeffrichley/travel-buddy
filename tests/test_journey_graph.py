"""The graph engine against the label-setting DP and a brute-force walk."""

import random
from dataclasses import replace
from datetime import timedelta

import pytest

from cruise.journey import (
    OBJECTIVES,
    Departure,
    Journey,
    JourneySpec,
    ReachSource,
    ends_of,
    is_filler,
    neighbors_of,
    objective_named,
    rank_journeys,
)
from cruise.journey_dp import find_journeys_exact as find_dp
from cruise.journey_graph import find_journeys
from test_journey import D0, FakeSource, dep, reach, spec

RANKS = list(OBJECTIVES)


def walk(
    s: JourneySpec,
    source: ReachSource | FakeSource,
    start: ReachSource | FakeSource | None = None,
) -> list[Journey]:
    """Every Journey the spec allows, by brute force (no pruning at all)."""
    out: list[Journey] = []
    ends = ends_of(s)
    near = neighbors_of(source)

    def go(legs: tuple[Departure, ...], port: int, lo, hi) -> None:
        for d in (source if legs else start or source).departures(port, lo, hi):
            if legs:  # a change of ship or Port needs `min_connect` days
                change = d.start_port != legs[-1].end_port or d.ship != legs[-1].ship
                need = max(s.min_ashore, s.min_connect) if change else s.min_ashore
                if (d.depart - legs[-1].arrive).days < need:
                    continue
            filler = s.no_filler and is_filler(d, near)
            if filler and legs:
                continue  # only a lone Sailing may be filler
            chain = (*legs, d)
            first = chain[0].depart
            if (
                (s.latest_arrival and d.arrive > s.latest_arrival)
                or (s.max_days is not None and (d.arrive - first).days > s.max_days)
                or (
                    s.budget is not None
                    and Journey(chain, ashore_rate=s.ashore_cost).cost > s.budget
                )
                or (s.max_sailings is not None and len(chain) > s.max_sailings)
            ):
                continue
            touched = {p for leg in chain for p in (leg.start_port, leg.end_port)}
            if (
                (s.end_port is None or d.end_port in ends)
                and len(chain) >= s.min_sailings
                and all(entry & touched for entry in s.visit)
            ):
                km = ends.get(d.end_port, 0.0)
                name = s.end_names.get(d.end_port, s.end_name)
                j = Journey(chain, km, name if km else "", s.ashore_cost)
                if j.total_days >= s.min_days:
                    out.append(j)
            if filler:
                continue
            window_hi = d.arrive + timedelta(days=s.max_ashore)
            go(chain, d.end_port, d.arrive + timedelta(days=s.min_ashore), window_hi)

    go((), s.start_port, s.window_from, s.window_to)
    return out


def world(rng: random.Random) -> list[Departure]:
    return [
        dep(
            rng.randint(1, 3) if i % 3 else 1,
            rng.randint(1, 3),
            rng.randint(0, 16) if i % 3 else rng.randint(0, 5),
            rng.randint(1, 4),
            rng.randint(1, 20) * 100,
            ship=rng.choice("ABC"),
        )
        for i in range(rng.randint(14, 30))
    ]


def random_spec(rng: random.Random) -> JourneySpec:
    latest = rng.choice([None, D0 + timedelta(days=rng.randint(12, 28))])
    return spec(
        end_port=rng.choice([None, 1, 2, 3]),
        window_to=D0 + timedelta(days=rng.randint(0, 6)),
        latest_arrival=latest,
        max_days=rng.choice([8, 14, 20]) if latest is None else rng.choice([None, 14]),
        min_days=rng.choice([0, 0, 0, 6, 10]),
        min_sailings=rng.choice([1, 1, 2]),
        max_sailings=rng.choice([None, None, 2, 3]),
        budget=rng.choice([None, None, 1500, 3000, 5000]),
        min_ashore=rng.choice([0, 0, 1]),
        max_ashore=rng.choice([0, 2, 7]),
        min_connect=rng.choice([0, 1, 1, 2]),
        ashore_cost=rng.choice([0, 0, 25, 150, 400]),
        no_filler=rng.random() < 0.5,
        visit=tuple(
            frozenset(rng.sample([1, 2, 3], rng.randint(1, 2)))
            for _ in range(rng.choice([0, 0, 1, 2, 3]))
        ),
    )


def best(journeys: list[Journey], rank: str) -> tuple[float, ...] | None:
    keys = [objective_named(rank).key(j) for j in journeys]
    return min(keys) if keys else None


TOPS = [1, 3, 20]


def dp_best(
    s: JourneySpec, source, start, rank: str, top: int | None = None
) -> tuple[float, ...] | None:
    """The old DP's best key for an objective, ranked the way the CLI ranks it."""
    objective = objective_named(rank)
    found = find_dp(s, source, start, by_first=objective.uses_first)
    return best(rank_journeys(found, objective.key, top), rank)


def check_found(found, everything, rank: str, top: int) -> None:
    """The engine's answer is real, ranked, capped, and its #1 is the true best."""
    key = objective_named(rank).key
    assert len(found) <= top
    assert [key(j) for j in found] == sorted(key(j) for j in found)
    assert {tuple(x.sailing_id for x in j.legs) for j in found} <= {
        tuple(x.sailing_id for x in j.legs) for j in everything
    }
    assert best(found, rank) == best(everything, rank)


@pytest.mark.parametrize("seed", range(120))
@pytest.mark.parametrize("rank", RANKS)
def test_number_one_is_exact_for_every_objective(seed, rank):
    rng = random.Random(seed)
    deps = world(rng)
    s = random_spec(rng)
    source = FakeSource(deps)
    everything = walk(s, source)
    for top in TOPS:
        found = find_journeys(s, source, objective=objective_named(rank), top=top)
        check_found(found, everything, rank, top)
    assert dp_best(s, source, None, rank) == best(everything, rank)
    assert dp_best(s, source, None, rank, 1) == best(everything, rank)


@pytest.mark.parametrize("seed", range(80))
@pytest.mark.parametrize("rank", RANKS)
def test_number_one_is_exact_when_several_must_visits_prune_by_need(seed, rank):
    """Visit-heavy searches, where a start day pools and a visit set may dominate."""
    rng = random.Random(5000 + seed)
    deps = world(rng) + world(rng)
    s = replace(
        random_spec(rng),
        min_days=0,
        visit=tuple(
            frozenset(rng.sample([1, 2, 3], rng.randint(1, 2)))
            for _ in range(rng.randint(2, 4))
        ),
    )
    source = FakeSource(deps)
    everything = walk(s, source)
    for top in TOPS:
        found = find_journeys(s, source, objective=objective_named(rank), top=top)
        check_found(found, everything, rank, top)


def test_a_later_start_with_the_same_totals_beats_an_earlier_one_for_fastest():
    """Two starts reach one node at the same price; the later start is the shorter trip."""
    deps = [
        dep(1, 2, 0, 3, 500),
        dep(1, 2, 2, 3, 500),
        dep(2, 3, 6, 2, 300),
    ]
    s = spec(window_to=D0 + timedelta(days=3), max_days=12, max_ashore=5, end_port=3)
    found = find_journeys(s, FakeSource(deps), objective=objective_named("fastest"))
    assert found[0].legs[0].depart == D0 + timedelta(days=2)
    assert found[0].total_days == 6


def start_near(port: int) -> list[tuple[int, float]]:
    """A start reach unlike the mid-Journey one: other Ports, other distances."""
    far = {1: 4, 2: 5, 4: 1, 5: 2}
    return [(port, 0.0), *([(far[port], 50.0)] if port in far else [])]


def with_end_reach(s: JourneySpec, rng: random.Random) -> JourneySpec:
    """Add end Ports within reach of the end Port (Transfers after the last Sailing)."""
    if s.end_port is None or rng.random() < 0.4:
        return s
    others = rng.sample([p for p in (4, 5, 6) if p != s.end_port], 2)
    return replace(
        s,
        end_within={s.end_port: 0.0, **{p: 99.0 for p in others}},
        end_names={p: f"P{s.end_port}" for p in others},
    )


@pytest.mark.parametrize("seed", range(60))
@pytest.mark.parametrize("rank", RANKS)
@pytest.mark.parametrize("starts", ["same", "exact", "own"])
def test_number_one_is_exact_with_transfers(seed, rank, starts):
    rng = random.Random(1000 + seed)
    deps = [
        dep(
            rng.choice([1, 1, 2, 3, 5, 6]),
            rng.choice([1, 2, 3, 5, 6, 7]),
            *rest,
            ship=rng.choice("AB"),
        )
        for rest in (
            (rng.randint(0, 14), rng.randint(1, 4), rng.randint(1, 15) * 100)
            for _ in range(rng.randint(10, 24))
        )
    ]
    s = with_end_reach(random_spec(rng), rng)
    plain = FakeSource(deps)
    source = reach(plain)
    start = {
        "same": source,
        "exact": plain,
        "own": ReachSource(plain, start_near, str),
    }[starts]
    everything = walk(s, source, start)
    for top in TOPS:
        found = find_journeys(
            s, source, start, objective=objective_named(rank), top=top
        )
        check_found(found, everything, rank, top)
    assert dp_best(s, source, start, rank) == best(everything, rank)


def test_results_are_ranked_and_capped_at_top():
    deps = [dep(1, 1, d, 2, 100 + d) for d in range(0, 20, 2)]
    s = spec(window_to=D0 + timedelta(days=4), max_ashore=2)
    found = find_journeys(s, FakeSource(deps), top=5)
    assert len(found) == 5
    assert found == sorted(found, key=objective_named("cost-per-night").key)


def test_two_six_day_stops_fit_under_a_seven_day_max_but_an_eight_day_stop_does_not():
    a = dep(1, 2, 0, 3, 300)
    b = dep(2, 3, 9, 3, 300)  # 6 ashore
    c = dep(3, 4, 18, 3, 300)  # 6 ashore, 15 days in total from the start
    far = dep(3, 5, 20, 3, 300)  # 8 ashore after b
    found = find_journeys(spec(end_port=4, max_ashore=7), FakeSource([a, b, c, far]))
    assert [len(j.legs) for j in found] == [3]
    assert found[0].days_ashore == [6, 6]
    assert (
        find_journeys(spec(end_port=5, max_ashore=7), FakeSource([a, b, c, far])) == []
    )


def test_a_same_day_transfer_and_a_zero_day_stop_chain_in_order():
    a = dep(1, 2, 0, 2, 200)
    b = dep(6, 3, 2, 2, 200)  # same day as a ends, from a Port 120 km from 2
    c = dep(3, 4, 4, 2, 200)  # no days ashore
    found = find_journeys(
        spec(end_port=4, min_connect=0),
        reach(FakeSource([a, b, c])),
        objective=objective_named("fastest"),
    )
    assert [len(j.legs) for j in found] == [3]
    assert found[0].days_ashore == [0, 0]
    assert [leg.transfer_km for leg in found[0].legs] == [0.0, 120.0, 0.0]


def test_a_cheaper_start_day_is_found_when_the_budget_rules_out_the_first():
    cheap = dep(1, 2, 3, 5, 500)
    dear = dep(1, 2, 0, 5, 900)
    s = spec(end_port=2, budget=600, window_to=D0 + timedelta(days=5))
    found = find_journeys(
        s, FakeSource([cheap, dear]), objective=OBJECTIVES["cheapest"]
    )
    assert [j.legs[0].sailing_id for j in found] == [cheap.sailing_id]


def test_no_revisit_keeps_the_old_dp():
    a = dep(1, 2, 0, 2, 200)
    b = dep(2, 1, 2, 2, 200)  # back to the start
    c = dep(1, 3, 4, 2, 200)
    s = spec(revisit=False, max_days=20)
    found = find_journeys(s, FakeSource([a, b, c]))
    assert all(len(j.legs) < 3 for j in found)


def test_each_objective_puts_its_own_journey_first():
    short = dep(1, 2, 0, 2, 100)  # $50 a night, cheapest, over first
    long = dep(1, 3, 0, 10, 700)  # $70 a night, most nights
    late = dep(1, 4, 3, 3, 900)  # $300 a night, arrives last
    source = FakeSource([short, long, late])
    s = spec(window_to=D0 + timedelta(days=5), max_days=20)

    def first(rank):
        found = find_journeys(s, source, objective=objective_named(rank))
        return found[0].legs[0].sailing_id

    assert first("cost-per-night") == short.sailing_id
    assert first("cheapest") == short.sailing_id
    assert first("fastest") == short.sailing_id
    assert first("longest") == long.sailing_id


def test_an_unknown_objective_names_the_choices():
    with pytest.raises(
        ValueError, match="cost-per-night, cheapest, fastest, earliest, longest"
    ):
        objective_named("best")


def test_visit_with_no_revisit_uses_the_dp_and_still_filters():
    a = dep(1, 2, 0, 2, 200)
    b = dep(2, 3, 2, 2, 200)
    s = spec(revisit=False, max_days=20, visit=(frozenset({3}),))
    found = find_journeys(s, FakeSource([a, b]))
    assert [len(j.legs) for j in found] == [2]


def test_more_than_eight_visit_entries_is_refused():
    with pytest.raises(ValueError, match="at most 8"):
        spec(visit=tuple(frozenset({n}) for n in range(9)))


# min_connect: a change of ship or Port needs days between arriving and leaving


def both(s: JourneySpec, source, start=None, rank: str = "cost-per-night"):
    """The Journeys (as sailing id chains) the graph and the old DP give."""
    objective = objective_named(rank)
    graph = find_journeys(s, source, start, objective=objective)
    exact = find_dp(s, source, start, by_first=objective.uses_first)
    return (
        sorted(tuple(x.sailing_id for x in j.legs) for j in graph),
        sorted(tuple(x.sailing_id for x in j.legs) for j in exact),
    )


def two_legs(second_day: int, *, ship="A", start=2):
    a = dep(1, 2, 0, 3, 300, ship="A")  # ends in Port 2 on day 3
    b = dep(start, 3, second_day, 3, 300, ship=ship)
    return a, b


@pytest.mark.parametrize("engine", [0, 1])
def test_the_same_ship_from_the_same_port_may_leave_the_day_it_arrives(engine):
    a, b = two_legs(3)
    ids = both(spec(end_port=3), FakeSource([a, b]))[engine]
    assert (a.sailing_id, b.sailing_id) in ids


@pytest.mark.parametrize("engine", [0, 1])
def test_another_ship_the_same_day_is_refused_by_default_and_allowed_at_zero(engine):
    a, b = two_legs(3, ship="B")
    source = FakeSource([a, b])
    assert both(spec(end_port=3), source)[engine] == []
    assert both(spec(end_port=3, min_connect=0), source)[engine] == [
        (a.sailing_id, b.sailing_id)
    ]


@pytest.mark.parametrize("engine", [0, 1])
@pytest.mark.parametrize("connect", [0, 1, 2])
def test_a_change_needs_min_connect_days_and_the_larger_of_it_and_min_ashore(
    engine, connect
):
    for gap in range(0, 4):
        a, b = two_legs(3 + gap, ship="B")
        for ashore in (0, 3):
            s = spec(end_port=3, min_connect=connect, min_ashore=ashore)
            found = both(s, FakeSource([a, b]))[engine]
            assert bool(found) == (gap >= max(connect, ashore)), (gap, ashore)


@pytest.mark.parametrize("engine", [0, 1])
def test_a_same_day_transfer_is_refused_by_default_even_on_the_same_ship(engine):
    a = dep(1, 2, 0, 3, 300, ship="A")
    b = dep(6, 3, 3, 3, 300, ship="A")  # Port 6 is 120 km from Port 2
    source = reach(FakeSource([a, b]))
    assert both(spec(end_port=3), source)[engine] == []
    assert len(both(spec(end_port=3, min_connect=0), source)[engine]) == 1
    late = dep(6, 3, 4, 3, 300, ship="A")
    assert len(both(spec(end_port=3), reach(FakeSource([a, late])))[engine]) == 1


@pytest.mark.parametrize("engine", [0, 1])
def test_neither_the_start_nor_the_end_transfer_needs_a_connection(engine):
    first = dep(5, 2, 0, 3, 300)  # leaves Port 5, 80 km from the start Port 1, day 0
    s = spec(end_port=2, end_within={2: 0.0, 6: 120.0}, end_names={6: "P2"})
    assert len(both(s, reach(FakeSource([first])))[engine]) == 1
    end = dep(1, 6, 0, 3, 300)  # ends in Port 6, 120 km from the end Port 2
    assert len(both(s, reach(FakeSource([end])))[engine]) == 1


@pytest.mark.parametrize("engine", [0, 1])
@pytest.mark.parametrize("rank", RANKS)
def test_the_ship_a_label_arrived_on_is_not_lost_to_a_cheaper_one(engine, rank):
    # Both reach Port 2 on day 3; the cheap one on ship B, the dear one on ship A. Only
    # ship A leaves Port 2 that day, so the dear label has to survive.
    cheap = dep(1, 2, 0, 3, 100, ship="B")
    dear = dep(1, 2, 0, 3, 900, ship="A")
    onward = dep(2, 3, 3, 3, 300, ship="A")
    found = both(spec(end_port=3), FakeSource([cheap, dear, onward]), rank=rank)
    assert found[engine] == [(dear.sailing_id, onward.sailing_id)]


@pytest.mark.parametrize("engine", [0, 1])
def test_back_to_back_sailings_of_one_ship_chain_with_no_days_ashore(engine):
    legs = [dep(1, 1, 3 * n, 3, 300, ship="A") for n in range(3)]
    ids = both(spec(end_port=1, min_sailings=3), FakeSource(legs))[engine]
    assert ids == [tuple(leg.sailing_id for leg in legs)]


def test_fastest_is_fewest_total_days_ties_by_price_and_earliest_is_earliest_arrival():
    long_early = dep(1, 2, 0, 5, 500)  # arrives day 5 after 5 days
    short_late = dep(1, 3, 3, 4, 900)  # arrives day 7 after 4 days
    same_days = dep(1, 4, 6, 4, 400)  # arrives day 10 after 4 days, cheaper
    s = spec(window_to=D0 + timedelta(days=6), max_days=20)
    source = FakeSource([long_early, short_late, same_days])

    def order(rank):
        found = find_journeys(s, source, objective=objective_named(rank))
        return [j.legs[0].sailing_id for j in found]

    assert order("fastest") == [
        same_days.sailing_id,  # 4 days and $400 beats 4 days and $900
        short_late.sailing_id,
        long_early.sailing_id,
    ]
    assert order("earliest") == [
        long_early.sailing_id,
        short_late.sailing_id,
        same_days.sailing_id,
    ]


def test_earliest_breaks_a_tie_on_arrival_by_fewest_total_days():
    early_start = dep(1, 2, 0, 7, 100)
    late_start = dep(1, 3, 3, 4, 900)  # both arrive on day 7
    s = spec(window_to=D0 + timedelta(days=6), max_days=20)
    found = find_journeys(
        s, FakeSource([early_start, late_start]), objective=objective_named("earliest")
    )
    assert found[0].legs[0].sailing_id == late_start.sailing_id


# --ashore-cost and --no-filler


def test_ashore_cost_is_in_the_total_and_cost_per_night_but_not_the_nights():
    a = dep(1, 2, 0, 3, 300)
    b = dep(2, 3, 8, 3, 300)  # 5 days ashore
    s = spec(end_port=3, ashore_cost=100, min_sailings=2)
    for engine in (0, 1):
        found = (find_journeys(s, FakeSource([a, b])), find_dp(s, FakeSource([a, b])))[
            engine
        ]
        j = found[0]
        assert (j.sailings_cost, j.ashore_cost, j.cost) == (600, 500, 1100)
        assert (j.nights, j.cost_per_night) == (6, 1100 / 6)


def test_a_negative_ashore_cost_is_refused():
    with pytest.raises(ValueError, match="ashore_cost"):
        spec(ashore_cost=-1)


@pytest.mark.parametrize("engine", [0, 1])
def test_ashore_cost_can_make_a_dearer_sooner_connection_win(engine):
    first = dep(1, 2, 0, 3, 300)
    late_cheap = dep(2, 3, 10, 3, 200)  # 7 days ashore
    soon_dear = dep(2, 3, 4, 3, 500)  # 1 day ashore
    source = FakeSource([first, late_cheap, soon_dear])
    for rate, winner in ((0, late_cheap), (60, soon_dear)):
        s = spec(end_port=3, ashore_cost=rate, min_sailings=2)
        got = both(s, source, rank="cheapest")[engine]
        assert (first.sailing_id, winner.sailing_id) in got
        top = find_journeys(s, source, objective=objective_named("cheapest"))[0]
        assert top.legs[1].sailing_id == winner.sailing_id


@pytest.mark.parametrize("engine", [0, 1])
def test_the_budget_counts_the_days_ashore(engine):
    a = dep(1, 2, 0, 3, 300)
    b = dep(2, 3, 8, 3, 300)  # 5 days ashore
    source = FakeSource([a, b])
    fits = both(spec(end_port=3, budget=1100, ashore_cost=100), source)[engine]
    assert (a.sailing_id, b.sailing_id) in fits
    over = both(spec(end_port=3, budget=1099, ashore_cost=100), source)[engine]
    assert (a.sailing_id, b.sailing_id) not in over


@pytest.mark.parametrize("engine", [0, 1])
def test_no_filler_drops_a_round_trip_that_bridges_a_wait_but_keeps_a_lone_one(engine):
    out = dep(1, 2, 0, 3, 300)
    filler = dep(2, 2, 4, 2, 50)  # a cheap round trip from Port 2
    onward = dep(2, 3, 8, 3, 300)
    source = FakeSource([out, filler, onward])
    allowed = both(spec(end_port=3, min_sailings=2), source)[engine]
    assert (out.sailing_id, filler.sailing_id, onward.sailing_id) in allowed
    strict = both(spec(end_port=3, min_sailings=2, no_filler=True), source)[engine]
    assert strict == [(out.sailing_id, onward.sailing_id)]
    lone = both(spec(start_port=2, end_port=2, no_filler=True), FakeSource([filler]))[
        engine
    ]
    assert lone == [(filler.sailing_id,)]
    same = both(spec(end_port=1, no_filler=True), FakeSource([dep(1, 1, 0, 4, 400)]))
    assert len(same[engine]) == 1


@pytest.mark.parametrize("engine", [0, 1])
def test_a_filler_ending_within_transfer_reach_of_its_start_counts(engine):
    out = dep(1, 2, 0, 3, 300)
    near_trip = dep(2, 6, 3, 2, 50)  # Port 6 is 120 km from Port 2
    onward = dep(6, 3, 5, 3, 300)
    source = reach(FakeSource([out, near_trip, onward]))
    s = spec(end_port=3, min_connect=0)
    assert (out.sailing_id, near_trip.sailing_id, onward.sailing_id) in both(s, source)[
        engine
    ]
    assert both(replace(s, no_filler=True), source)[engine] == [
        (out.sailing_id, onward.sailing_id)  # the Transfer from Port 2 does the job
    ]
    # with no Transfer reach to Port 6 the same Sailing is not filler
    plain = FakeSource([out, near_trip, onward])
    assert len(both(replace(s, no_filler=True), plain)[engine]) == 1
