from datetime import date
from pathlib import Path

from cruise.ticker import TickerRow, parse_count, parse_ticker

FETCHED = date(2026, 12, 19)
SAMPLE = Path(__file__).parent / "samples" / "ticker-alaska-jun2027-balcony.html"


def _rows() -> list[TickerRow]:
    return parse_ticker(SAMPLE.read_text(), FETCHED)


def test_sample_yields_the_seven_deal_rows_and_not_the_headers():
    assert [r.fastdeal for r in _rows()] == [
        28271,
        25037,
        12577,
        13523,
        15881,
        33344,
        58751,
    ]


def test_row_cells_are_extracted():
    row = _rows()[2]
    assert row == TickerRow(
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


def test_round_trip_row_has_the_same_start_and_end_port():
    row = _rows()[0]
    assert row.start_port_id == row.end_port_id == 313


def test_missing_and_non_numeric_cells_become_none():
    html = """<table class="ticker deals"><tr>
    <td class="fd"><a href="/fastdeal.cfm?deal=39650">#39650</a></td>
    <td class="n">15</td><td class="dt">Jun 27,<br/>2027&nbsp;</td>
    <td class="d"><a href="/cruiseports/viewport.cfm?port=970">Fairbanks, AK</a></td>
    <td class="e"><a href="/cruiseports/viewport.cfm?port=12">Juneau, AK</a></td>
    <td class="ls"><a href="/x.cfm">ACL</a> / <a href="/ship.cfm?shipid=5">American Constitution</a></td>
    <td class="br">-</td><td class="our">$14,425</td><td class="p">Info</td>
    <td class="st"></td></tr></table>"""
    row = parse_ticker(html, FETCHED)[0]
    assert (row.rating, row.brochure_price, row.discount_pct) == (None, None, None)
    assert (row.price, row.status) == (14425, "")


def test_login_page_has_no_rows():
    assert parse_ticker("<html><body>log in</body></html>", FETCHED) == []


def test_too_many_page_reports_its_true_count():
    html = "<p>Too many departures to display... Your search produced 1,936 departures, which are too many.</p>"
    assert parse_count(html) == 1936


def test_pages_that_fit_have_no_count():
    assert parse_count(SAMPLE.read_text()) is None


def test_status_cell_is_parsed_into_tags():
    from cruise.ticker import parse_status

    tags = parse_status(
        "Reduced Again! Onboard Credit! Resident Rate! 25% Off Balcony!"
    )
    assert tags == {
        "reduced-again",
        "onboard-credit",
        "resident-rate",
        "off:25",
        "balcony",
    }
    assert parse_status("Sold Out") == {"sold-out"}
    assert parse_status("Oceanview! Suite! Inside!") == {"oceanview", "suite", "inside"}
    assert parse_status("") == frozenset()


def _without_year(html: str) -> str:
    # The live ticker leaves the year off dates in the year the page is served.
    return html.replace("Jun 2,<br/>2027&nbsp;", "Jun 2&nbsp;")


def test_a_date_without_a_year_is_in_the_year_the_page_was_fetched():
    rows = parse_ticker(_without_year(SAMPLE.read_text()), date(2027, 5, 1))
    assert rows[2].start_date == date(2027, 6, 2)
    assert rows[0].start_date == date(2027, 6, 1)


def test_a_date_without_a_year_follows_the_fetch_day_not_the_clock():
    rows = parse_ticker(_without_year(SAMPLE.read_text()), date(2026, 1, 5))
    assert rows[2].start_date == date(2026, 6, 2)


def test_a_date_without_a_year_that_has_already_passed_is_next_year():
    # Sailings on the ticker are upcoming: "Jan 3" seen on Dec 31 is next January.
    html = SAMPLE.read_text().replace("Jun 2,<br/>2027&nbsp;", "Jan 3&nbsp;")
    rows = parse_ticker(html, date(2026, 12, 31))
    assert rows[2].start_date == date(2027, 1, 3)


def test_a_date_without_a_year_a_few_days_back_stays_in_the_fetch_year():
    html = SAMPLE.read_text().replace("Jun 2,<br/>2027&nbsp;", "Dec 25&nbsp;")
    rows = parse_ticker(html, date(2026, 12, 31))
    assert rows[2].start_date == date(2026, 12, 25)


def test_the_status_words_we_write_are_the_ones_we_read():
    from cruise.ticker import (
        is_resident,
        is_settled,
        is_sold_out,
        parse_status,
        status_words,
    )

    text = status_words(resident=True, sold_out=True, settled=True)
    assert parse_status(text) == {"resident-rate", "sold-out"}
    assert (is_resident(text), is_sold_out(text), is_settled(text)) == (
        True,
        True,
        True,
    )
    plain = status_words()
    assert (is_resident(plain), is_sold_out(plain), is_settled(plain)) == (False,) * 3
    assert not is_settled("Balcony! Sold Out")
