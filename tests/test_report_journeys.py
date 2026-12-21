import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from cruise.detail import Package
from cruise.journey import Departure, Journey
from cruise.report import build_report
from cruise.repository import Repository
from cruise.saved_journeys import SavedJourney

T0 = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
SAVED = SavedJourney("summer", "Seattle", date(2027, 5, 1), date(2027, 6, 1))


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
        "ship_name": "Ruby Princess",
        "start_port_name": "Seattle",
        "end_port_name": "Juneau",
    }
    return Departure(**{**fields, **changes})


def _page(repo: Repository, saved: list[SavedJourney] | None = None) -> str:
    return build_report(repo, [], journeys=SAVED_LIST if saved is None else saved)


SAVED_LIST = [SAVED]


def _store(repo: Repository, *journeys: Journey, name: str = "summer") -> None:
    repo.save_journeys(repo.start_run(T0), name, list(journeys))


def _section(html: str) -> str:
    match = re.search(r'<section id="journeys".*?</section>', html, re.S)
    assert match, "no Journeys section"
    return match.group(0)


def _widths(section: str) -> list[int]:
    return [int(w) for w in re.findall(r'class="blk"[^>]*width:(\d+)px', section)]


def test_no_saved_journeys_means_no_section(repo):
    assert 'id="journeys"' not in _page(repo, [])


def test_saved_but_never_run_says_so(repo):
    assert "not run yet" in _section(_page(repo)).lower()


def test_ran_and_found_nothing_says_so(repo):
    _store(repo)
    assert "no journeys" in _section(_page(repo)).lower()


def test_strip_header_has_rank_name_and_the_numbers(repo):
    two = Journey((_leg(1), _leg(2, depart=date(2027, 5, 10), price=500)))
    _store(repo, two)
    html = _section(_page(repo))
    assert "1. summer" in html
    assert "$86/night" in html  # 1200 / 14
    assert "$1,200" in html
    assert "16 days" in html  # May 1 to May 17


def test_blocks_scale_nights_to_pixels_and_gaps_are_hatched(repo):
    journey = Journey((_leg(1), _leg(2, depart=date(2027, 5, 10), nights=3)))
    _store(repo, journey)
    html = _section(_page(repo))
    assert _widths(html) == [7 * 24, 3 * 24]
    assert re.findall(r'class="gap"[^>]*width:(\d+)px', html) == ["48"]
    assert "2d" in html


def test_strips_share_one_scale_across_journeys(repo):
    short = Journey((_leg(1, nights=5),))
    long = Journey((_leg(2, nights=10),))
    _store(repo, short, long)
    assert _widths(_section(_page(repo))) == [5 * 24, 10 * 24]


def test_blocks_show_route_nights_price_line_and_hover_ship_and_date(repo):
    _store(repo, Journey((_leg(1),)))
    html = _section(_page(repo))
    assert "Seattle" in html
    assert "Juneau" in html
    assert "7n" in html
    assert "$700" in html
    assert "Princess" in html
    assert 'title="Ruby Princess (Princess)' in html
    assert "May 1, 2027" in html


def test_start_and_end_dates_sit_under_the_strip(repo):
    _store(repo, Journey((_leg(1),)))
    html = _section(_page(repo))
    assert 'class="dates' in html
    assert "May 1, 2027" in html
    assert "May 8, 2027" in html


def test_transfer_km_resident_and_cruisetour_are_flagged(repo):
    journey = Journey(
        (
            _leg(1, resident=True, standard_price=900),
            _leg(
                2,
                depart=date(2027, 5, 8),
                transfer_km=45.0,
                transfer_from="Seattle",
                package=Package(3, 7, "land tour"),
            ),
        ),
        end_transfer_km=12.0,
        end_name="Vancouver",
    )
    _store(repo, journey)
    html = _section(_page(repo))
    assert "45 km" in html
    assert "12 km" in html
    assert "Resident Rate" in html
    assert "Cruisetour 3 land + 7 sea" in html


def test_names_in_the_store_but_not_saved_are_dropped(repo):
    _store(repo, Journey((_leg(1),)), name="gone")
    assert "gone" not in _page(repo)


def test_html_is_escaped(repo):
    _store(repo, Journey((_leg(1, ship_name="<b>x</b>"),)))
    assert "<b>x</b>" not in _section(_page(repo))


def test_paused_journeys_are_left_out(repo):
    _store(repo, Journey((_leg(1),)))
    paused = [
        SavedJourney("summer", 1, date(2027, 5, 1), date(2027, 6, 1), paused=True)
    ]
    assert 'id="journeys"' not in _page(repo, paused)


def test_strip_header_shows_the_split_only_when_days_ashore_cost(repo):
    legs = (_leg(1), _leg(2, depart=date(2027, 5, 10), price=500))  # 2 days ashore
    _store(repo, Journey(legs), name="summer")
    assert "ashore)" not in _section(_page(repo))
    _store(repo, Journey(legs, ashore_rate=100), name="summer")
    html = _section(_page(repo))
    assert "$1,400 ($1,200 sailings + $200 ashore)" in html


def test_a_port_of_call_that_met_a_must_visit_is_named_on_its_block(repo):
    _store(repo, Journey((_leg(1, met=("Mumbai, India",)),)))
    assert "Port of call: Mumbai, India" in _section(_page(repo))
    _store(repo, Journey((_leg(2),)), name="other")
    assert "Port of call" not in _section(
        _page(
            repo, [SavedJourney("other", "Seattle", date(2027, 5, 1), date(2027, 6, 1))]
        )
    )
