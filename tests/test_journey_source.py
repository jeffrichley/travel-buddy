from datetime import UTC, datetime, timedelta

from cruise.journey import Departure
from cruise.journey_source import FRESH_DAYS, StoreSource, _cheapest_per_route
from cruise.repository import Repository
from helpers import JUN, seed_catalog
from helpers import row_html as row

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
HI = JUN + timedelta(days=3)


def make(tmp_path, members=None, resolve=None, now=NOW):
    return StoreSource(
        Repository(tmp_path / "cruise.db"),
        since=now - timedelta(days=FRESH_DAYS),
        members=members or (lambda port: [port]),
        resolve=resolve or (lambda port: port),
    )


def seed(tmp_path, *rows, at=NOW - timedelta(hours=1), **kw):
    seed_catalog(tmp_path, *rows, at=at, **kw)


def test_departures_come_from_the_store_and_prefetch_does_nothing(tmp_path):
    seed(tmp_path, row(1, JUN, 7, 313, 313, 1383), row(2, HI, 5, 313, 9, 900))
    source = make(tmp_path)
    source.prefetch([(313, JUN, HI)])
    deps = source.departures(313, JUN, HI)
    assert sorted((d.depart, d.nights, d.price, d.end_port) for d in deps) == [
        (JUN, 7, 1383, 313),
        (HI, 5, 900, 9),
    ]
    assert isinstance(deps[0], Departure)
    assert deps[0].arrive == deps[0].depart + timedelta(days=deps[0].nights)


def test_only_the_window_and_the_port_count(tmp_path):
    seed(
        tmp_path,
        row(1, JUN, 7, 313, 313, 1000),
        row(2, HI + timedelta(days=1), 7, 313, 313, 1100),
        row(3, JUN, 7, 99, 313, 1200),
    )
    got = make(tmp_path).departures(313, JUN, HI)
    assert [d.price for d in got] == [1000]


def test_latest_observation_within_two_days_wins_and_older_ones_are_ignored(
    tmp_path,
):
    seed(tmp_path, row(1, JUN, 7, 313, 313, 900), at=NOW - timedelta(days=3))
    seed(tmp_path, row(2, JUN, 7, 313, 313, 800), at=NOW - timedelta(days=3))
    seed(tmp_path, row(1, JUN, 7, 313, 313, 1100), at=NOW - timedelta(days=1))
    seed(tmp_path, row(1, JUN, 7, 313, 313, 1050), at=NOW - timedelta(hours=2))
    got = make(tmp_path).departures(313, JUN, HI)
    assert [(d.price) for d in got] == [1050]  # sailing 2 only seen 3 days ago


def test_any_run_kind_counts_not_only_the_catalog(tmp_path):
    seed(tmp_path, row(1, JUN, 7, 313, 313, 1000), label="my-search")
    got = make(tmp_path).departures(313, JUN, HI)
    assert [d.price for d in got] == [1000]


def test_only_the_cheapest_class_series_is_read(tmp_path):
    seed(tmp_path, row(1, JUN, 7, 313, 313, 2000), cabin="balcony")
    assert make(tmp_path).departures(313, JUN, HI) == []


def test_sold_out_dropped_resident_flagged_priceless_ignored(tmp_path):
    seed(
        tmp_path,
        row(1, JUN, 7, 313, 313, 1000, "Sold Out"),
        row(2, JUN, 7, 313, 313, 1100, "Resident Rate"),
        row(3, JUN, 7, 313, 313, 1200),
        row(4, JUN, 7, 313, 313, 1300).replace("$1,300", "Info"),
    )
    got = make(tmp_path).departures(313, JUN, HI)
    assert {d.price: d.resident for d in got} == {1100: True, 1200: False}


def test_aliases_are_read_and_departures_use_the_merged_port(tmp_path):
    seed(tmp_path, row(1, JUN, 7, 10, 99, 100), row(2, JUN, 7, 11, 11, 200))
    source = make(
        tmp_path,
        members=lambda p: [10, 11] if p == 10 else [p],
        resolve=lambda p: 10 if p == 11 else p,
    )
    deps = source.departures(10, JUN, HI)
    assert sorted((d.start_port, d.end_port) for d in deps) == [(10, 10), (10, 99)]


def test_linked_page_series_never_price_a_journey(tmp_path):
    """After a verify, `singles`, packages and `disp N` come last but are not read."""
    from cruise.detail import DetailPrice

    seed(tmp_path, row(1, JUN, 7, 313, 313, 1890))
    repo = Repository(tmp_path / "cruise.db")
    run = repo.start_run(NOW)
    for rate, price in (("standard", 1890), ("disp 102", 1890), ("singles", 2741)):
        line = DetailPrice("inside", rate, None, price, None)
        repo.record_detail_price(run, 1, line, member_zip=None)
    got = make(tmp_path).departures(313, JUN, HI)
    assert [d.price for d in got] == [1890]


def test_deals_of_one_ship_date_ports_and_nights_come_as_the_cheapest_available(
    tmp_path,
):
    seed(
        tmp_path,
        row(1, JUN, 7, 313, 9, 2000, ship=5),
        row(2, JUN, 7, 313, 9, 1500, ship=5),
        row(3, JUN, 7, 313, 9, 900, "Sold Out", ship=5),  # never hides a sibling
        row(4, JUN, 7, 313, 10, 3000, ship=5),  # ends elsewhere: its own Sailing
        row(5, JUN, 7, 313, 9, 2500, ship=6),  # another ship
    )
    got = make(tmp_path).departures(313, JUN, HI)
    assert sorted((d.end_port, d.price) for d in got) == [
        (9, 1500),
        (9, 2500),
        (10, 3000),
    ]


def test_equal_priced_look_alike_deals_resolve_to_the_oldest_stored_one(tmp_path):
    seed(
        tmp_path,
        row(7, JUN, 7, 313, 9, 1500, ship=5),
        row(3, JUN, 7, 313, 9, 1500, ship=5),
        row(5, JUN, 7, 313, 9, 1500, ship=5),
    )
    source = make(tmp_path)
    (got,) = source.departures(313, JUN, HI)
    assert got.sailing_id == min(
        source._repo.sailing_for_fastdeal(d)
        for d in (3, 5, 7)  # noqa: SLF001
    )
    assert source.between(JUN, HI) == [got]


def test_the_tie_does_not_depend_on_the_order_rows_come_in(tmp_path):
    seed(
        tmp_path,
        row(7, JUN, 7, 313, 9, 1500, ship=5),
        row(3, JUN, 7, 313, 9, 1500, ship=5),
    )
    repo = make(tmp_path)._repo  # noqa: SLF001
    rows = repo.rows_since(NOW - timedelta(days=FRESH_DAYS), [313], JUN, HI, "cheapest")
    forward = [r.sailing_id for r in _cheapest_per_route(rows)]
    backward = [r.sailing_id for r in _cheapest_per_route(rows[::-1])]
    assert forward == backward == [min(r.sailing_id for r in rows)]
