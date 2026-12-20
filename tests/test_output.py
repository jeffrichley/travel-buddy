from datetime import date

from rich.console import Console

from cruise.output import sailings_table
from cruise.repository import Match


def _match(price: int, nights: int, **kw) -> Match:
    base = dict(
        sailing_id=1,
        fastdeal=12577,
        start_date=date(2027, 6, 2),
        nights=nights,
        line="Regent",
        ship_name="Seven Seas Explorer",
        start_port_name="Anchorage (Seward), AK",
        end_port_name="Vancouver, BC, Canada",
        price=price,
        discount_pct=62,
        status_tags="Balcony!",
    )
    return Match(**(base | kw))


def _render(matches: list[Match]) -> str:
    console = Console(width=200, record=True, force_terminal=False)
    console.print(sailings_table("alaska-june", matches))
    return console.export_text()


def test_table_shows_price_and_per_night_per_sailing():
    text = _render([_match(7599, 7)])
    assert "alaska-june" in text
    assert "$7,599" in text
    assert "$1,086" in text  # 7599 / 7 per night
    assert "Seven Seas Explorer" in text
    assert "Jun 2, 2027" in text


def test_table_keeps_the_order_it_is_given():
    text = _render([_match(1000, 10, ship_name="Cheap One"), _match(9000, 10)])
    assert text.index("Cheap One") < text.index("Seven Seas Explorer")


def _firing(**kw):
    from datetime import UTC, datetime

    from cruise.repository import Firing

    base = dict(
        run_id=1, at=datetime(2026, 12, 18, tzinfo=UTC), watch="cheap",
        condition="price:1500", sailing_id=1, start_date=date(2027, 6, 2), nights=7,
        line="Regent", ship_name="Explorer", cabin_class="balcony",
        rate_type="standard", price=1400, again=False,
    )  # fmt: skip
    return Firing(**(base | kw))


def test_fired_table_shows_condition_price_per_night_and_the_again_tag():
    from cruise.output import fired_table

    console = Console(width=200, record=True, force_terminal=False)
    console.print(fired_table([_firing(again=True)]))
    text = console.export_text()
    for expected in ("cheap", "Explorer", "price ≤ $1,500", "$1,400 (again)", "$200"):
        assert expected in text


def test_fired_table_flags_resident_rows():
    from cruise.output import fired_table

    console = Console(width=200, record=True, force_terminal=False)
    console.print(fired_table([_firing(rate_type="resident")]))
    assert "may need residency proof" in console.export_text()


def test_cruisetour_is_tagged_in_search_and_fired_lists():
    from cruise.detail import Package
    from cruise.output import fired_table

    console = Console(width=200, record=True, force_terminal=False)
    console.print(sailings_table("s", [_match(7599, 18, package=Package(8, 10))]))
    console.print(fired_table([_firing(package=Package(8, 10))]))
    assert console.export_text().count("Cruisetour 8 land + 10 sea") == 2


def test_journey_legs_show_cruisetour_and_standard_price_beside_resident():
    from cruise.detail import Package
    from cruise.journey import Departure, Journey
    from cruise.output import journeys_view

    leg = Departure(
        1, 1, 2, date(2027, 6, 1), 18, 7000, "ACL", "Ranger", "A", "B",
        resident=True, standard_price=9000, package=Package(8, 10, "land tour"),
    )  # fmt: skip
    console = Console(width=200, record=True, force_terminal=False)
    console.print(journeys_view("t", [Journey((leg,))]))
    text = console.export_text()
    assert "standard $9,000" in text
    assert "Cruisetour 8 land + 10 sea" in text


def test_look_alike_deals_are_told_apart_by_end_port_and_then_by_number():
    from cruise.output import fired_table, still_firing_lines

    ends = [
        _match(1000, 12, sailing_id=1, fastdeal=1, end_port_name="Seward"),
        _match(1100, 12, sailing_id=2, fastdeal=2, end_port_name="Seward"),
        _match(1200, 12, sailing_id=3, fastdeal=3, end_port_name="Whittier"),
        _match(1300, 7, sailing_id=4, fastdeal=4),
    ]
    text = _render(ends)
    assert "-> Seward · #1" in text
    assert "-> Seward · #2" in text
    assert (
        "-> Whittier\n" in text.replace(" │", "").replace("│ ", "")
        or "Whittier" in text
    )
    assert "#3" not in text  # the route already tells it from the others
    assert "#4" not in text
    firings = [
        _firing(fastdeal=1, end_port_name="Seward"),
        _firing(fastdeal=2, end_port_name="Whittier"),
        _firing(fastdeal=3, end_port_name="Whittier"),
        _firing(fastdeal=4, end_port_name="Whittier", condition="price:900"),
    ]
    console = Console(width=240, record=True, force_terminal=False)
    console.print(fired_table(firings))
    fired = console.export_text()
    assert "ends Seward" in fired
    assert "ends Whittier · #2" in fired
    assert "ends Whittier · #3" in fired
    assert "#4" not in fired  # another condition: not a look-alike
    assert "ends Seward" in still_firing_lines(firings)[0]


def _was(day: int, price: int):
    from cruise.repository import EarlierPrice

    return EarlierPrice(date(2026, 12, day), price)


def test_fired_table_says_a_drop_only_returns_to_an_earlier_price():
    from cruise.output import fired_table

    console = Console(width=200, record=True)
    firing = _firing(condition="drop_pct:5", earlier=_was(18, 1400))
    console.print(fired_table([firing]))
    assert "(was $1,400 on Dec 18)" in console.export_text()


def test_fired_notice_has_one_line_per_sailing_and_counts_the_rest():
    from cruise.output import fired_notice

    one = _firing(condition="drop_pct:5", earlier=_was(18, 1400))
    title, text = fired_notice(
        [one, _firing(condition="drop_amount:5", earlier=_was(18, 1400))]
    )
    assert title == "Cruise: 1 new price alert"
    assert text == "Explorer Jun 2, 2027, balcony: $1,400 (was $1,400 on Dec 18)"

    _, text = fired_notice([_firing(rate_type="resident")])
    assert "residency proof" in text

    title, text = fired_notice([_firing(price=p) for p in range(1, 6)])
    assert title == "Cruise: 5 new price alerts"
    assert text.splitlines()[-1] == "and 2 more"
    assert len(text.splitlines()) == 4
