import httpx
import pytest

from cruise.config import Politeness
from cruise.http import Page
from cruise.pacing import CappedFetcher, Meter, PacedFetcher, PaceState, StopFetching
from helpers import FakeFetcher


class Clock:
    def __init__(self) -> None:
        self.now = 100.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _paced(clock: Clock) -> tuple[PacedFetcher, FakeFetcher]:
    inner = FakeFetcher({"a": Page("a", 200, "A"), "b": Page("b", 200, "B")})
    return PacedFetcher(
        inner, Politeness(interval=1.0), monotonic=clock.monotonic, sleep=clock.sleep
    ), inner


def test_first_fetch_does_not_wait():
    clock = Clock()
    paced, _ = _paced(clock)
    assert paced.fetch("a").text == "A"
    assert clock.slept == []


def test_back_to_back_fetches_wait_out_the_interval():
    clock = Clock()
    paced, inner = _paced(clock)
    paced.fetch("a")
    clock.now += 0.25
    paced.fetch("b")
    assert clock.slept == [0.75]
    assert inner.requested == ["a", "b"]


def test_a_slow_gap_needs_no_wait():
    clock = Clock()
    paced, _ = _paced(clock)
    paced.fetch("a")
    clock.now += 5
    paced.fetch("b")
    assert clock.slept == []


def test_default_pace_is_three_seconds_with_a_thirty_second_pause_every_fifty():
    clock = Clock()
    pages = {f"u{i}": Page(f"u{i}", 200, "") for i in range(52)}
    paced = PacedFetcher(
        FakeFetcher(pages), monotonic=clock.monotonic, sleep=clock.sleep
    )
    for i in range(52):
        paced.fetch(f"u{i}")
    assert clock.slept == [3.0] * 49 + [30.0, 3.0]


def test_the_pause_comes_every_n_pages_and_follows_the_settings():
    clock = Clock()
    pages = {f"u{i}": Page(f"u{i}", 200, "") for i in range(5)}
    paced = PacedFetcher(
        FakeFetcher(pages),
        Politeness(interval=2.0, pause_every=2, pause_seconds=10.0),
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )
    for i in range(5):
        paced.fetch(f"u{i}")
    assert clock.slept == [2.0, 10.0, 2.0, 10.0]


def test_the_cap_lets_max_pages_through_then_stops_without_fetching():
    inner = FakeFetcher({"a": Page("a", 200, "A")})
    capped = CappedFetcher(inner, 2)
    capped.fetch("a")
    capped.fetch("a")
    with pytest.raises(StopFetching, match="page cap 2 reached"):
        capped.fetch("a")
    assert inner.requested == ["a", "a"]
    assert capped.count == 2


def test_fetchers_sharing_a_pace_state_keep_one_interval_and_one_pause_count():
    clock = Clock()
    pages = {f"u{i}": Page(f"u{i}", 200, "") for i in range(5)}
    gentle = Politeness(interval=2.0, pause_every=3, pause_seconds=10.0)
    state = PaceState()

    def rebuilt() -> PacedFetcher:
        return PacedFetcher(
            FakeFetcher(pages),
            gentle,
            state,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
        )

    rebuilt().fetch("u0")
    rebuilt().fetch("u1")  # a new login rebuilt the fetcher: still 2 s after u0
    rebuilt().fetch("u2")
    rebuilt().fetch("u3")  # the third fetch is done: pause
    assert clock.slept == [2.0, 2.0, 10.0]


def test_the_cap_counts_a_fetch_that_raises():
    class Down:
        def fetch(self, url: str) -> Page:
            raise httpx.ConnectError("reset")

    capped = CappedFetcher(Down(), 5)
    with pytest.raises(httpx.ConnectError):
        capped.fetch("a")
    assert capped.count == 1


def test_the_cap_counts_the_retries_the_meter_saw():
    meter = Meter()

    class Retrying:
        def fetch(self, url: str) -> Page:
            meter.extra += 2  # two retries below this fetch
            return Page(url, 200, "")

    capped = CappedFetcher(Retrying(), 4, meter)
    capped.fetch("a")
    assert capped.count == 3
    capped.fetch("a")  # 3 < 4: allowed, though it then sends two more
    assert capped.count == 6
    with pytest.raises(StopFetching):
        capped.fetch("a")
