import random
from datetime import date, timedelta
from itertools import count

import pytest

from cruise.journey import (
    Departure,
    Journey,
    JourneySpec,
    ReachSource,
    cost_per_night,
    rank_journeys,
)
from cruise.journey_dp import find_journeys_exact as find_journeys

D0 = date(2027, 6, 1)
_ids = count(1)


def dep(start, end, day, nights, price, **kw) -> Departure:
    return Departure(
        sailing_id=next(_ids),
        start_port=start,
        end_port=end,
        depart=D0 + timedelta(days=day),
        nights=nights,
        price=price,
        line=kw.get("line", "L"),
        ship_name=kw.get("ship", "S"),
        start_port_name=f"P{start}",
        end_port_name=f"P{end}",
        resident=kw.get("resident", False),
    )


class FakeSource:
    def __init__(self, departures: list[Departure]) -> None:
        self.all = departures
        self.prefetched: list[list[tuple[int, date, date]]] = []

    def prefetch(self, requests: list[tuple[int, date, date]]) -> None:
        self.prefetched.append(list(requests))

    def between(self, lo: date, hi: date) -> list[Departure]:
        return [d for d in self.all if lo <= d.depart <= hi]

    def departures(self, port: int, lo: date, hi: date) -> list[Departure]:
        return [d for d in self.all if d.start_port == port and lo <= d.depart <= hi]


def spec(**kw) -> JourneySpec:
    base = {
        "start_port": 1,
        "end_port": None,
        "window_from": D0,
        "window_to": D0 + timedelta(days=30),
        "max_days": 60,
    }
    return JourneySpec(**{**base, **kw})


def _ids_of(journeys: list[Journey]) -> list[tuple[int, ...]]:
    return [tuple(leg.sailing_id for leg in j.legs) for j in journeys]


def test_chains_two_sailings_at_the_same_port():
    a = dep(1, 2, 0, 7, 700)
    b = dep(2, 3, 9, 7, 1400)  # 2 days ashore
    found = find_journeys(spec(end_port=3), FakeSource([a, b]))
    assert _ids_of(found) == [(a.sailing_id, b.sailing_id)]
    j = found[0]
    assert (j.cost, j.nights, j.total_days) == (2100, 14, 16)
    assert j.days_ashore == [2]
    assert j.cost_per_night == 150


def test_days_ashore_bounds_and_same_day_turnaround():
    a = dep(1, 2, 0, 7, 700)
    same_day = dep(2, 3, 7, 3, 300)
    too_long = dep(2, 4, 15, 3, 300)  # 8 days ashore
    found = find_journeys(spec(), FakeSource([a, same_day, too_long]))
    chains = _ids_of(found)
    assert (a.sailing_id, same_day.sailing_id) in chains
    assert (a.sailing_id, too_long.sailing_id) not in chains
    wide = find_journeys(spec(max_ashore=10), FakeSource([a, too_long]))
    assert (a.sailing_id, too_long.sailing_id) in _ids_of(wide)
    narrow = find_journeys(spec(min_ashore=1), FakeSource([a, same_day]))
    assert (a.sailing_id, same_day.sailing_id) not in _ids_of(narrow)


def test_first_departure_must_be_in_the_window():
    early = dep(1, 2, -1, 5, 500)
    late = dep(1, 2, 31, 5, 500)
    inside = dep(1, 2, 3, 5, 500)
    assert _ids_of(find_journeys(spec(), FakeSource([early, late, inside]))) == [
        (inside.sailing_id,)
    ]


def test_end_port_must_match_and_none_means_anywhere():
    a = dep(1, 2, 0, 7, 700)
    assert find_journeys(spec(end_port=9), FakeSource([a])) == []
    assert len(find_journeys(spec(end_port=None), FakeSource([a]))) == 1


def test_bounds_total_days_latest_arrival_budget_and_count():
    a = dep(1, 2, 0, 7, 700)
    b = dep(2, 3, 7, 7, 700)
    src = FakeSource([a, b])
    both = (a.sailing_id, b.sailing_id)
    assert both in _ids_of(find_journeys(spec(), src))
    assert both not in _ids_of(find_journeys(spec(max_days=13), src))
    assert both not in _ids_of(
        find_journeys(spec(max_days=None, latest_arrival=D0 + timedelta(days=13)), src)
    )
    assert both not in _ids_of(find_journeys(spec(budget=1399), src))
    assert both in _ids_of(find_journeys(spec(budget=1400), src))
    assert both not in _ids_of(find_journeys(spec(max_sailings=1), src))
    assert _ids_of(find_journeys(spec(min_sailings=2), src)) == [both]
    assert _ids_of(find_journeys(spec(min_days=20), src)) == []


def test_a_sailing_is_never_used_twice():
    loop = dep(1, 1, 0, 0 + 1, 100)  # ends where it starts
    assert _ids_of(find_journeys(spec(max_ashore=0), FakeSource([loop]))) == [
        (loop.sailing_id,)
    ]


def test_revisit_off_blocks_returning_to_a_port_but_not_home_at_the_end():
    a = dep(1, 2, 0, 5, 500)
    back_to_2 = dep(2, 3, 5, 5, 500)
    b = dep(3, 2, 10, 5, 500)  # arrives at 2 again
    home = dep(3, 1, 10, 5, 500)
    src = FakeSource([a, back_to_2, b, home])
    on = _ids_of(find_journeys(spec(), src))
    assert (a.sailing_id, back_to_2.sailing_id, b.sailing_id) in on
    off = _ids_of(find_journeys(spec(revisit=False), src))
    assert (a.sailing_id, back_to_2.sailing_id, b.sailing_id) not in off
    assert (a.sailing_id, back_to_2.sailing_id, home.sailing_id) not in off
    round_trip = _ids_of(find_journeys(spec(revisit=False, end_port=1), src))
    assert (a.sailing_id, back_to_2.sailing_id, home.sailing_id) in round_trip


def test_pareto_keeps_a_dearer_longer_label_that_wins_later():
    cheap_short = dep(1, 2, 0, 2, 100)  # $50/night
    dear_long = dep(1, 2, 0, 10, 700)  # $70/night
    finish = dep(2, 3, 12, 10, 100)  # tiny price
    best = find_journeys(spec(end_port=3), FakeSource([cheap_short, dear_long, finish]))
    top = rank_journeys(best, cost_per_night)[0]
    assert _ids_of([top]) == [(dear_long.sailing_id, finish.sailing_id)]


def test_prefetch_asks_for_each_port_and_its_departure_window_once_per_hop():
    a = dep(1, 2, 0, 7, 700)
    src = FakeSource([a, dep(2, 3, 9, 7, 700)])
    find_journeys(spec(), src)
    assert src.prefetched[0] == [(1, D0, D0 + timedelta(days=30))]
    assert src.prefetched[1] == [(2, D0 + timedelta(days=7), D0 + timedelta(days=14))]


def test_ranking_is_cost_per_night_then_total_price_and_pluggable():
    cheap_night = dep(1, 2, 0, 10, 1000)  # 100/night, 1000
    same_rate_dearer = dep(1, 3, 0, 20, 2000)  # 100/night, 2000
    low_total = dep(1, 4, 0, 2, 250)  # 125/night
    found = find_journeys(
        spec(), FakeSource([low_total, same_rate_dearer, cheap_night])
    )
    ranked = rank_journeys(found, cost_per_night)
    assert _ids_of(ranked) == [
        (cheap_night.sailing_id,),
        (same_rate_dearer.sailing_id,),
        (low_total.sailing_id,),
    ]
    by_total = rank_journeys(found, lambda j: (j.cost,))
    assert by_total[0].legs[0] is low_total
    assert len(rank_journeys(found, cost_per_night, top=2)) == 2


def test_resident_flag_is_carried_on_the_journey():
    a = dep(1, 2, 0, 7, 700, resident=True)
    assert find_journeys(spec(), FakeSource([a]))[0].has_resident


# --- brute force ---------------------------------------------------------------


def _brute(s: JourneySpec, deps: list[Departure]) -> list[tuple[int, int]]:
    """Every valid Journey as (cost, nights), by plain recursion."""
    out: list[tuple[int, int]] = []

    def walk(chain: list[Departure], port: int) -> None:
        if chain and (s.end_port is None or port == s.end_port):
            out.append((sum(d.price for d in chain), sum(d.nights for d in chain)))
        for d in deps:
            if d.start_port != port or d in chain:
                continue
            if chain:
                if (
                    not s.min_ashore
                    <= (d.depart - chain[-1].arrive).days
                    <= s.max_ashore
                ):
                    continue
                if (d.arrive - chain[0].depart).days > s.max_days:  # type: ignore[operator]
                    continue
            elif not s.window_from <= d.depart <= s.window_to:
                continue
            if s.max_sailings is not None and len(chain) + 1 > s.max_sailings:
                continue
            if not s.revisit:
                seen = {s.start_port, *(x.end_port for x in chain)}
                home = d.end_port == s.end_port == s.start_port
                if d.end_port in seen and not home:
                    continue
            walk([*chain, d], d.end_port)

    walk([], s.start_port)
    return out


def _front(points: set[tuple[int, int]]) -> set[tuple[int, int]]:
    return {
        (c, n)
        for c, n in points
        if not any(c2 <= c and n2 >= n and (c2, n2) != (c, n) for c2, n2 in points)
    }


@pytest.mark.parametrize("seed", range(40))
def test_dp_matches_brute_force_on_random_small_worlds(seed):
    rng = random.Random(seed)
    deps = [
        dep(
            rng.randint(1, 3),
            rng.randint(1, 3),
            rng.randint(0, 16),
            rng.randint(1, 5),
            rng.randint(1, 20) * 100,
        )
        for _ in range(rng.randint(10, 22))
    ]
    s = spec(
        end_port=rng.choice([None, 1, 3]),
        window_to=D0 + timedelta(days=4),
        max_days=rng.choice([10, 14, 60]),
        max_sailings=rng.choice([None, 2, 3]),
        revisit=rng.choice([True, False]),
    )
    brute = _brute(s, deps)
    found = {(j.cost, j.nights) for j in find_journeys(s, FakeSource(deps))}
    assert _front(found) == _front(set(brute))
    if brute:
        assert min(c / n for c, n in found) == pytest.approx(
            min(c / n for c, n in brute)
        )
    else:
        assert not found


# Transfers

KM = {(1, 5): 80.0, (5, 1): 80.0, (2, 6): 120.0, (6, 2): 120.0, (3, 7): 150.0}


def near(port: int) -> list[tuple[int, float]]:
    return [(port, 0.0), *((b, km) for (a, b), km in KM.items() if a == port)]


def reach(source: FakeSource) -> ReachSource:
    return ReachSource(source, near, lambda port: f"P{port}")


def test_a_transfer_hop_costs_no_days_or_dollars_and_shows_its_km():
    a = dep(1, 2, 0, 7, 700)
    b = dep(6, 3, 7, 7, 700)  # same day as arrival, from a Port 120 km from 2
    found = find_journeys(spec(min_connect=0), reach(FakeSource([a, b])))
    two = [j for j in found if len(j.legs) == 2]
    assert len(two) == 1
    j = two[0]
    assert (j.cost, j.total_days, j.days_ashore) == (1400, 14, [0])
    assert [leg.transfer_km for leg in j.legs] == [0.0, 120.0]
    assert j.legs[1].transfer_from == "P2"
    assert j.transfer_km == 120.0


def test_exact_reach_does_not_transfer():
    a = dep(1, 2, 0, 7, 700)
    b = dep(6, 3, 7, 7, 700)
    exact = ReachSource(FakeSource([a, b]), lambda port: [(port, 0.0)], str)
    assert all(len(j.legs) == 1 for j in find_journeys(spec(), exact))


def test_start_matches_ports_within_reach():
    a = dep(5, 2, 0, 7, 700)  # leaves a Port 80 km from the start Port 1
    found = find_journeys(spec(), reach(FakeSource([a])))
    assert [j.transfer_km for j in found] == [80.0]
    assert found[0].legs[0].transfer_from == "P1"


def test_start_uses_its_own_source_and_hops_use_the_transfer_source():
    exact = ReachSource(FakeSource([dep(5, 2, 0, 7, 700)]), lambda p: [(p, 0.0)], str)
    wide = reach(FakeSource([dep(5, 2, 0, 7, 700)]))
    assert find_journeys(spec(), wide, start_source=exact) == []
    hop = dep(6, 3, 7, 7, 700)  # a Transfer from 2 still works mid-Journey
    first = dep(1, 2, 0, 7, 700)
    inner = FakeSource([first, hop])
    both = ReachSource(inner, near, str)
    found = find_journeys(
        spec(min_connect=0),
        both,
        start_source=ReachSource(inner, lambda p: [(p, 0.0)], str),
    )
    assert [len(j.legs) for j in found if j.transfer_km] == [2]


def test_end_matches_ports_within_reach_and_counts_the_final_transfer():
    a = dep(1, 7, 0, 7, 700)
    s = spec(end_port=3, end_within={3: 0.0, 7: 150.0}, end_name="P3")
    found = find_journeys(s, reach(FakeSource([a])))
    assert [(j.transfer_km, j.end_transfer_km, j.end_name) for j in found] == [
        (150.0, 150.0, "P3")
    ]
    nothing = find_journeys(spec(end_port=3), reach(FakeSource([a])))
    assert nothing == []


def test_prefetch_covers_every_port_within_reach_of_the_arrival_port():
    src = FakeSource([dep(1, 2, 0, 7, 700)])
    find_journeys(spec(), reach(src))
    second_hop = {port for port, _, _ in src.prefetched[1]}
    assert second_hop == {2, 6}
    first_hop = {port for port, _, _ in src.prefetched[0]}
    assert first_hop == {1, 5}


def test_a_port_without_neighbours_chains_only_on_itself():
    a = dep(1, 4, 0, 7, 700)
    b = dep(4, 3, 7, 7, 700)
    found = find_journeys(spec(), reach(FakeSource([a, b])))
    assert any(len(j.legs) == 2 for j in found)


def test_a_late_first_departure_does_not_prune_the_label_that_meets_min_days():
    late = dep(1, 2, 3, 7, 100)  # first departs day 3: 7 days in all
    early_1 = dep(1, 3, 0, 2, 200)
    early_2 = dep(3, 2, 5, 5, 200)  # first departs day 0: 10 days in all
    found = find_journeys(
        spec(end_port=2, max_days=None, min_days=10, latest_arrival=D0 + timedelta(30)),
        FakeSource([late, early_1, early_2]),
    )
    assert _ids_of(found) == [(early_1.sailing_id, early_2.sailing_id)]


def test_revisit_off_counts_the_port_a_transfer_departs_from():
    first = dep(1, 2, 0, 5, 500)  # visits 2
    second = dep(2, 3, 5, 5, 500)
    from_two = dep(2, 4, 10, 5, 500)  # leaves 2 again, reached by a Transfer from 3
    reach = {3: [(3, 0.0), (2, 50.0)]}
    src = ReachSource(
        FakeSource([first, second, from_two]),
        lambda port: reach.get(port, [(port, 0.0)]),
        str,
    )
    chain = (first.sailing_id, second.sailing_id, from_two.sailing_id)
    assert chain in _ids_of(find_journeys(spec(revisit=True, min_connect=0), src))
    assert chain not in _ids_of(find_journeys(spec(revisit=False, min_connect=0), src))
