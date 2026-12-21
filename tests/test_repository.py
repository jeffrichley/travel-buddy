from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from cruise.detail import DetailPrice, Package, Stop
from cruise.market import live
from cruise.repository import Repository
from cruise.ticker import TickerRow, parse_status

ROW = TickerRow(
    fastdeal=12577,
    nights=7,
    start_date=date(2027, 6, 2),
    start_port_id=8,
    start_port_name="Anchorage (Seward), AK",
    end_port_id=253,
    end_port_name="Vancouver, BC, Canada",
    line="Regent",
    ship_id=932,
    ship_name="Seven Seas Explorer",
    rating=6.0,
    brochure_price=20198,
    price=7599,
    discount_pct=62,
    status="Balcony!",
)
T0 = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Repository]:
    opened = Repository(tmp_path / "cruise.db")
    yield opened
    opened.close()


def _observe(
    repo: Repository, run: int, row: TickerRow = ROW, zip_code: str | None = "98101"
) -> int:
    return repo.record_observation(
        run, row, cabin_class="cheapest", rate_type="standard", member_zip=zip_code
    )


def test_a_row_becomes_a_sailing_with_one_observation(repo):
    run = repo.start_run(T0)
    sailing = _observe(repo, run)
    [obs] = repo.observations(sailing)
    assert (obs.run_id, obs.cabin_class, obs.rate_type, obs.member_zip) == (
        run,
        "cheapest",
        "standard",
        "98101",
    )
    assert (obs.price, obs.status_tags, obs.observed_at) == (7599, "Balcony!", T0)


def test_same_ship_date_and_start_port_is_one_sailing_across_runs(repo):
    first = _observe(repo, repo.start_run(T0))
    second = _observe(repo, repo.start_run(T1), replace(ROW, price=7000))
    assert first == second
    assert [o.price for o in repo.observations(first)] == [7599, 7000]


def test_a_different_start_port_is_a_different_sailing(repo):
    run = repo.start_run(T0)
    assert _observe(repo, run) != _observe(
        repo, run, replace(ROW, start_port_id=1090, fastdeal=13523)
    )


def test_fastdeal_number_is_an_attribute_with_first_and_last_seen(repo):
    first_run = repo.start_run(T0)
    sailing = _observe(repo, first_run)
    last_run = repo.start_run(T1)
    _observe(repo, last_run)
    [seen] = repo.fastdeal_numbers(sailing)
    assert (seen.fastdeal, seen.first_run, seen.last_run) == (
        12577,
        first_run,
        last_run,
    )


def test_a_number_never_seen_before_is_a_new_sailing_until_a_catalog_run_relinks_it(
    repo,
):
    sailing = _observe(repo, repo.start_run(T0))
    again = _observe(repo, repo.start_run(T1), replace(ROW, fastdeal=99999))
    assert again != sailing
    assert [s.fastdeal for s in repo.fastdeal_numbers(sailing)] == [12577]


def test_matches_list_a_search_hits_cheapest_first_with_per_night(repo):
    run = repo.start_run(T0)
    dear = _observe(repo, run)
    cheap = _observe(
        repo, run, replace(ROW, fastdeal=2, start_port_id=9, price=2100, nights=7)
    )
    other = _observe(repo, run, replace(ROW, fastdeal=3, start_port_id=10, price=1))
    repo.record_hit(run, "alaska", dear)
    repo.record_hit(run, "alaska", cheap)
    repo.record_hit(run, "elsewhere", other)
    found = repo.matches(run, "alaska")
    assert [m.price for m in found] == [2100, 7599]
    assert found[0].per_night == 300
    assert found[1].ship_name == "Seven Seas Explorer"


def test_pages_are_listed_in_run_order(repo):
    one, two = repo.start_run(T0), repo.start_run(T1)
    repo.record_page(two, "b", "https://x/2", "raw/2.html.gz")
    repo.record_page(one, "a", "https://x/1", "raw/1.html.gz")
    assert [(p.run_id, p.search_name, p.url, p.path) for p in repo.pages()] == [
        (one, "a", "https://x/1", "raw/1.html.gz"),
        (two, "b", "https://x/2", "raw/2.html.gz"),
    ]


def test_data_survives_reopening_the_file(tmp_path):
    path = tmp_path / "cruise.db"
    first = Repository(path)
    sailing = _observe(first, first.start_run(T0))
    first.close()
    again = Repository(path)
    assert len(again.observations(sailing)) == 1
    again.close()


def test_search_history_gives_each_sailings_cheapest_price_per_run_it_matched(repo):
    first, second = repo.start_run(T0), repo.start_run(T1)
    for run, price in ((first, 7599), (second, 7000)):
        sailing = _observe(repo, run, replace(ROW, price=price))
        repo.record_hit(run, "alaska", sailing)
    other = _observe(repo, second, replace(ROW, fastdeal=4, ship_id=1, price=100))
    repo.record_hit(second, "other", other)
    [series] = repo.search_history("alaska")
    assert series.ship_name == "Seven Seas Explorer"
    assert [(p.run_id, p.price) for p in series.points] == [
        (first, 7599),
        (second, 7000),
    ]
    assert series.points[-1].status_tags == "Balcony!"
    assert repo.runs() == [(first, T0), (second, T1)]


def test_a_search_with_two_cabin_classes_matches_each_class_as_its_own_series(repo):
    run = repo.start_run(T0)
    for cabin, price in (("inside", 900), ("balcony", 1500)):
        sailing = repo.record_observation(
            run,
            replace(ROW, price=price),
            cabin_class=cabin,
            rate_type="standard",
            member_zip=None,
        )
        repo.record_hit(run, "s", sailing, cabin_class=cabin)
    found = repo.matches(run, "s")
    assert [(m.cabin_class, m.price) for m in found] == [
        ("inside", 900),
        ("balcony", 1500),
    ]


def test_resident_and_standard_observations_are_distinct_series(repo):
    run = repo.start_run(T0)
    sailing = repo.record_observation(
        run, ROW, cabin_class="inside", rate_type="resident", member_zip="98101"
    )
    [obs] = repo.observations(sailing)
    assert obs.rate_type == "resident"


def test_detail_prices_become_observations_and_sold_out_none(repo):
    run = repo.start_run(T0)
    sailing = _observe(repo, run)
    for line in (
        DetailPrice("balcony", "standard", 9000, 7500, 20),
        DetailPrice("balcony", "resident", 9000, 7000, 22),
        DetailPrice("suite", "standard", None, None, None),
    ):
        repo.record_detail_price(run, sailing, line, member_zip="98101")
    got = [(o.cabin_class, o.rate_type, o.price) for o in repo.observations(sailing)]
    assert got == [
        ("cheapest", "standard", 7599),
        ("balcony", "standard", 7500),
        ("balcony", "resident", 7000),
    ]


def test_latest_fastdeal(repo):
    run = repo.start_run(T0)
    sailing = _observe(repo, run)
    assert repo.latest_fastdeal(sailing) == ROW.fastdeal
    assert repo.latest_fastdeal(sailing + 1000) is None


def test_package_stored_once_and_survives_clear_derived(repo):
    run = repo.start_run(T0)
    sailing = _observe(repo, run)
    assert repo.packages([sailing]) == {}
    repo.save_package(run, sailing, Package(8, 10, "land tour"))
    repo.save_package(run, sailing, Package(0, 5, ""))  # ignored: first one stays
    assert repo.packages([sailing]) == {sailing: Package(8, 10, "land tour")}
    repo.clear_derived()
    again = _observe(repo, run)
    assert repo.packages([again])[again] == Package(8, 10, "land tour")


def test_itinerary_round_trip(repo):
    run = repo.start_run(T0)
    sailing = _observe(repo, run)
    assert repo.itinerary(sailing) is None
    repo.save_package(run, sailing, Package(0, 7))
    assert repo.itinerary(sailing) is None
    stops = [Stop("Monday, June 7", "Ketchikan, AK", 120, "10:00am", "6:00pm")]
    repo.save_itinerary(sailing, stops)
    assert repo.itinerary(sailing) == stops


def test_itineraries_serve_a_sibling_deal_but_prefer_the_sailings_own(repo):
    run = repo.start_run(T0)
    one = _observe(repo, run)
    sibling = _observe(repo, run, replace(ROW, fastdeal=12578, price=7000))
    other_route = _observe(repo, run, replace(ROW, fastdeal=12579, nights=9))
    shared = [Stop("Monday, June 7", "Ketchikan, AK", 120, "10:00am", "6:00pm")]
    repo.save_itinerary(one, shared)
    assert repo.itineraries([one, sibling, other_route]) == {
        one: shared,
        sibling: shared,
    }
    own = [Stop("Tuesday, June 8", "Juneau, AK", 120, "9:00am", "5:00pm")]
    repo.save_itinerary(sibling, own)
    assert repo.itineraries([one, sibling])[sibling] == own
    assert repo.itineraries([]) == {}


def test_matches_carry_the_package(repo):
    run = repo.start_run(T0)
    sailing = _observe(repo, run)
    repo.record_hit(run, "s", sailing, "cheapest")
    repo.save_package(run, sailing, Package(2, 7, "hotel stay"))
    [match] = repo.matches(run, "s")
    assert match.package == Package(2, 7, "hotel stay")
    [series] = repo.search_history("s")
    assert series.package == Package(2, 7, "hotel stay")


def test_search_history_keeps_each_cabin_class_and_rate_type_its_own_series(repo):
    run = repo.start_run(T0)
    for cabin, rate, price in (
        ("inside", "standard", 2000),
        ("inside", "resident", 1500),
        ("balcony", "standard", 3000),
    ):
        sailing = repo.record_observation(
            run, replace(ROW, price=price), cabin_class=cabin, rate_type=rate,
            member_zip=None,
        )  # fmt: skip
        repo.record_hit(run, "s", sailing, cabin)
    series = repo.search_history("s")
    assert {
        (s.cabin_class, s.rate_type): [p.price for p in s.points] for s in series
    } == {
        ("inside", "standard"): [2000],
        ("inside", "resident"): [1500],
        ("balcony", "standard"): [3000],
    }


def test_rows_since_compares_instants_across_utc_offsets(repo):
    run = repo.start_run(datetime(2026, 12, 18, 3, 0, tzinfo=UTC))
    repo.record_observation(
        run, ROW, cabin_class="inside", rate_type="standard", member_zip=None
    )
    args = ([ROW.start_port_id], ROW.start_date, ROW.start_date, "cheapest")
    pacific = timezone(timedelta(hours=-8))
    later = datetime(2026, 12, 17, 20, 0, tzinfo=pacific)  # 04:00 UTC: after the run
    same = datetime(2026, 12, 17, 19, 0, tzinfo=pacific)  # 03:00 UTC: the run's start
    assert repo.rows_since(later, *args) == []
    assert len(repo.rows_since(same, *args)) == 1


def test_newest_run_with_page_is_the_latest_run_that_kept_that_name(repo):
    assert repo.newest_run_with_page("catalog") is None
    old, new = repo.start_run(T0), repo.start_run(T1)
    other = repo.start_run(T1 + timedelta(days=1))
    for run, name in ((old, "catalog"), (new, "catalog"), (other, "search")):
        repo.record_page(run, name, "https://x", "p.gz")
    assert repo.newest_run_with_page("catalog") == T1


def test_deals_with_the_same_ship_date_start_port_and_nights_are_each_a_sailing(repo):
    run = repo.start_run(T0)
    vancouver = replace(ROW, fastdeal=1, end_port_id=253, price=5000)
    seward = replace(
        ROW, fastdeal=2, end_port_id=77, end_port_name="Seward", price=9000
    )
    package = replace(ROW, fastdeal=3, end_port_id=77, price=9500, status="Sold Out")
    ids = [_observe(repo, run, row) for row in (vancouver, seward, package)]
    assert len(set(ids)) == 3
    assert [o.price for o in repo.observations(ids[1])] == [9000]
    assert [o.price for o in repo.observations(ids[2])] == [9500]
    assert _observe(repo, run, replace(seward, price=8900)) == ids[1]
    assert [o.price for o in repo.observations(ids[1])] == [9000, 8900]


def _catalog_run(repo: Repository, when: datetime, rows: list[TickerRow]) -> int:
    run = repo.start_run(when)
    for row in rows:
        _observe(repo, run, row)
    return run


def _relink(repo: Repository, run: int, **scope) -> int:
    args = {"regions": None, "first": date(2027, 1, 1), "last": date(2027, 12, 31)}
    return repo.relink_renumbered(run, **(args | scope))


def test_a_renumbered_sailing_is_relinked_one_to_one_with_its_history_and_state(repo):
    old = replace(ROW, fastdeal=100)
    _catalog_run(repo, T0, [old, replace(ROW, fastdeal=7, ship_id=5)])
    sailing = repo.sailing_for_fastdeal(100)
    assert sailing is not None
    repo.put_watch_baseline("w", sailing, "inside", "standard", run_id=1, price=7599)
    repo.save_package(1, sailing, Package(2, 5, "land"))
    run = _catalog_run(
        repo,
        T1,
        [replace(ROW, fastdeal=200, price=7000), replace(ROW, fastdeal=7, ship_id=5)],
    )
    assert _relink(repo, run) == 1
    assert repo.sailing_for_fastdeal(200) == sailing
    assert repo.latest_fastdeal(sailing) == 200
    assert [s.fastdeal for s in repo.fastdeal_numbers(sailing)] == [100, 200]
    assert [o.price for o in repo.observations(sailing)] == [7599, 7000]
    assert repo.watch_baseline("w", sailing, "inside", "standard") is not None
    assert repo.packages([sailing]) == {sailing: Package(2, 5, "land")}
    assert repo.sailing_for_fastdeal(100) == sailing


def test_relink_waits_for_exactly_one_old_and_one_new_candidate(repo):
    _catalog_run(repo, T0, [replace(ROW, fastdeal=100), replace(ROW, fastdeal=101)])
    run = _catalog_run(repo, T1, [replace(ROW, fastdeal=200)])
    assert _relink(repo, run) == 0  # two old candidates
    assert repo.sailing_for_fastdeal(200) != repo.sailing_for_fastdeal(100)
    run = _catalog_run(
        repo,
        T1 + timedelta(days=1),
        [replace(ROW, fastdeal=300), replace(ROW, fastdeal=301)],
    )
    assert _relink(repo, run) == 0  # two new candidates


def test_relink_leaves_alone_a_route_that_has_another_deal(repo):
    """A, B on one route; the next crawl lists B and a new C: C is not A renumbered."""
    a, b = (
        replace(ROW, fastdeal=100, price=2000),
        replace(ROW, fastdeal=101, price=2500),
    )
    _catalog_run(repo, T0, [a, b])
    run = _catalog_run(repo, T1, [b, replace(ROW, fastdeal=200, price=3900)])
    assert _relink(repo, run) == 0
    assert repo.sailing_for_fastdeal(100) != repo.sailing_for_fastdeal(200)
    assert repo.fastdeal_numbers(repo.sailing_for_fastdeal(200) or 0)[0].fastdeal == 200


def test_relink_waits_while_a_reparse_is_due(repo):
    _catalog_run(repo, T0, [replace(ROW, fastdeal=100)])
    run = _catalog_run(repo, T1, [replace(ROW, fastdeal=200)])
    repo._db.execute("INSERT INTO upgrade_notes VALUES ('reparse')")  # noqa: SLF001
    # the store is missing deals: no telling what is gone
    assert _relink(repo, run) == 0
    repo.reparsed()
    assert _relink(repo, run) == 1


def test_relink_needs_the_same_ports_ship_date_and_nights(repo):
    _catalog_run(repo, T0, [replace(ROW, fastdeal=100)])
    run = _catalog_run(repo, T1, [replace(ROW, fastdeal=200, end_port_id=77)])
    assert _relink(repo, run) == 0


def test_relink_only_covers_the_crawls_scope(repo):
    _catalog_run(
        repo,
        T0,
        [replace(ROW, fastdeal=100)],
    )
    repo._db.execute("UPDATE sailings SET region_id = 9")  # noqa: SLF001
    run = _catalog_run(repo, T1, [replace(ROW, fastdeal=200)])
    assert _relink(repo, run, regions=(31,)) == 0  # another region
    assert _relink(repo, run, first=date(2027, 7, 1)) == 0  # starts after the old one
    assert _relink(repo, run, last=date(2027, 5, 31)) == 0  # ends before it
    assert _relink(repo, run, regions=(9,)) == 1


def test_a_replayed_relink_folds_the_rebuilt_sailings_together(repo):
    _catalog_run(repo, T0, [replace(ROW, fastdeal=100)])
    run = _catalog_run(repo, T1, [replace(ROW, fastdeal=200)])
    _relink(repo, run)
    repo.clear_derived()  # `reparse` rebuilds under the same run ids
    _observe(repo, 1, replace(ROW, fastdeal=100))
    _observe(repo, run, replace(ROW, fastdeal=200))
    repo.replay_relinks(run)
    sailing = repo.sailing_for_fastdeal(200)
    assert sailing == repo.sailing_for_fastdeal(100)
    assert [s.fastdeal for s in repo.fastdeal_numbers(sailing)] == [100, 200]


def _store_at_version_10(path: Path):
    import sqlite3

    from cruise import repository

    old = sqlite3.connect(path)
    for number, script in enumerate(repository._MIGRATIONS[:10], start=1):  # noqa: SLF001
        old.executescript(script)
        old.execute(f"PRAGMA user_version = {number}")
    old.execute("INSERT INTO runs VALUES (1, '2026-12-18T09:00:00')")
    old.execute("INSERT INTO runs VALUES (2, '2026-12-19T09:00:00')")
    old.execute(
        "INSERT INTO sailings (id, ship_id, start_date, start_port_id, nights, ship_name,"
        " line, start_port_name, end_port_id, end_port_name, first_run, last_run)"
        " VALUES (1, 932, '2027-06-02', 8, 7, 'S', 'L', 'P', 253, 'E', 1, 2)"
    )
    old.executemany(
        "INSERT INTO fastdeal_numbers VALUES (1, ?, 1, ?)",
        [(500, 1), (600, 2), (550, 2)],
    )
    old.execute(
        "INSERT INTO observations (sailing_id, run_id, cabin_class, rate_type, price,"
        " status_tags) VALUES (1, 2, 'inside', 'standard', 900, '')"
    )
    old.execute(
        "INSERT INTO watch_state VALUES ('w', 932, '2027-06-02', 8, 7, 'inside',"
        " 'standard', 'c', 1, 500, 450, 2)"
    )
    old.execute(
        "INSERT INTO watch_baseline VALUES ('w', 932, '2027-06-02', 8, 7, 'inside',"
        " 'standard', 500, 400, 500, 1)"
    )
    old.execute(
        "INSERT INTO firings VALUES (1, 2, 'w', 932, '2027-06-02', 8, 7, 'inside',"
        " 'standard', 'c', 450, 0)"
    )
    old.execute(
        "INSERT INTO sailing_details VALUES (932, '2027-06-02', 8, 7, 2, 5, 'cruisetour',"
        ' \'[["Mon, Jun 7", "Mumbai, India", 500, "8:00am", "6:00pm"]]\', 2)'
    )
    old.commit()
    old.close()


def test_an_upgraded_store_keeps_runs_state_and_firings_and_asks_for_a_reparse(
    tmp_path,
):
    path = tmp_path / "old.db"
    _store_at_version_10(path)
    repo = Repository(path)
    try:
        assert repo.needs_reparse()
        sailing = repo.sailing_for_fastdeal(600)  # the newest number
        assert sailing == 1
        assert repo.latest_fastdeal(1) == 600
        assert [o.price for o in repo.observations(1)] == [900]
        # Watch state and baselines go to the newest number only: the other numbers
        # have no state, so the Watch tests them on their own merits.
        for deal, count in ((500, 0), (550, 0), (600, 1)):
            for table in ("watch_state", "watch_baseline"):
                assert (
                    repo._db.execute(  # noqa: SLF001
                        f"SELECT COUNT(*) FROM {table} WHERE fastdeal = ?", (deal,)
                    ).fetchone()[0]
                    == count
                )
        # The firing and the details go there too.
        [firing] = repo.firings()
        assert (firing.fastdeal, firing.price) == (600, 450)
        assert repo.packages([1]) == {1: Package(2, 5, "cruisetour")}
        # The itinerary verify kept moved to its own table, still under the Sailing.
        assert repo.itinerary(1) == [
            Stop("Mon, Jun 7", "Mumbai, India", 500, "8:00am", "6:00pm")
        ]
        assert repo.ports_seen()[500] == "Mumbai, India"
        repo.reparsed()
        assert not repo.needs_reparse()
    finally:
        repo.close()


def test_a_migration_that_fails_midway_leaves_the_old_store_as_it_was(
    tmp_path, monkeypatch
):
    import sqlite3

    from cruise import repository

    path = tmp_path / "old.db"
    _store_at_version_10(path)
    broken = [*repository._MIGRATIONS]  # noqa: SLF001
    broken[10] += "\nINSERT INTO no_such_table VALUES (1);"  # fails after the rebuild
    monkeypatch.setattr(repository, "_MIGRATIONS", broken)
    with pytest.raises(sqlite3.Error):
        Repository(path)
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 10
    columns = [r[1] for r in db.execute("PRAGMA table_info(sailings)")]
    assert "fastdeal" not in columns
    assert db.execute("SELECT COUNT(*) FROM sailings").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM watch_state").fetchone()[0] == 1
    db.close()
    monkeypatch.undo()
    Repository(path).close()  # and the next open upgrades it whole


def test_a_fresh_store_has_nothing_to_reparse(repo):
    assert not repo.needs_reparse()


def _market_observe(
    repo: Repository, run: int, price: int, status: str, *, brochure: int | None = None
) -> int:
    row = replace(ROW, price=price, status=status, brochure_price=brochure or 0)
    return repo.record_observation(
        run, row, cabin_class="inside", rate_type="standard", member_zip=None
    )


def _line(price: int, rate: str = "standard", cabin: str = "inside") -> DetailPrice:
    return DetailPrice(cabin, rate, None, price, None)


def test_the_market_deal_of_tied_prices_is_the_row_with_the_details(repo):
    run = repo.start_run(T0)
    sid = _market_observe(repo, run, 500, "Reduced Again!", brochure=900)
    repo.record_detail_price(run, sid, _line(500), member_zip=None)  # newer, no details
    [deal] = repo.market_rows("inside")
    assert (deal.price, deal.brochure_price, deal.status_tags) == (
        500,
        900,
        "Reduced Again!",
    )


def test_a_sold_out_verdict_under_the_resident_rate_takes_the_sailing_out(repo):
    first = repo.start_run(T0)
    sid = _market_observe(repo, first, 500, "")
    verify = repo.start_run(T1)
    repo.record_detail_price(
        verify,
        sid,
        _line(500, "resident"),
        member_zip=None,
        status_tags="Resident Rate Sold Out Settled",
    )
    [deal] = repo.market_rows("inside")
    assert "sold-out" in parse_status(deal.status_tags)
    assert live([deal], date(2027, 1, 1)) == []


def test_a_settled_price_is_never_the_markets_inside_deal(repo):
    first = repo.start_run(T0)
    sid = _market_observe(repo, first, 900, "")
    verify = repo.start_run(T1)
    repo.record_detail_price(
        verify, sid, _line(600), member_zip=None, status_tags="Settled"
    )
    [deal] = repo.market_rows("inside")
    assert deal.price == 900


def test_a_command_says_so_until_an_upgraded_store_is_reparsed(cli, tmp_path):
    from cruise.cli import Deps, app
    from helpers import FakeBrowser

    _store_at_version_10(tmp_path / "cruise.db")
    deps = Deps(tmp_path, FakeBrowser({}), lambda _: None)  # type: ignore[arg-type,return-value]
    said = "one Sailing per FastDeal #"
    assert said in cli.invoke(app, ["check"], obj=deps).output
    assert said not in cli.invoke(app, ["reparse"], obj=deps).output
    assert said not in cli.invoke(app, ["check"], obj=deps).output
