from pathlib import Path

import pytest

from cruise.detail import (
    DetailPrice,
    Package,
    parse_detail,
    parse_itinerary,
    parse_package,
    rate_type_of,
)
from helpers import cabin_prices, detail_html, price_block

SAMPLES = Path(__file__).parent / "samples"


def sample(name: str) -> str:
    return (SAMPLES / name).read_text()


def test_all_four_classes_give_brochure_our_price_and_savings():
    detail = parse_detail(sample("detail-25037-all-classes.html"))
    assert detail.prices == [
        DetailPrice("inside", "standard", 1700, 769, 55),
        DetailPrice("oceanview", "standard", 1819, 899, 51),
        DetailPrice("balcony", "standard", 2450, 1699, 31),
        DetailPrice("suite", "standard", 2749, 1799, 35),
    ]
    assert not detail.sold_out
    assert detail.package is None  # "7 nights departing ...": no land nights


def test_another_ordinary_page():
    prices = parse_detail(sample("detail-46016-singles-link.html")).prices
    assert [
        (p.cabin_class, p.brochure, p.price, p.savings_pct) for p in prices[:3]
    ] == [
        ("inside", 2054, 761, 63),
        ("oceanview", 2933, 1101, 62),
        ("balcony", 4063, 1590, 61),
    ]
    assert prices[3].cabin_class == "suite"
    assert prices[3].brochure == 9100


def test_a_class_the_ship_lacks_has_no_line():
    prices = parse_detail(sample("detail-27834-land-tour.html")).prices
    assert prices == [
        DetailPrice("balcony", "standard", 19600, 19600, 0),
        DetailPrice("suite", "standard", 21800, 21800, 0),  # "Balcony Suite"
    ]


def test_land_tour_title_gives_the_land_sea_split():
    detail = parse_detail(sample("detail-27834-land-tour.html"))
    assert detail.package == Package(8, 10, "land tour")
    assert detail.package.label == "Cruisetour 8 land + 10 sea"


def test_hotel_stay_title_and_sold_out_banner():
    detail = parse_detail(sample("detail-43054-hotel-stay-sold-out.html"))
    assert detail.package == Package(2, 7, "hotel stay")
    assert detail.sold_out
    # "Cheapest Oceanview": a price with no brochure or savings
    assert detail.prices == [
        DetailPrice("oceanview", "standard", None, 9620, None),
        DetailPrice("balcony", "standard", None, 11750, None),
    ]


def test_additional_rates_are_linked_not_inline():
    detail = parse_detail(sample("detail-25037-all-classes.html"))
    assert detail.rate_links == [
        "/fastdeal.cfm?deal=25037&disp=107",
        "/fastdeal.cfm?deal=25037&pd=PLUS",
        "/fastdeal.cfm?deal=25037&pd=PREMIER",
    ]
    only_singles = parse_detail(sample("detail-46016-singles-link.html"))
    assert only_singles.rate_links == ["/fastdeal.cfm?deal=46016&disp=107"]
    assert parse_detail(sample("detail-28222-no-extra-rates.html")).rate_links == []


def test_an_extra_rate_page_is_its_own_series():
    html = sample("detail-46016-singles-link.html")
    package = parse_detail(html, rate_type="package plus")
    assert {p.rate_type for p in package.prices} == {"package plus"}
    assert package.prices[0].price == 761


def test_a_singles_page_gives_only_its_single_prices():
    """Deal 45007: no "Single Inside", so $788 is the double-occupancy price."""
    html = detail_html(
        cabin_prices("Inside", 788, brochure=1728),
        price_block("brochure", "balcony", "Brochure Balcony", "$9,428"),
        price_block("", "balcony", "Our Balcony", "$5,009"),
        price_block("new hilite", "balcony", "Single Balcony", "$9,868"),
        price_block("you-save", "balcony", "Single Supplement", "97%"),
    )
    # the supplement is not a saving
    assert parse_detail(html, rate_type="singles").prices == [
        DetailPrice("balcony", "singles", 9428, 9868, None)
    ]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.vacationstogo.com/fastdeal.cfm?deal=5", "standard"),
        ("https://www.vacationstogo.com/fastdeal.cfm?deal=5&disp=107", "singles"),
        ("/fastdeal.cfm?deal=5&pd=PLUS", "package plus"),
    ],
)
def test_rate_type_of_an_url(url, expected):
    assert rate_type_of(url) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "2-night hotel stay plus 7-night cruise departing January 1",
            Package(2, 7, "hotel stay"),
        ),
        ("1-Night Hotel Stay plus 10-night cruise", Package(1, 10, "hotel stay")),
        ("7-night cruise departing June 1, 2027", None),
    ],
)
def test_parse_package(text, expected):
    assert parse_package(text) == expected


def test_package_labels():
    assert Package(8, 10, "land tour").label == "Cruisetour 8 land + 10 sea"
    assert Package(0, 7).label == ""
    assert not Package(0, 7).is_cruisetour


def test_page_without_prices_is_not_sold_out():
    detail = parse_detail("<p>Something else entirely</p>")
    assert detail.prices == []
    assert not detail.sold_out


def test_itinerary_of_a_cruisetour_has_land_days_then_ship_days():
    stops = parse_itinerary(sample("itinerary-27834-land-tour.html"))
    assert len(stops) == 25
    first = stops[0]
    assert (first.day, first.port_id) == ("Tuesday, June 22", 970)
    assert first.port == "Fairbanks, AK Hotel overnight."
    assert (first.arrive, first.depart) == ("", "")
    assert [s.port_id for s in stops[:4]] == [970, 970, 970, 1548]


def test_itinerary_of_an_ordinary_cruise():
    stops = parse_itinerary(sample("itinerary-25037.html"))
    assert [(s.day, s.port, s.port_id, s.arrive, s.depart) for s in stops[:3]] == [
        ("Tuesday, June 1", "Vancouver, BC, Canada", 253, "", "3:00pm"),
        ("Wednesday, June 2", "At Sea", None, "", ""),
        ("Thursday, June 3", "Juneau, AK", 118, "2:00pm", "10:00pm"),
    ]
    assert len(stops) == 8


def test_itinerary_sample():
    stops = parse_itinerary((SAMPLES / "itinerary-12577.html").read_text())
    assert len(stops) == 8
    first, cruising, sitka = stops[0], stops[1], stops[2]
    assert (first.day, first.port, first.port_id) == (
        "Wednesday, June 2",
        "Anchorage (Seward), AK",
        8,
    )
    assert (first.arrive, first.depart) == ("", "6:00pm")
    assert cruising.port == "Hubbard Glacier, AK (Cruising)"
    assert (sitka.arrive, sitka.depart) == ("9:00am", "5:00pm")
    assert stops[-1].port_id == 253


def test_itinerary_land_days_keep_their_prose():
    html = (
        '<table id="FastdealItinerary"><thead><tr><td>Date</td><td>Port</td>'
        "<td>Arrive</td><td>Depart</td></tr></thead><tbody>"
        '<tr class="tr_content"><td>Tuesday, June 22</td>'
        '<td><a href="/cruiseports/viewport.cfm?port=5">Fairbanks, AK</a> Hotel overnight.</td>'
        "<td></td><td></td></tr>"
        '<tr class="tr_content"><td>Wednesday, June 30</td><td>Juneau, AK</td><td></td><td>Embark</td></tr>'
        "</tbody></table>"
    )
    stops = parse_itinerary(html)
    assert [s.port for s in stops] == ["Fairbanks, AK Hotel overnight.", "Juneau, AK"]
    assert stops[1].port_id is None
    assert stops[1].depart == "Embark"
