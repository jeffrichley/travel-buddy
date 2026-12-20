import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from cruise.queries import Search
from cruise.report import build_report, write_report
from cruise.repository import Repository
from cruise.ticker import TickerRow
from helpers import record_look, ship

T0 = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Repository]:
    opened = Repository(tmp_path / "cruise.db")
    yield opened
    opened.close()


def _look(repo: Repository, day: int, search: str, rows: list[TickerRow]) -> int:
    return record_look(repo, T0 + timedelta(days=day), rows, search=search)


_ship = ship


def _section(html: str, search: str) -> str:
    match = re.search(rf'<section id="search-{search}".*?</section>', html, re.S)
    assert match, f"no section for {search}"
    return match.group(0)


def test_jump_bar_links_to_a_section_per_search(repo):
    _look(repo, 0, "alaska", [_ship("A", 1, 2000)])
    _look(repo, 0, "greece", [_ship("B", 2, 3000)])
    html = build_report(repo, [Search("alaska"), Search("greece")])
    assert 'href="#search-alaska"' in html
    assert 'href="#search-greece"' in html
    assert html.index('id="search-alaska"') < html.index('id="search-greece"')


def test_list_is_cheapest_first_with_now_and_per_night(repo):
    _look(repo, 0, "alaska", [_ship("Pricey", 1, 7000), _ship("Cheap", 2, 1400)])
    section = _section(build_report(repo, [Search("alaska")]), "alaska")
    assert section.index("Cheap") < section.index("Pricey")
    assert "$1,400" in section
    assert "$200" in section  # 1400 / 7 nights


def test_change_since_last_look_and_sparkline(repo):
    _look(repo, 0, "alaska", [_ship("Cheap", 2, 2000)])
    _look(repo, 1, "alaska", [_ship("Cheap", 2, 1500)])
    section = _section(build_report(repo, [Search("alaska")]), "alaska")
    assert "-$500" in section
    assert "-25%" in section
    assert 'class="spark"' in section


def test_first_look_shows_no_change(repo):
    _look(repo, 0, "alaska", [_ship("Cheap", 2, 2000)])
    section = _section(build_report(repo, [Search("alaska")]), "alaska")
    assert "-$" not in section
    assert "+$" not in section


def test_resident_rate_and_sold_out_are_tagged(repo):
    _look(
        repo,
        0,
        "alaska",
        [
            _ship("Res", 1, 1000, "Resident Rate"),
            _ship("Gone", 2, 1200, "Sold Out"),
            _ship("Plain", 3, 1300),
        ],
    )
    section = _section(build_report(repo, [Search("alaska")]), "alaska")
    rows = {
        name: re.search(rf"<tr[^>]*>(?:(?!</tr>).)*{name}.*?</tr>", section, re.S)
        for name in ("Res", "Gone", "Plain")
    }
    assert rows["Res"] and "Resident Rate</span>" in rows["Res"].group(0)
    assert rows["Gone"] and "Sold Out</span>" in rows["Gone"].group(0)
    assert rows["Plain"] and 'class="tag' not in rows["Plain"].group(0)


def test_chart_has_a_bold_cheapest_line_and_faded_sailing_lines(repo):
    _look(repo, 0, "alaska", [_ship("A", 1, 2000), _ship("B", 2, 3000)])
    _look(repo, 1, "alaska", [_ship("A", 1, 2500), _ship("B", 2, 2200)])
    section = _section(build_report(repo, [Search("alaska")]), "alaska")
    assert section.count('class="cheapest"') == 1
    assert section.count('class="sailing"') == 2


def test_rows_and_chart_lines_share_a_sailing_id_for_highlighting(repo):
    _look(repo, 0, "alaska", [_ship("A", 1, 2000)])
    _look(repo, 1, "alaska", [_ship("A", 1, 1900)])
    html = build_report(repo, [Search("alaska")])
    ids = re.findall(r'<tr data-sailing="(\d+)"', html)
    assert len(ids) == 1
    assert f'class="sailing" data-sailing="{ids[0]}"' in html
    assert "<script>" in html


def test_search_with_no_history_says_so_and_unsaved_searches_are_dropped(repo):
    _look(repo, 0, "deleted", [_ship("A", 1, 2000)])
    html = build_report(repo, [Search("fresh")])
    assert "No Sailings yet" in _section(html, "fresh")
    assert "deleted" not in html


def test_report_needs_no_network_assets(repo):
    _look(repo, 0, "alaska", [_ship("A", 1, 2000)])
    html = build_report(repo, [Search("alaska")])
    assert "http://" not in html.replace("http://www.w3.org/2000/svg", "")
    assert "https://" not in html


def test_write_report_overwrites_one_file(tmp_path, repo):
    _look(repo, 0, "alaska", [_ship("A", 1, 2000)])
    path = write_report(tmp_path, repo, [Search("alaska")])
    assert path == tmp_path / "report.html"
    first = path.read_text()
    _look(repo, 1, "alaska", [_ship("A", 1, 1900)])
    write_report(tmp_path, repo, [Search("alaska")])
    assert path.read_text() != first
    assert sorted(p.name for p in tmp_path.glob("*.html")) == ["report.html"]


def test_ports_to_check_sit_at_the_top_when_there_are_any(repo):
    _look(repo, 0, "alaska", [_ship("A", 1, 2000)])
    lines = ["1 Ports to check in ports.toml:", "  8 Seward (unchecked)"]
    html = build_report(repo, [Search("alaska")], lines)
    assert html.index('id="ports"') < html.index('id="search-alaska"')
    assert "8 Seward (unchecked)" in html
    assert 'id="ports"' not in build_report(repo, [Search("alaska")])


def _watch_report(repo: Repository, watch):
    from cruise.watches import evaluate_watches

    runs = []
    for day, price in ((0, 1800), (1, 1400), (2, 1300)):
        run = _look(repo, day, "w", [_ship("Explorer", 1, price)])
        evaluate_watches(repo, run, [watch])
        runs.append(run)
    return build_report(repo, [], watches=[watch])


def _watch_with(*conditions):
    from cruise.watches import Condition, Watch

    return Watch(Search("w"), tuple(Condition(k, v) for k, v in conditions))


def test_fired_this_run_heads_the_report_with_an_explanation(repo):
    html = _watch_report(repo, _watch_with(("price", "1500")))
    assert html.index('id="fired"') < html.index('id="watch-w"')
    fired = re.search(r'<section id="fired".*?</section>', html, re.S)
    assert fired
    # day 2's drop below the day-1 Firing price fires again
    assert "price ≤ $1,500" in fired.group(0)
    assert "again" in fired.group(0)
    assert "$1,300" in fired.group(0)
    assert "A Firing is" in fired.group(0)


def test_watch_section_draws_a_dashed_threshold_and_firing_markers(repo):
    html = _watch_report(repo, _watch_with(("price", "1500")))
    section = re.search(r'<section id="watch-w".*?</section>', html, re.S)
    assert section
    body = section.group(0)
    assert 'class="threshold"' in body
    assert "≤ $1,500" in body
    # the run-1 Firing is old (hidden until its Sailing is highlighted), run-2 shows
    assert body.count('class="fm old"') == 1
    assert body.count('class="fm"') == 1


def test_marker_shape_differs_per_condition_kind(repo):
    from cruise.report import _marker

    shapes = {
        _marker(k, 10, 10) for k in ("price", "per_night", "discount", "status", "x")
    }
    assert len(shapes) == 5


def test_a_resident_firing_is_flagged_in_the_fired_table(repo):
    from cruise.watches import evaluate_watches

    watch = _watch_with(("price", "1500"))
    run = repo.start_run(T0)
    sid = repo.record_observation(
        run, _ship("Explorer", 1, 1000, "Resident Rate"),
        cabin_class="inside", rate_type="resident", member_zip=None,
    )  # fmt: skip
    repo.record_hit(run, "w", sid, "inside")
    evaluate_watches(repo, run, [watch])
    assert "may need residency proof" in build_report(repo, [], watches=[watch])


def test_a_report_without_watches_has_no_fired_section(repo):
    _look(repo, 0, "a", [_ship("Explorer", 1, 1300)])
    assert 'id="fired"' not in build_report(repo, [Search("a")])


def test_cruisetour_is_tagged_in_search_rows_and_fired_table(repo):
    from cruise.detail import Package
    from cruise.watches import evaluate_watches

    watch = _watch_with(("price", "1500"))
    run = _look(repo, 0, "w", [_ship("Explorer", 1, 1000)])
    evaluate_watches(repo, run, [watch])
    [series] = repo.search_history("w")
    repo.save_package(run, series.sailing_id, Package(2, 7, "hotel stay"))
    html = build_report(repo, [Search("w")], watches=[watch])
    fired = re.search(r'<section id="fired".*?</section>', html, re.S)
    assert fired and "Cruisetour 2 land + 7 sea" in fired.group(0)
    assert "Cruisetour 2 land + 7 sea" in _section(html, "w")


def test_marker_shape_differs_for_drop_below_and_new_kinds():
    from cruise.report import _marker

    shapes = {
        _marker(k, 10, 10)
        for k in ("price", "per_night", "discount", "status", "drop_pct",
                  "drop_amount", "below_first", "below_low", "new", "available")
    }  # fmt: skip
    # drop kinds share a shape, below kinds share a shape; the rest are all distinct
    assert len(shapes) == 8  # noqa: PLR2004
    assert _marker("drop_pct", 10, 10) == _marker("drop_amount", 10, 10)
    assert _marker("below_first", 10, 10) == _marker("below_low", 10, 10)


def test_fired_this_run_survives_a_later_catalog_or_journey_run(repo):
    watch = _watch_with(("price", "1500"))
    _watch_report(repo, watch)
    run = repo.start_run(T0 + timedelta(days=3))
    repo.record_page(run, "catalog", "https://x/ticker.cfm", "page.html")
    html = build_report(repo, [], watches=[watch])
    fired = re.search(r'<section id="fired".*?</section>', html, re.S)
    assert fired
    assert "Nothing fired this run" not in fired.group(0)
    assert "$1,300" in fired.group(0)


def test_a_resident_price_is_its_own_row_not_mixed_into_standard(repo):
    run = repo.start_run(T0)
    for rate, price in (("standard", 2000), ("resident", 1500)):
        sailing = repo.record_observation(
            run, _ship("Explorer", 1, price), cabin_class="inside", rate_type=rate,
            member_zip=None,
        )  # fmt: skip
        repo.record_hit(run, "a", sailing, "inside")
    section = _section(build_report(repo, [Search("a")]), "a")
    assert section.count("<tr data-sailing") == 2
    assert "inside resident" in section
    assert "inside standard" in section


def test_look_alike_deals_in_a_list_carry_their_number(repo):
    same = {"start_date": date(2027, 6, 2)}
    _look(
        repo,
        0,
        "alaska",
        [
            _ship("Twin", 1, 1000, fastdeal=11, **same),
            _ship("Twin", 1, 1500, fastdeal=12, **same),
            _ship("Lone", 2, 2000),
        ],
    )
    section = _section(build_report(repo, [Search("alaska")]), "alaska")
    assert "#11" in section
    assert "#12" in section
    assert "Lone · Jun 2, 2027 · 7n</td>" in section
