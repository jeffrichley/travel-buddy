from dataclasses import replace
from datetime import date

from cruise.filters import keeps, rate_type
from cruise.ports import Port, Ports
from cruise.queries import Search
from cruise.ticker import TickerRow

ROW = TickerRow(
    fastdeal=1,
    nights=10,
    start_date=date(2027, 6, 2),
    start_port_id=8,
    start_port_name="Seward",
    end_port_id=253,
    end_port_name="Vancouver",
    line="Regent",
    ship_id=932,
    ship_name="Explorer",
    rating=6.0,
    brochure_price=3000,
    price=1500,
    discount_pct=50,
    status="Reduced Again! Balcony!",
)
ANY = Search("a")


def test_no_filters_keeps_the_row():
    assert keeps(ANY, ROW)


def test_one_way_keeps_only_rows_that_end_elsewhere():
    one_way = Search("a", one_way=True)
    assert keeps(one_way, ROW)
    assert not keeps(one_way, replace(ROW, end_port_id=ROW.start_port_id))


def test_start_and_end_ports_or_within_each_and_across():
    assert keeps(Search("a", start_ports=(1, 8), end_ports=(253,)), ROW)
    assert not keeps(Search("a", start_ports=(1, 9), end_ports=(253,)), ROW)
    assert not keeps(Search("a", start_ports=(8,), end_ports=(1,)), ROW)


def test_price_per_night_and_discount_limits():
    assert keeps(Search("a", max_price=1500, max_per_night=150, min_discount=50), ROW)
    assert not keeps(Search("a", max_price=1499), ROW)
    assert not keeps(Search("a", max_per_night=149), ROW)
    assert not keeps(Search("a", min_discount=51), ROW)
    assert not keeps(Search("a", max_price=9999), replace(ROW, price=None))
    assert not keeps(Search("a", min_discount=1), replace(ROW, discount_pct=None))


def test_nights_range():
    assert keeps(Search("a", min_nights=10, max_nights=10), ROW)
    assert not keeps(Search("a", min_nights=11), ROW)
    assert not keeps(Search("a", max_nights=9), ROW)


def test_status_tags_are_ored_within_the_filter():
    assert keeps(Search("a", status=("onboard-credit", "reduced-again")), ROW)
    assert not keeps(Search("a", status=("onboard-credit",)), ROW)


def test_sold_out_is_excluded_unless_asked_for():
    sold = replace(ROW, status="Sold Out")
    assert not keeps(ANY, sold)
    assert keeps(Search("a", include_sold_out=True), sold)


def test_filters_and_across():
    assert not keeps(Search("a", max_price=9999, min_discount=99), ROW)


def test_resident_rate_tag_makes_its_own_rate_type():
    assert rate_type(ROW) == "standard"
    assert rate_type(replace(ROW, status="Resident Rate!")) == "resident"


def test_ports_are_compared_after_aliases_are_merged():
    ports = Ports([Port(9, "Seward B", None, None, "x", True, alias_of=8)])
    assert keeps(Search("a", start_ports=(9,)), ROW, ports)
    assert keeps(Search("a", start_ports=(8,)), replace(ROW, start_port_id=9), ports)
    aliased = replace(ROW, start_port_id=8, end_port_id=9)
    assert not keeps(Search("a", one_way=True), aliased, ports)
    assert keeps(Search("a", one_way=True), aliased)  # without Ports: ids differ
