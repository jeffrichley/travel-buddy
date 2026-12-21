import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from rich.console import Console

from cruise.cli import Deps, app
from cruise.cookies import COOKIE_NAMES
from cruise.http import Fetcher, Page
from cruise.journey import Departure, Journey
from cruise.output import journeys_view
from cruise.saved_journeys import SavedJourney, to_specs
from helpers import JOURNEY_ARGS as ARGS
from helpers import (
    JOURNEY_PORTS,
    JUN,
    FakeBrowser,
    NoTickerFetcher,
    cabin_prices,
    detail_html,
    seed_catalog,
)
from helpers import journey_world as _world
from helpers import row_html as row

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


def test_find_prints_the_ranked_journey_and_records_observations(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    result = cli.invoke(app, ARGS, obj=deps)
    assert result.exit_code == 0, result.output
    assert "$2,100" in result.output
    assert "$150" in result.output
    assert "resident rate" in result.output
    assert "$99" not in result.output  # Sold Out dropped
    assert fetcher.requested == []  # the catalog served every departure


def test_find_accepts_names_and_same_as_start(cli, tmp_path):
    deps, _ = _world(tmp_path)
    result = cli.invoke(
        app,
        ["journey", "find", "Seattle, WA", "--end", "same", "--from", "2027-06-01"]
        + ["--to", "2027-06-10", "--latest-arrival", "2027-08-01"],
        obj=deps,
    )
    assert result.exit_code == 0, result.output
    assert "No Journeys" in result.output


def test_find_rejects_an_unknown_port_and_a_bad_date(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    bad_port = cli.invoke(app, [*ARGS[:2], "Atlantis", *ARGS[3:]], obj=deps)
    assert bad_port.exit_code == 1
    assert "Atlantis" in bad_port.output
    bad_date = cli.invoke(app, [*ARGS[:-1], "June"], obj=deps)
    assert bad_date.exit_code == 1
    assert fetcher.requested == []


def test_verify_needs_a_saved_session(cli, tmp_path):
    deps, _ = _world(tmp_path)
    (tmp_path / "cookies.json").unlink()
    result = cli.invoke(app, [*ARGS, "--verify", "--verify-age", "0"], obj=deps)
    assert result.exit_code == 1
    assert "cruise login" in result.output


def test_verify_with_nothing_old_needs_no_session_and_fetches_nothing(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    (tmp_path / "cookies.json").unlink()
    result = cli.invoke(app, [*ARGS, "--verify"], obj=deps)
    assert result.exit_code == 0, result.output
    assert "fetched 0 Sailings, 2 already fresh" in result.output
    assert fetcher.requested == []


def test_find_without_verify_needs_no_session_and_builds_no_fetcher(cli, tmp_path):
    deps, _ = _world(tmp_path)
    (tmp_path / "cookies.json").unlink()

    def no_fetcher(jar: dict[str, str]) -> Fetcher:
        raise AssertionError("a fetcher was built")

    result = cli.invoke(app, ARGS, obj=replace(deps, make_fetcher=no_fetcher))
    assert result.exit_code == 0, result.output
    assert "No Journeys found." not in result.output


def test_save_and_the_stale_notice_work_without_a_login(cli, tmp_path):
    deps, _ = _world(tmp_path, at=NOW - timedelta(days=5))
    (tmp_path / "cookies.json").unlink()
    result = cli.invoke(app, [*ARGS, "--save", "keep"], obj=deps)
    assert result.exit_code == 0, result.output
    assert "catalog is 5 days old" in result.output
    assert "[journey.keep]" in (tmp_path / "queries.toml").read_text()


def test_an_end_bound_is_always_present_default_sixty_days():
    def spec(**bounds):
        return to_specs(SavedJourney("x", 1, JUN, JUN, **bounds), None)[0]

    assert spec().max_days == 60
    assert spec(latest_arrival=JUN).max_days is None
    assert spec(max_days=30).max_days == 30


def _leg(sid, start, end, day, nights, price, resident=False) -> Departure:
    return Departure(
        sid,
        start,
        end,
        date(2027, 6, 1) + timedelta(days=day),
        nights,
        price,
        "Celebrity",
        f"Ship{sid}",
        f"Start{start}",
        f"End{end}",
        resident,
    )


def test_table_shows_rank_sailings_route_dates_nights_ashore_total_per_night():
    journey = Journey((_leg(1, 1, 2, 0, 7, 700), _leg(2, 2, 3, 9, 7, 1400, True)))
    console = Console(width=200, record=True, force_terminal=False)
    console.print(journeys_view("Seattle to Vancouver", [journey]))
    text = console.export_text()
    for expected in (
        "Seattle to Vancouver",
        "Celebrity / Ship1",
        "Ship2",
        "Jun 1, 2027  Start1 > End2  7 nts  $700",
        "Jun 10, 2027  Start2 > End3  7 nts  $1,400",
        "Jun 1, 2027",
        "Jun 17, 2027",
        "14",
        "2",
        "$2,100",
        "$150",
        "resident",
    ):
        assert expected in text, expected


def test_find_output_fits_80_columns_without_splitting_a_value(cli, tmp_path):
    deps, _ = _world(tmp_path)
    result = cli.invoke(app, ARGS, obj=deps, env={"COLUMNS": "80"})
    assert result.exit_code == 0, result.output
    assert all(len(line) <= 80 for line in result.output.splitlines())


def test_narrow_layout_keeps_values_whole_and_every_fact():
    first = _leg(1, 1, 2, 0, 7, 700)
    second = replace(
        _leg(2, 3, 4, 9, 7, 1400, True),
        transfer_km=120.0,
        transfer_from="End2",
        standard_price=1800,
        ship_name="Norwegian Encore of the Seas",
    )
    journey = Journey((first, second), end_transfer_km=30.0, end_name="Home Port")
    console = Console(width=70, record=True, force_terminal=False)
    console.print(journeys_view("Seattle to Vancouver", [journey]))
    lines = console.export_text().splitlines()
    assert max(map(len, lines)) <= 70
    text = "\n".join(lines)
    for value in (
        "Seattle to Vancouver: 1 Journeys",
        "#1",
        "$2,100 total",
        "$150/night",
        "14 nts",
        "ashore 2",
        "Jun 1, 2027 -> Jun 17, 2027",
        "Transfer 150 km",
        "Celebrity / Ship1",
        "Celebrity / Norwegian Encore of the Seas",
        "Transfer 120 km",
        "Start1 > End2",
        "End2 > Start3",
        "Start3 > End4",
        "End4 > Home Port",
        "resident rate, standard $1,800; may need residency proof",
        "Home Port",
        "$700",
        "$1,400",
    ):
        assert value in text, value


def test_find_verify_reprices_marks_cruisetours_and_shows_standard_beside_resident(
    cli, tmp_path
):
    from cruise.http import SITE

    deps, fetcher = _world(tmp_path)

    def put(path, text):
        fetcher.pages[f"{SITE}/{path}"] = Page(f"{SITE}/{path}", 200, text)

    put("fastdeal.cfm?deal=1", detail_html(cabin_prices("Inside", 650)))
    put(
        "fastdeal.cfm?deal=2",
        detail_html(
            cabin_prices("Inside", 1500),
            title="2-night hotel stay plus 5-night cruise departing June 10",
        ),
    )
    put("fastdeal_tab.cfm?deal=1&type=itinerary", "<table></table>")
    put("fastdeal_tab.cfm?deal=2&type=itinerary", "<table></table>")
    result = cli.invoke(app, [*ARGS, "--verify", "--verify-age", "0"], obj=deps)
    assert result.exit_code == 0, result.output
    assert "$2,050" in result.output
    flat = " ".join(
        part.strip("│ ") for part in result.output.split() if part.strip("│ ")
    )
    assert "standard $1,500" in flat
    assert "Cruisetour 2 land + 5 sea" in flat
    assert "fetched 2 Sailings, 0 already fresh" in result.output


REACH_PORTS = """
[ports.1]
name = "Seattle, WA"
lat = 47.61
lon = -122.33
source = "hand"
checked = true

[ports.4]
name = "Bellingham, WA"
lat = 48.75
lon = -122.48
source = "hand"
checked = true

[ports.3]
name = "Vancouver, BC"
lat = 49.28
lon = -123.12
source = "hand"
checked = true

[ports.9]
name = "Honolulu, HI"
lat = 21.3
lon = -157.86
source = "hand"
checked = true
"""


def _reach_world(home: Path):
    (home / "cookies.json").write_text(json.dumps({n: "v" for n in COOKIE_NAMES}))
    (home / "ports.toml").write_text(REACH_PORTS)
    seed_catalog(home, row(1, JUN, 7, 4, 9, 700))  # leaves Bellingham, ends Honolulu
    fetcher = NoTickerFetcher({})
    deps = Deps(
        home,
        FakeBrowser({}),
        lambda jar: fetcher,
        clock=lambda: NOW,
        ports_path=home / "ports.toml",
    )
    return deps, fetcher


REACH_ARGS = [
    "journey",
    "find",
    "Seattle",
    "--from",
    "2027-06-01",
    "--to",
    "2027-06-01",
]


def test_default_start_is_the_exact_port_not_a_nearby_one(cli, tmp_path):
    deps, fetcher = _reach_world(tmp_path)
    result = cli.invoke(app, [*REACH_ARGS, "--max-days", "7"], obj=deps)
    assert result.exit_code == 0, result.output
    assert "No Journeys" in result.output


def test_reach_governs_only_transfers_not_the_start(cli, tmp_path):
    deps, _ = _reach_world(tmp_path)
    result = cli.invoke(
        app, [*REACH_ARGS, "--reach", "5000", "--max-days", "7"], obj=deps
    )
    assert "No Journeys" in result.output


def test_start_reach_transfers_to_a_nearby_port_and_shows_km(cli, tmp_path):
    deps, fetcher = _reach_world(tmp_path)
    args = [*REACH_ARGS, "--start-reach", "200", "--max-days", "7"]
    result = cli.invoke(app, args, obj=deps)
    assert result.exit_code == 0, result.output
    assert "$700" in result.output
    assert "127 km" in result.output  # Seattle to Bellingham
    assert fetcher.requested == []


def test_start_reach_zero_is_exact_and_ignores_neighbours(cli, tmp_path):
    deps, fetcher = _reach_world(tmp_path)
    args = [*REACH_ARGS, "--start-reach", "0", "--max-days", "7"]
    result = cli.invoke(app, args, obj=deps)
    assert result.exit_code == 0, result.output
    assert "No Journeys" in result.output


def test_the_end_port_matches_within_end_reach_and_the_table_shows_total_km(
    cli, tmp_path
):
    deps, _ = _reach_world(tmp_path)
    args = [*REACH_ARGS, "--start-reach", "200", "--end", "Honolulu"]
    args += ["--end-reach", "5000", "--max-days", "7"]
    result = cli.invoke(app, args, obj=deps)
    assert result.exit_code == 0, result.output
    assert "127 km" in result.output
    assert "Transfer" in result.output


def test_the_end_is_exact_by_default_and_reach_does_not_relax_it(cli, tmp_path):
    deps, _ = _reach_world(tmp_path)
    args = [*REACH_ARGS, "--start-reach", "200", "--end", "Honolulu"]
    args += ["--reach", "5000", "--max-days", "7"]
    result = cli.invoke(app, args, obj=deps)
    assert result.exit_code == 0, result.output
    assert "$700" in result.output  # the Sailing ends at Honolulu exactly
    assert "Transfer" in result.output  # only the start Transfer


def test_each_transfer_has_its_own_line_in_order_with_both_ports():
    first = replace(_leg(1, 1, 2, 0, 7, 700), transfer_km=40.0, transfer_from="Away")
    second = replace(_leg(2, 3, 4, 7, 7, 700), transfer_km=120.0, transfer_from="End2")
    journey = Journey((first, second), end_transfer_km=30.0, end_name="Home")
    console = Console(width=200, record=True, force_terminal=False)
    console.print(journeys_view("T", [journey]))
    text = console.export_text()
    hops = [line.split("  ")[1:3] for line in text.splitlines()[3:]]
    assert hops == [
        ["Transfer 40 km", "Away > Start1"],
        ["Jun 1, 2027", "Start1 > End2"],
        ["Transfer 120 km", "End2 > Start3"],
        ["Jun 8, 2027", "Start3 > End4"],
        ["Transfer 30 km", "End4 > Home"],
    ]
    assert "Transfer 190 km" in text.splitlines()[2]


def test_find_warns_once_with_the_age_when_the_catalog_is_stale(cli, tmp_path):
    deps, fetcher = _world(tmp_path, at=NOW - timedelta(days=5))
    result = cli.invoke(app, ARGS, obj=deps)
    assert result.exit_code == 0, result.output
    assert result.output.count("catalog is 5 days old") == 1
    assert "cruise catalog refresh" in result.output
    assert fetcher.requested == []


def test_find_with_no_catalog_run_says_so_and_never_refuses(cli, tmp_path):
    deps, _ = _world(tmp_path)
    (tmp_path / "cruise.db").unlink()
    result = cli.invoke(app, ARGS, obj=deps)
    assert result.exit_code == 0, result.output
    assert "No catalog yet" in result.output
    assert "may come back empty" in " ".join(result.output.split())
    assert "No Journeys found." in result.output


def test_find_is_silent_about_a_fresh_catalog(cli, tmp_path):
    deps, _ = _world(tmp_path)
    result = cli.invoke(app, ARGS, obj=deps)
    assert "catalog" not in result.output.lower()


ANYWHERE = [a for a in ARGS if a not in ("--end", "3")]


def _first_total(output: str) -> str:
    return next(line for line in output.splitlines() if line.startswith("#1"))


def test_rank_picks_what_comes_first(cli, tmp_path):
    deps, _ = _world(tmp_path)
    by_night = cli.invoke(app, ANYWHERE, obj=deps)
    longest = cli.invoke(app, [*ANYWHERE, "--rank", "longest"], obj=deps)
    assert "$700 total" in _first_total(by_night.output)  # $100 a night
    assert "$2,100 total" in _first_total(longest.output)  # 14 nights


def test_an_unknown_rank_is_refused_with_the_choices(cli, tmp_path):
    deps, _ = _world(tmp_path)
    result = cli.invoke(app, [*ANYWHERE, "--rank", "best"], obj=deps)
    assert result.exit_code == 1
    assert "cost-per-night, cheapest, fastest, earliest, longest" in result.output


def _totals(output: str) -> list[str]:
    return [line.split(" total")[0] for line in output.splitlines() if " total" in line]


def test_visit_keeps_only_journeys_that_touch_every_entry(cli, tmp_path):
    deps, _ = _world(tmp_path)
    assert _totals(cli.invoke(app, ANYWHERE, obj=deps).output) == [
        "#1  $700",
        "#2  $2,100",
    ]
    for visit in (["--visit", "3"], ["--visit", "2", "--visit", "3"]):
        result = cli.invoke(app, [*ANYWHERE, *visit], obj=deps)
        assert _totals(result.output) == ["#1  $2,100"], visit


def test_visit_takes_a_name_a_comma_list_and_a_country(cli, tmp_path):
    deps, _ = _world(tmp_path)
    ports = (tmp_path / "ports.toml").read_text()
    new = ports.replace(
        'name = "Vancouver, BC"', 'name = "Vancouver, BC"\ncountry = "Canada"'
    )
    (tmp_path / "ports.toml").write_text(new)
    for entry in ("Vancouver", "3,99", "country:Canada"):
        result = cli.invoke(app, [*ANYWHERE, "--visit", entry], obj=deps)
        assert _totals(result.output) == ["#1  $2,100"], entry
    nowhere = cli.invoke(app, [*ANYWHERE, "--visit", "99"], obj=deps)
    assert "No Journeys" in nowhere.output


def test_visit_allows_eight_entries_and_refuses_nine(cli, tmp_path):
    deps, _ = _world(tmp_path)
    eight = [x for n in range(8) for x in ("--visit", "3")]
    assert cli.invoke(app, [*ANYWHERE, *eight], obj=deps).exit_code == 0
    result = cli.invoke(app, [*ANYWHERE, *eight, "--visit", "3"], obj=deps)
    assert result.exit_code == 1
    assert "at most 8" in result.output


def test_visit_help_says_ports_of_call_count(cli):
    result = cli.invoke(app, ["journey", "find", "--help"])
    words = " ".join(result.output.replace("│", " ").split())
    assert "or calls there on the way" in words
    assert "ports of call do not count" not in words


def _same_day_world(home: Path) -> Deps:
    """Sailing 1 arrives in Port 2 on Jun 8; Sailing 4 (another ship) leaves that day."""
    (home / "cookies.json").write_text(json.dumps({n: "v" for n in COOKIE_NAMES}))
    (home / "ports.toml").write_text(JOURNEY_PORTS)
    seed_catalog(
        home,
        row(1, JUN, 7, 1, 2, 700),
        row(4, JUN + timedelta(days=7), 7, 2, 3, 1400),
        at=NOW - timedelta(hours=1),
    )
    fetcher = NoTickerFetcher({})
    return Deps(
        home,
        FakeBrowser({}),
        lambda _: fetcher,
        clock=lambda: NOW,
        ports_path=home / "ports.toml",
    )


def test_a_same_day_change_of_ship_is_refused_unless_min_connect_is_zero(cli, tmp_path):
    deps = _same_day_world(tmp_path)
    refused = cli.invoke(app, ARGS, obj=deps)
    assert "No Journeys" in refused.output
    allowed = cli.invoke(app, [*ARGS, "--min-connect", "0"], obj=deps)
    assert "$2,100" in allowed.output
    one_day = cli.invoke(app, [*ARGS, "--min-connect", "1"], obj=deps)
    assert "No Journeys" in one_day.output


def test_min_connect_cannot_be_negative(cli, tmp_path):
    deps = _same_day_world(tmp_path)
    result = cli.invoke(app, [*ARGS, "--min-connect", "-1"], obj=deps)
    assert result.exit_code == 2


def test_ashore_cost_adds_to_the_total_and_shows_the_split(cli, tmp_path):
    deps, _ = _world(tmp_path)
    plain = cli.invoke(app, ARGS, obj=deps)
    assert "sailings" not in plain.output  # no split when nothing is charged
    result = cli.invoke(app, [*ARGS, "--ashore-cost", "100"], obj=deps)
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    assert "$2,300 total ($2,100 sailings + $200 ashore)" in flat  # 2 days ashore


def test_ashore_cost_counts_against_the_budget(cli, tmp_path):
    deps, _ = _world(tmp_path)
    args = [*ARGS, "--ashore-cost", "100"]
    assert "$2,300 total" in " ".join(
        cli.invoke(app, [*args, "--budget", "2300"], obj=deps).output.split()
    )
    assert (
        "No Journeys" in cli.invoke(app, [*args, "--budget", "2299"], obj=deps).output
    )


def test_ashore_cost_cannot_be_negative(cli, tmp_path):
    deps, _ = _world(tmp_path)
    assert cli.invoke(app, [*ARGS, "--ashore-cost", "-1"], obj=deps).exit_code == 2


def test_no_filler_runs_through_the_cli_on_both_engines(cli, tmp_path):
    deps, _ = _world(tmp_path)
    for extra in ([], ["--no-revisit"]):
        result = cli.invoke(app, [*ARGS, "--no-filler", *extra], obj=deps)
        assert result.exit_code == 0, result.output
        assert "$2,100" in result.output  # neither Sailing is a round trip


def test_verify_keeps_the_ashore_cost(cli, tmp_path):
    from cruise.http import SITE

    deps, fetcher = _world(tmp_path)

    def put(path, text):
        fetcher.pages[f"{SITE}/{path}"] = Page(f"{SITE}/{path}", 200, text)

    put("fastdeal.cfm?deal=1", detail_html(cabin_prices("Inside", 650)))
    put("fastdeal.cfm?deal=2", detail_html(cabin_prices("Inside", 1500)))
    put("fastdeal_tab.cfm?deal=1&type=itinerary", "<table></table>")
    put("fastdeal_tab.cfm?deal=2&type=itinerary", "<table></table>")
    result = cli.invoke(
        app, [*ARGS, "--ashore-cost", "100", "--verify", "--verify-age", "0"], obj=deps
    )
    assert result.exit_code == 0, result.output
    assert "$2,250 total ($2,050 sailings + $200 ashore)" in " ".join(
        result.output.split()
    )


def _verify_pages(fetcher, singles: int) -> None:
    """Detail pages for the two Sailings; Sailing 1 links a dearer Singles page."""
    from cruise.http import SITE

    def put(path, text):
        fetcher.pages[f"{SITE}/{path}"] = Page(f"{SITE}/{path}", 200, text)

    link = '<a href="/fastdeal.cfm?deal=1&disp=107">Singles</a>'
    put("fastdeal.cfm?deal=1", detail_html(cabin_prices("Inside", 650), links=link))
    single = cabin_prices("Inside", singles, whose="Single")
    put("fastdeal.cfm?deal=1&disp=107", detail_html(single))
    put("fastdeal.cfm?deal=2", detail_html(cabin_prices("Inside", 1500)))
    put("fastdeal_tab.cfm?deal=1&type=itinerary", "<table></table>")
    put("fastdeal_tab.cfm?deal=2&type=itinerary", "<table></table>")


def test_after_verify_the_next_search_reads_the_same_price_not_the_singles_one(
    cli, tmp_path
):
    deps, fetcher = _world(tmp_path)
    _verify_pages(fetcher, singles=5000)
    before = cli.invoke(app, ARGS, obj=deps)
    assert "$2,100 total" in _first_total(before.output)
    verified = cli.invoke(app, [*ARGS, "--verify", "--verify-age", "0"], obj=deps)
    assert verified.exit_code == 0, verified.output
    assert "$2,050 total" in _first_total(verified.output)
    after = cli.invoke(app, ARGS, obj=deps)
    assert "$2,050 total" in _first_total(after.output)
    assert "5,000" not in after.output
    assert _totals(after.output) == _totals(verified.output)


def test_verify_age_defaults_to_a_day_and_the_output_says_what_was_fetched(
    cli, tmp_path
):
    deps, fetcher = _world(tmp_path, at=NOW - timedelta(days=1))
    _verify_pages(fetcher, singles=5000)
    result = cli.invoke(app, [*ARGS, "--verify"], obj=deps)
    assert result.exit_code == 0, result.output
    assert "fetched 2 Sailings, 0 already fresh" in result.output
    assert "Verifying changed the top list." in result.output


def test_verify_age_cannot_be_negative(cli, tmp_path):
    deps, _ = _world(tmp_path)
    result = cli.invoke(app, [*ARGS, "--verify-age", "-1"], obj=deps)
    assert result.exit_code != 0
