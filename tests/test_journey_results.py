import json
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from cruise.detail import Package
from cruise.journey import Departure, Journey
from cruise.repository import Repository

T0 = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Repository]:
    opened = Repository(tmp_path / "cruise.db")
    yield opened
    opened.close()


def _leg(sailing_id: int, **changes) -> Departure:
    fields = {
        "sailing_id": sailing_id,
        "start_port": 1,
        "end_port": 2,
        "depart": date(2027, 5, 1),
        "nights": 7,
        "price": 700,
        "line": "Princess",
        "ship_name": "Ruby",
        "start_port_name": "Seattle",
        "end_port_name": "Juneau",
    }
    return Departure(**{**fields, **changes})


def _journey() -> Journey:
    return Journey(
        (
            _leg(1, resident=True, standard_price=900),
            _leg(
                2,
                depart=date(2027, 5, 10),
                price=1500,
                package=Package(3, 7, "land tour"),
                transfer_km=45.0,
                transfer_from="Seattle",
            ),
        ),
        end_transfer_km=12.0,
        end_name="Vancouver",
    )


def test_results_round_trip_in_rank_order(repo):
    run = repo.start_run(T0)
    first, second = _journey(), Journey((_leg(3, price=300),))
    repo.save_journeys(run, "summer", [first, second])
    stored = repo.latest_journeys("summer")
    assert stored is not None
    assert stored.run_id == run
    assert stored.when == T0
    assert stored.journeys == [first, second]


def test_latest_run_wins_and_an_empty_run_is_remembered(repo):
    old = repo.start_run(T0)
    repo.save_journeys(old, "summer", [_journey()])
    new = repo.start_run(T0.replace(day=19))
    repo.save_journeys(new, "summer", [])
    stored = repo.latest_journeys("summer")
    assert stored is not None
    assert (stored.run_id, stored.journeys) == (new, [])


def test_other_names_and_unknown_names_are_apart(repo):
    run = repo.start_run(T0)
    repo.save_journeys(run, "a", [_journey()])
    assert repo.latest_journeys("b") is None


def test_the_ashore_rate_survives_the_snapshot_and_old_snapshots_read_as_zero(repo):
    from dataclasses import replace

    from cruise.journey_results import decode_journey, encode_journey

    journey = replace(_journey(), ashore_rate=80)
    again = decode_journey(encode_journey(journey))
    assert (again.ashore_rate, again.cost) == (80, journey.cost)
    old = json.loads(encode_journey(journey))
    del old["ashore_rate"]
    assert decode_journey(json.dumps(old)).ashore_rate == 0
