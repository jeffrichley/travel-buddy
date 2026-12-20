from datetime import timedelta
from pathlib import Path

from cruise.cli import app
from cruise.http import SITE, Page
from cruise.repository import Repository
from cruise.saved_journeys import load_journeys
from helpers import JOURNEY_ARGS as ARGS
from helpers import NOW, cabin_prices, detail_html
from helpers import journey_world as _world

ENTRY = """
[journey.trip]
start = 1
end = 3
from = "2027-06-01"
to = "2027-06-10"
top = 3
verify_age = 0
"""


def _put(fetcher, path: str, text: str) -> None:
    fetcher.pages[f"{SITE}/{path}"] = Page(f"{SITE}/{path}", 200, text)


def _details(fetcher) -> None:
    _put(
        fetcher,
        "fastdeal.cfm?deal=1",
        detail_html(cabin_prices("Inside", 650)),
    )
    _put(
        fetcher,
        "fastdeal.cfm?deal=2",
        detail_html(cabin_prices("Inside", 1500)),
    )
    _put(fetcher, "fastdeal_tab.cfm?deal=1&type=itinerary", "<table></table>")
    _put(fetcher, "fastdeal_tab.cfm?deal=2&type=itinerary", "<table></table>")


def _queries(home: Path, text: str) -> None:
    (home / "queries.toml").write_text(text)


def _stored(home: Path, name: str = "trip"):
    repo = Repository(home / "cruise.db")
    try:
        return repo.latest_journeys(name)
    finally:
        repo.close()


def test_save_writes_a_valid_entry_that_check_accepts(cli, tmp_path):
    deps, _ = _world(tmp_path)
    result = cli.invoke(app, [*ARGS, "--save", "trip", "--max-days", "30"], obj=deps)
    assert result.exit_code == 0, result.output
    (saved,) = load_journeys(tmp_path / "queries.toml")
    assert (saved.name, saved.start, saved.end, saved.max_days) == ("trip", 1, 3, 30)
    assert cli.invoke(app, ["check"], obj=deps).exit_code == 0


def test_save_writes_start_and_end_reach(cli, tmp_path):
    deps, _ = _world(tmp_path)
    args = [*ARGS, "--save", "trip", "--max-days", "30"]
    args += ["--start-reach", "150", "--end-reach", "90"]
    result = cli.invoke(app, args, obj=deps)
    assert result.exit_code == 0, result.output
    (saved,) = load_journeys(tmp_path / "queries.toml")
    assert (saved.start_reach, saved.end_reach) == (150.0, 90.0)


def test_save_keeps_names_as_typed_and_refuses_a_taken_name(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    _queries(tmp_path, "[search.trip]\nregion = 9\n")
    args = [*ARGS, "--save", "trip"]
    result = cli.invoke(app, args, obj=deps)
    assert result.exit_code == 1
    assert fetcher.requested == []
    assert (tmp_path / "queries.toml").read_text() == "[search.trip]\nregion = 9\n"


def test_save_by_port_name_stores_the_name(cli, tmp_path):
    deps, _ = _world(tmp_path)
    args = ["journey", "find", "Seattle, WA", "--end", "same", "--from", "2027-06-01"]
    args += ["--to", "2027-06-10", "--save", "again"]
    assert cli.invoke(app, args, obj=deps).exit_code == 0
    (saved,) = load_journeys(tmp_path / "queries.toml")
    assert (saved.start, saved.end) == ("Seattle, WA", "same")


def test_look_runs_a_saved_journey_verifies_stores_and_reports_it(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    _details(fetcher)
    _queries(tmp_path, ENTRY)
    result = cli.invoke(app, ["look", "--no-open"], obj=deps)
    assert result.exit_code == 0, result.output
    stored = _stored(tmp_path)
    assert stored is not None
    (journey,) = stored.journeys
    assert journey.cost == 650 + 1400  # verified prices, not the ticker's
    assert f"{SITE}/fastdeal.cfm?deal=1" in fetcher.requested
    html = (tmp_path / "report.html").read_text()
    assert 'id="journeys"' in html
    assert "1. trip" in html
    assert "$2,050" in html


def test_no_journeys_skips_them_even_when_named(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    _queries(tmp_path, ENTRY + '\n[search.s]\nfrom = "2027-06"\nto = "2027-06"\n')
    fetcher.pages[f"{SITE}/ticker.cfm?sm=20276&tm=20276"] = Page(
        "u", 200, "<table></table>"
    )
    result = cli.invoke(app, ["look", "--no-open", "--no-journeys"], obj=deps)
    assert result.exit_code == 0, result.output
    assert _stored(tmp_path) is None
    assert all("d=" not in u for u in fetcher.requested)


def test_paused_journeys_are_skipped_but_run_when_named(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    _details(fetcher)
    _queries(tmp_path, ENTRY + "paused = true\n")
    cli.invoke(app, ["look", "--no-open"], obj=deps)
    assert _stored(tmp_path) is None
    assert fetcher.requested == []
    result = cli.invoke(app, ["look", "trip", "--no-open"], obj=deps)
    assert result.exit_code == 0, result.output
    assert _stored(tmp_path) is not None
    assert "paused = true" in (tmp_path / "queries.toml").read_text()


def test_a_journey_that_finds_nothing_is_stored_as_none_found(cli, tmp_path):
    deps, _ = _world(tmp_path)
    _queries(tmp_path, ENTRY.replace("end = 3", "end = 1"))
    result = cli.invoke(app, ["look", "--no-open"], obj=deps)
    assert result.exit_code == 0, result.output
    stored = _stored(tmp_path)
    assert stored is not None
    assert stored.journeys == []


def test_a_journey_whose_port_does_not_resolve_is_reported_and_skipped(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    _queries(tmp_path, ENTRY.replace("start = 1", 'start = "Atlantis"'))
    result = cli.invoke(app, ["look", "--no-open"], obj=deps)
    assert "Atlantis" in result.output
    assert fetcher.requested == []


def test_rename_carries_stored_results(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    _details(fetcher)
    _queries(tmp_path, ENTRY)
    cli.invoke(app, ["look", "--no-open"], obj=deps)
    assert cli.invoke(app, ["rename", "trip", "voyage"], obj=deps).exit_code == 0
    assert _stored(tmp_path, "voyage") is not None
    assert _stored(tmp_path) is None


def test_look_warns_once_about_a_stale_catalog_and_still_runs_journeys(cli, tmp_path):
    deps, fetcher = _world(tmp_path, at=NOW - timedelta(days=4))
    _queries(
        tmp_path,
        ENTRY + "\n[journey.second]\nstart = 1\nend = 3\n"
        'from = "2027-06-01"\nto = "2027-06-10"\n',
    )
    result = cli.invoke(app, ["look", "--no-open"], obj=deps)
    assert result.exit_code == 0, result.output
    assert result.output.count("catalog is 4 days old") == 1
    assert fetcher.requested == []


def test_rank_round_trips_through_save_look_and_check(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    _details(fetcher)
    args = [a for a in ARGS if a not in ("--end", "3")]
    result = cli.invoke(app, [*args, "--save", "trip", "--rank", "longest"], obj=deps)
    assert result.exit_code == 0, result.output
    (saved,) = load_journeys(tmp_path / "queries.toml")
    assert saved.rank == "longest"
    assert 'rank = "longest"' in (tmp_path / "queries.toml").read_text()
    assert cli.invoke(app, ["check"], obj=deps).exit_code == 0
    assert cli.invoke(app, ["look", "--no-open"], obj=deps).exit_code == 0
    stored = _stored(tmp_path)
    assert stored is not None
    assert stored.journeys[0].nights == 14  # longest first, not the $100 a night one


def test_check_refuses_an_unknown_rank(cli, tmp_path):
    deps, _ = _world(tmp_path)
    _queries(tmp_path, ENTRY + 'rank = "best"\n')
    result = cli.invoke(app, ["check"], obj=deps)
    assert result.exit_code != 0
    assert "journey.trip" in result.output
    assert "rank" in result.output


def test_visit_round_trips_through_save_look_and_check(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    _details(fetcher)
    args = [a for a in ARGS if a not in ("--end", "3")]
    result = cli.invoke(
        app, [*args, "--save", "trip", "--visit", "3", "--verify-age", "0"], obj=deps
    )
    assert result.exit_code == 0, result.output
    (saved,) = load_journeys(tmp_path / "queries.toml")
    assert saved.visit == (3,)
    assert "visit = [3]" in (tmp_path / "queries.toml").read_text()
    assert cli.invoke(app, ["check"], obj=deps).exit_code == 0
    assert cli.invoke(app, ["look", "--no-open"], obj=deps).exit_code == 0
    stored = _stored(tmp_path)
    assert stored is not None
    assert [j.cost for j in stored.journeys] == [2050]  # only the one that reaches 3


def test_check_flags_a_visit_that_does_not_resolve_and_too_many(cli, tmp_path):
    deps, _ = _world(tmp_path)
    _queries(tmp_path, ENTRY + 'visit = ["Atlantis"]\n')
    result = cli.invoke(app, ["check"], obj=deps)
    assert "Atlantis" in result.output
    _queries(tmp_path, ENTRY + "visit = [1, 2, 3, 4, 5, 6, 7, 8, 9]\n")
    result = cli.invoke(app, ["check"], obj=deps)
    assert result.exit_code != 0
    assert "at most 8" in result.output


def test_min_connect_and_the_new_fastest_round_trip_through_save_look_and_check(
    cli, tmp_path
):
    deps, fetcher = _world(tmp_path)
    _details(fetcher)
    args = [a for a in ARGS if a not in ("--end", "3")]
    result = cli.invoke(
        app,
        [*args, "--save", "trip", "--min-connect", "0", "--rank", "fastest"],
        obj=deps,
    )
    assert result.exit_code == 0, result.output
    (saved,) = load_journeys(tmp_path / "queries.toml")
    assert (saved.min_connect, saved.rank) == (0, "fastest")
    text = (tmp_path / "queries.toml").read_text()
    assert "min_connect = 0" in text
    assert 'rank = "fastest"' in text
    assert cli.invoke(app, ["check"], obj=deps).exit_code == 0
    assert cli.invoke(app, ["look", "--no-open"], obj=deps).exit_code == 0
    stored = _stored(tmp_path)
    assert stored is not None
    assert stored.journeys[0].total_days == 7  # fewest total days first


def test_earliest_is_saved_and_checked_like_any_rank(cli, tmp_path):
    deps, _ = _world(tmp_path)
    _queries(tmp_path, ENTRY + 'rank = "earliest"\n')
    assert cli.invoke(app, ["check"], obj=deps).exit_code == 0


def test_check_refuses_a_negative_or_fractional_min_connect(cli, tmp_path):
    deps, _ = _world(tmp_path)
    for bad in ("min_connect = -1\n", "min_connect = 1.5\n"):
        _queries(tmp_path, ENTRY + bad)
        result = cli.invoke(app, ["check"], obj=deps)
        assert result.exit_code != 0, bad
        assert "journey.trip: min_connect" in result.output


def test_ashore_cost_and_no_filler_round_trip_through_save_look_and_check(
    cli, tmp_path
):
    deps, fetcher = _world(tmp_path)
    _details(fetcher)
    args = [a for a in ARGS if a not in ("--end", "3")]
    result = cli.invoke(
        app,
        [*args, "--save", "trip", "--ashore-cost", "75", "--no-filler"],
        obj=deps,
    )
    assert result.exit_code == 0, result.output
    (saved,) = load_journeys(tmp_path / "queries.toml")
    assert (saved.ashore_cost, saved.no_filler) == (75, True)
    text = (tmp_path / "queries.toml").read_text()
    assert "ashore_cost = 75" in text
    assert "no_filler = true" in text
    assert cli.invoke(app, ["check"], obj=deps).exit_code == 0
    assert cli.invoke(app, ["look", "--no-open"], obj=deps).exit_code == 0
    stored = _stored(tmp_path)
    assert stored is not None
    assert stored.journeys[0].ashore_rate == 75


def test_entries_without_them_get_the_defaults_and_the_defaults_are_not_written(
    cli, tmp_path
):
    deps, _ = _world(tmp_path)
    _queries(tmp_path, ENTRY)
    assert cli.invoke(app, ["check"], obj=deps).exit_code == 0
    (saved,) = load_journeys(tmp_path / "queries.toml")
    assert (saved.ashore_cost, saved.no_filler) == (0, False)


def test_check_refuses_a_bad_ashore_cost_or_no_filler(cli, tmp_path):
    deps, _ = _world(tmp_path)
    for bad, field in (
        ("ashore_cost = -5\n", "ashore_cost"),
        ("ashore_cost = 1.5\n", "ashore_cost"),
        ('no_filler = "yes"\n', "no_filler"),
    ):
        _queries(tmp_path, ENTRY + bad)
        result = cli.invoke(app, ["check"], obj=deps)
        assert result.exit_code != 0, bad
        assert f"journey.trip: {field}" in result.output


def test_verify_age_round_trips_through_save_look_and_check(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    _details(fetcher)
    args = [a for a in ARGS if a not in ("--end", "3")]
    result = cli.invoke(app, [*args, "--save", "trip", "--verify-age", "2"], obj=deps)
    assert result.exit_code == 0, result.output
    (saved,) = load_journeys(tmp_path / "queries.toml")
    assert saved.verify_age == 2
    assert "verify_age = 2" in (tmp_path / "queries.toml").read_text()
    assert cli.invoke(app, ["check"], obj=deps).exit_code == 0
    assert cli.invoke(app, ["look", "--no-open"], obj=deps).exit_code == 0
    assert fetcher.requested == []  # the catalog is an hour old, not two days
    _queries(tmp_path, (tmp_path / "queries.toml").read_text().replace("= 2", "= 0"))
    assert cli.invoke(app, ["look", "--no-open"], obj=deps).exit_code == 0
    assert f"{SITE}/fastdeal.cfm?deal=1" in fetcher.requested


def test_the_default_verify_age_is_one_day_and_is_not_written(cli, tmp_path):
    deps, _ = _world(tmp_path)
    args = [a for a in ARGS if a not in ("--end", "3")]
    assert cli.invoke(app, [*args, "--save", "trip"], obj=deps).exit_code == 0
    (saved,) = load_journeys(tmp_path / "queries.toml")
    assert saved.verify_age == 1
    assert "verify_age" not in (tmp_path / "queries.toml").read_text()


def test_check_refuses_a_negative_or_fractional_verify_age(cli, tmp_path):
    deps, _ = _world(tmp_path)
    for bad in ("verify_age = -1\n", "verify_age = 1.5\n", "verify_age = 3\n"):
        _queries(tmp_path, ENTRY.replace("verify_age = 0\n", bad))
        result = cli.invoke(app, ["check"], obj=deps)
        assert result.exit_code != 0, bad
        assert "journey.trip: verify_age" in result.output
