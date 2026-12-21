"""Doubles and builders shared by the suite."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from cruise.cli import Deps
from cruise.cookies import COOKIE_NAMES
from cruise.detail import Stop
from cruise.filters import rate_type
from cruise.http import SITE, Fetcher, Page
from cruise.journey_verify import itinerary_url
from cruise.ports import Place
from cruise.repository import Repository
from cruise.ticker import TickerRow, parse_ticker

JUN = date(2027, 6, 1)
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


class FakeFetcher:
    """A `Fetcher` that replays canned pages by URL and records what it was asked."""

    def __init__(self, pages: dict[str, Page]) -> None:
        self.pages = pages
        self.requested: list[str] = []

    def fetch(self, url: str) -> Page:
        self.requested.append(url)
        return self.pages[url]


class NoTickerFetcher(FakeFetcher):
    """A `FakeFetcher` that fails the test on any ticker URL it has no page for.

    Journeys read the stored catalog, so a ticker fetch there is a bug. A Search that
    is meant to fetch lists its URL in `pages`. With `blank`, any other page (a detail
    page, say) is an empty one rather than an error.
    """

    blank = False

    def fetch(self, url: str) -> Page:
        if self.blank and url not in self.pages and "ticker.cfm" not in url:
            self.requested.append(url)
            return Page(url, 200, "<html></html>")
        if "ticker.cfm" in url and url not in self.pages:
            raise AssertionError(f"unexpected ticker fetch: {url}")
        return super().fetch(url)


class FakeBrowser:
    """A `LoginBrowser` that hands back fixed cookies, or fails, without opening anything."""

    def __init__(self, cookies: dict[str, str], error: Exception | None = None) -> None:
        self.cookies = cookies
        self.error = error
        self.opened = 0

    def login(self) -> dict[str, str]:
        self.opened += 1
        if self.error is not None:
            raise self.error
        return self.cookies


def row_html(deal, day, nights, start, end, price, status="", ship=None) -> str:  # noqa: ANN001
    """One ticker table row, as the site writes it (the ship defaults to one per deal)."""
    ship = deal if ship is None else ship
    return (
        f'<tr><td class="fd"><a href="/fastdeal.cfm?deal={deal}">#{deal}</a></td>'
        f'<td class="n">{nights}</td><td class="dt">{day:%b} {day.day},<br/>{day.year}</td>'
        f'<td class="d"><a href="/cruiseports/viewport.cfm?port={start}">P{start}</a></td>'
        f'<td class="e"><a href="/cruiseports/viewport.cfm?port={end}">P{end}</a></td>'
        f'<td class="ls"><a href="/l.cfm">Line</a> / <a href="/ship.cfm?shipid={ship}">Ship{ship}</a></td>'
        f'<td class="r">4.5</td><td class="br">$9,999</td><td class="our">${price:,}</td>'
        f'<td class="p">10%</td><td class="st">{status}</td></tr>'
    )


def price_block(kind: str, cabin: str, label: str, text: str) -> str:
    """One brochure / new (our price) / you-save block, as the detail page writes it."""
    return (
        f'<div class="fastdeal-meta-container-outer {cabin}">'
        f'<div class="fastdeal-meta-container-inner {kind}">'
        f'<span class="price-label">{label}</span>'
        f'<span class="price-amount"><a href="/currconv.cfm">{text}</a></span>'
        "</div></div>"
    )


def cabin_prices(
    cabin: str, ours: int, brochure: int = 9999, whose: str = "Our"
) -> str:
    """The brochure, price and you-save blocks of one cabin class.

    `whose` is "Single" for the price a Singles page adds.
    """
    css = {"Oceanview": "oceanview", "Balcony Suite": "suite"}.get(cabin, cabin.lower())
    return (
        price_block("brochure", css, f"Brochure {cabin}", f"${brochure:,}")
        + price_block("new", css, f"{whose} {cabin}", f"${ours:,}")
        + price_block("you-save", css, "You Save", "10%")
    )


def detail_html(
    *blocks: str,
    title: str = "7 nights departing June 1, 2027",
    sold_out: bool = False,
    links: str = "",
) -> str:
    """A `fastdeal.cfm` page in the site's markup (see `cruise.detail`)."""
    banner = "Sold Out" if sold_out else "Limited Availability"
    more = f"<div>Click for additional rates: {links}</div>" if links else ""
    return (
        f"<h1>FastDeal # 1</h1><br/>{title}"
        f"<img class='fastdeal-banner' alt='{banner}'/>"
        f"<div class='col-6'>{''.join(blocks)}</div>{more}"
    )


def page_html(*rows: str) -> str:
    """A ticker page holding `rows`."""
    return f'<table class="ticker deals">{"".join(rows)}</table>'


def hop_url(port, lo, hi) -> str:  # noqa: ANN001
    """The ticker URL a Journey source fetches for departures from a Port."""
    return (
        f"{SITE}/ticker.cfm?sm={lo.year}{lo.month}&tm={hi.year}{hi.month}"
        f"&sd={lo.day}&td={hi.day}&d={port}"
    )


BASE_ROW = TickerRow(
    fastdeal=1,
    nights=7,
    start_date=date(2027, 6, 2),
    start_port_id=8,
    start_port_name="Seward, AK",
    end_port_id=253,
    end_port_name="Vancouver, BC",
    line="Regent",
    ship_id=932,
    ship_name="Explorer",
    rating=6.0,
    brochure_price=9000,
    price=3000,
    discount_pct=50,
    status="",
)


def deal_of(row: TickerRow) -> int:
    """A stable FastDeal # per ship, start date, start Port and length (one deal each)."""
    return (
        row.ship_id * 1_000_003
        + row.start_date.toordinal() * 101
        + row.start_port_id * 7
        + row.nights
    )


def ship(
    name: str, ship_id: int, price: int, status: str = "", **fields: object
) -> TickerRow:
    """A ticker row for one ship at a price; other fields override `BASE_ROW`.

    Unless `fastdeal` is given, the # follows the ship, date, start Port and nights, so
    the same Sailing keeps its # from look to look.
    """
    row = replace(
        BASE_ROW,
        ship_name=name,
        ship_id=ship_id,
        price=price,
        status=status,
        **fields,  # type: ignore[arg-type]
    )
    return row if "fastdeal" in fields else replace(row, fastdeal=deal_of(row))


def watch_row(price: int, status: str = "", discount: int | None = 10) -> TickerRow:
    """A ticker row of one Sailing, for Watch tests."""
    return TickerRow(
        1, 7, date(2027, 6, 1), 10, "Seattle", 10, "Seattle", "Line", 5, "Ship",
        4.0, 2000, price, discount, status,
    )  # fmt: skip


def record_look(  # noqa: PLR0913  (a run's rows and the context they were seen in)
    repo: Repository,
    at: datetime,
    rows: list[TickerRow],
    *,
    search: str | None = None,
    region: int | None = None,
    rate: str = "standard",
    cabin: str = "inside",
) -> int:
    """Start a run at `at`, record `rows` under it, and hit `search` for each if named.

    The run keeps a page, as a real look does.
    """
    run = repo.start_run(at)
    repo.record_page(run, search or "search", f"{SITE}/ticker.cfm", "page.html")
    for row in rows:
        sailing = repo.record_observation(
            run, row, cabin_class=cabin, rate_type=rate, member_zip=None, region=region
        )
        if search is not None:
            repo.record_hit(run, search, sailing, cabin)
    return run


def seed_catalog(
    home: Path,
    *rows: str,
    at: datetime = NOW - timedelta(hours=1),
    label: str = "catalog",
    cabin: str = "inside",
) -> int:
    """Record ticker `rows` (from `row_html`) as one run started at `at`, like a refresh."""
    repo = Repository(home / "cruise.db")
    try:
        run = repo.start_run(at)
        repo.record_page(run, label, f"{SITE}/ticker.cfm", "page.html")
        for parsed in parse_ticker(page_html(*rows), date(2026, 12, 19)):
            repo.record_observation(
                run,
                parsed,
                cabin_class=cabin,
                rate_type=rate_type(parsed),
                member_zip=None,
            )
        return run
    finally:
        repo.close()


JOURNEY_PORTS = """
[ports.1]
name = "Seattle, WA"
source = "hand"
checked = true

[ports.2]
name = "Juneau, AK"
source = "hand"
checked = true

[ports.3]
name = "Vancouver, BC"
source = "hand"
checked = true

[ports.22]
name = "Juneau (alias), AK"
source = "hand"
checked = true
alias_of = 2
"""


def journey_world(
    home: Path, at: datetime = NOW - timedelta(hours=1)
) -> tuple[Deps, FakeFetcher]:
    """A store with a catalog, a session and ports where `JOURNEY_ARGS` finds one Journey.

    The fetcher fails on any ticker URL: Journeys read the catalog.
    """
    (home / "cookies.json").write_text(json.dumps({n: "v" for n in COOKIE_NAMES}))
    (home / "ports.toml").write_text(JOURNEY_PORTS)
    d = lambda n: JUN + timedelta(days=n)  # noqa: E731
    seed_catalog(
        home,
        row_html(1, JUN, 7, 1, 2, 700),
        # Jun 8: arrives at the alias 22; chains with a sailing leaving the dock 2.
        row_html(2, d(9), 7, 2, 3, 1400, "Resident Rate"),
        row_html(3, d(9), 5, 2, 3, 99, "Sold Out"),
        at=at,
    )
    fetcher = NoTickerFetcher({})

    def make_fetcher(jar: dict[str, str]) -> Fetcher:
        return fetcher

    deps = Deps(
        home,
        FakeBrowser({}),
        make_fetcher,
        clock=lambda: NOW,
        ports_path=home / "ports.toml",
    )
    return deps, fetcher


JOURNEY_ARGS = [
    "journey",
    "find",
    "1",
    "--end",
    "3",
    "--from",
    "2027-06-01",
    "--to",
    "2027-06-10",
]


def itinerary_tab(*stops: Stop) -> str:
    """An itinerary tab (`fastdeal_tab.cfm`) listing `stops`, as the site writes it."""
    body = ""
    for stop in stops:
        link = (
            f'<a href="/cruiseports/viewport.cfm?port={stop.port_id}">{stop.port}</a>'
            if stop.port_id
            else stop.port
        )
        body += (
            f'<tr class="tr_content"><td nowrap>{stop.day}</td><td>{link}</td>'
            f"<td>{stop.arrive}</td><td>{stop.depart}</td></tr>"
        )
    return (
        "<table><thead><tr><td>Date</td><td>Port</td><td>Arrive</td><td>Depart</td>"
        f"</tr></thead><tbody>{body}</tbody></table>"
    )


def call(port_id: int, name: str) -> Stop:
    """A stop where the ship docks."""
    return Stop("Mon, Jun 7", name, port_id, "8:00am", "6:00pm")


class IndiaGeocoder:
    """A geocoder that puts every name in India."""

    def geocode(self, query: str) -> Place:
        return Place(19.0, 72.8, query, "India")


def itinerary_world(home: Path) -> tuple[Deps, NoTickerFetcher]:
    """`journey_world` plus long Sailings: 10 (40 nights) and 13 (31) lack an itinerary,
    12 (35) has one, 11 (7 nights) is too short. Tabs for 10 and 13 call at Port 500.
    """
    deps, fetcher = journey_world(home)
    seed_catalog(
        home,
        row_html(10, JUN, 40, 1, 3, 4000),
        row_html(11, JUN, 7, 1, 3, 700),
        row_html(12, JUN, 35, 1, 3, 3500),
        row_html(13, JUN + timedelta(days=1), 31, 1, 3, 3100),
    )
    repo = Repository(home / "cruise.db")
    sailing = repo.sailing_for_fastdeal(12)
    assert sailing is not None
    repo.save_itinerary(sailing, [call(0, "At Sea")])
    repo.close()
    tab = itinerary_tab(
        call(1, "Seattle, WA"), call(500, "Mumbai, India"), call(3, "Vancouver, BC")
    )
    for deal in (10, 13):
        url = itinerary_url(deal)
        fetcher.pages[url] = Page(url, 200, tab)
    return replace(
        deps, ports_path=home / "ports.toml", geocoder=IndiaGeocoder()
    ), fetcher


def stored_itineraries(home: Path, *deals: int) -> dict[int, bool]:
    """Per FastDeal #, whether its Sailing has a stored itinerary."""
    repo = Repository(home / "cruise.db")
    try:
        found = {}
        for deal in deals:
            sailing = repo.sailing_for_fastdeal(deal)
            assert sailing is not None
            found[deal] = repo.itinerary(sailing) is not None
        return found
    finally:
        repo.close()
