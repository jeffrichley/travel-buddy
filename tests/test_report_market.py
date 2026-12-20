import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from cruise.report import build_report
from cruise.repository import Repository
from cruise.ticker import TickerRow
from helpers import record_look, ship

T0 = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Repository]:
    opened = Repository(tmp_path / "cruise.db")
    yield opened
    opened.close()


def _look(
    repo: Repository, day: int, rows: list[TickerRow], region: int | None = None
) -> int:
    return record_look(repo, T0 + timedelta(days=day), rows, region=region)


_ship = ship


def _section(html: str, anchor: str) -> str:
    match = re.search(rf'<section id="{anchor}".*?</section>', html, re.S)
    assert match, f"no section {anchor}"
    return match.group(0)


def test_biggest_moves_lists_largest_change_since_last_look_first(repo):
    _look(repo, 0, [_ship("Small", 1, 2000), _ship("Big", 2, 2000)])
    _look(repo, 1, [_ship("Small", 1, 1900), _ship("Big", 2, 1000)])
    html = build_report(repo, [])
    section = _section(html, "moves")
    assert section.index("Big") < section.index("Small")
    assert "-$1,000 (-50%)" in section
    assert "<svg" in section  # sparkline
    assert 'href="#moves"' in html


def test_biggest_moves_includes_rises_and_skips_unchanged_and_new(repo):
    _look(repo, 0, [_ship("Up", 1, 1000), _ship("Same", 2, 1000)])
    _look(repo, 1, [_ship("Up", 1, 1500), _ship("Same", 2, 1000), _ship("New", 3, 5)])
    section = _section(build_report(repo, []), "moves")
    assert "Up" in section
    assert "+$500 (+50%)" in section
    assert "Same" not in section
    assert "New" not in section


def test_biggest_moves_skips_sold_out(repo):
    _look(repo, 0, [_ship("Gone", 1, 1000)])
    _look(repo, 1, [_ship("Gone", 1, 500, status="Sold Out")])
    assert "Gone" not in _section(build_report(repo, []), "moves")


def test_biggest_moves_empty_state_with_one_look(repo):
    _look(repo, 0, [_ship("A", 1, 1000)])
    section = _section(build_report(repo, []), "moves")
    assert "No price changes yet" in section


def test_market_views_render_from_observations(repo):
    _look(
        repo,
        0,
        [
            _ship("A", 1, 2000, discount_pct=50),
            _ship("B", 2, 3500, discount_pct=12, start_date=date(2027, 7, 3)),
        ],
        region=9,
    )
    html = build_report(repo, [])
    market = _section(html, "market")
    assert 'href="#market"' in html
    for title in (
        "Deals by region and month",
        "Median price per night by region and month",
        "Discount distribution",
        "Discount by region",
    ):
        assert title in market
    assert "Alaska" in market
    assert "Jun 2027" in market
    assert "$286" in market  # 2000 / 7 nights, median of one Deal


def test_market_median_and_count_per_cell(repo):
    rows = [_ship(f"S{i}", i, p) for i, p in enumerate((700, 1400, 2800), start=1)]
    _look(repo, 0, rows, region=9)
    market = _section(build_report(repo, []), "market")
    assert "$200" in market  # median 1400 / 7 nights
    assert 'data-count="3"' in market


def test_market_skips_sold_out_and_uses_latest_observation(repo):
    _look(repo, 0, [_ship("A", 1, 7000), _ship("B", 2, 700)], region=9)
    _look(repo, 1, [_ship("A", 1, 1400), _ship("B", 2, 700, status="Sold Out")], 9)
    market = _section(build_report(repo, []), "market")
    assert 'data-count="1"' in market
    assert "$200" in market


def test_market_empty_state_when_store_is_empty(repo):
    html = build_report(repo, [])
    market = _section(html, "market")
    assert "No observations yet" in market
    assert 'href="#market"' in html


def test_market_names_every_region_the_site_names(repo):
    _look(repo, 0, [_ship("A", 1, 2000)], region=42)
    _look(repo, 0, [_ship("B", 2, 2000)], region=90)
    market = _section(build_report(repo, []), "market")
    assert "Caribbean (Eastern)" in market
    assert "Mediterranean (Western) &amp; Atlantic Islands" in market
    assert "Region " not in market


def test_sailings_with_unknown_region_still_count(repo):
    _look(repo, 0, [_ship("A", 1, 2000)])
    assert "Unknown region" in _section(build_report(repo, []), "market")


def test_departed_sailings_are_left_out_of_the_market(repo):
    _look(repo, 0, [_ship("Old", 1, 2000, start_date=date(2026, 1, 1))], region=9)
    assert "No observations yet" in _section(build_report(repo, []), "market")


def test_discount_falls_back_to_brochure_price(repo):
    _look(repo, 0, [_ship("A", 1, 1000, discount_pct=None, brochure_price=2000)], 9)
    assert "median 50%" in _section(build_report(repo, []), "market")


def _catalog_run(repo: Repository, day: int, rows: list[TickerRow]) -> None:
    run = repo.start_run(T0 + timedelta(days=day))
    repo.record_page(run, "catalog", "https://x/ticker.cfm", "page.html")
    for row in rows:
        repo.record_observation(
            run, row, cabin_class="inside", rate_type="standard", member_zip=None
        )


def test_biggest_moves_compare_looks_not_catalog_runs(repo):
    _look(repo, 0, [_ship("A", 1, 2000)])
    _look(repo, 1, [_ship("A", 1, 1500)])
    _catalog_run(repo, 2, [_ship("A", 1, 1499)])
    section = _section(build_report(repo, []), "moves")
    assert "-$500 (-25%)" in section
    assert "$1,499" not in section


def test_market_leaves_out_sailings_not_seen_in_two_weeks(repo):
    _look(repo, 0, [_ship("Gone", 1, 700), _ship("Here", 2, 1400)], region=9)
    _look(repo, 20, [_ship("Here", 2, 1400)], region=9)
    assert 'data-count="1"' in _section(build_report(repo, []), "market")


def test_market_counts_standard_rate_only(repo):
    run = repo.start_run(T0)
    for rate, price in (("standard", 1400), ("resident", 700)):
        repo.record_observation(
            run, _ship("A", 1, price), cabin_class="inside", rate_type=rate,
            member_zip=None, region=9,
        )  # fmt: skip
    market = _section(build_report(repo, []), "market")
    assert 'data-count="1"' in market
    assert "$200" in market  # 1400 / 7 nights, not 700
