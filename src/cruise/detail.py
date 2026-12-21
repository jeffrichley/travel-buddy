"""Parse a Sailing's detail pages. Pure: text in, values out.

Two pages: `fastdeal.cfm?deal=N` (prices per cabin class, the title that marks a
Cruisetour, and links to the extra rate types) and `fastdeal_tab.cfm?deal=N&type=itinerary`
(the day table). Both are verified against saved real pages (`tests/samples/`).

On the detail page each cabin class is a set of `div.fastdeal-meta-container-outer.<class>`
blocks (class is inside, oceanview, balcony or suite; "Balcony Suite" is `suite`), whose
inner `div` is `brochure`, `new` (Our price; "Cheapest X" when sold out) or `you-save`,
each holding a `span.price-label` and a `span.price-amount`. A class the ship lacks has no
blocks. The standard page shows only the standard rate: Singles and package rates are
other pages, linked under "Click for additional rates" (`&disp=107`, `&pd=PLUS`). The
Singles page repeats the double-occupancy "Our X" line and adds "Single X" only where
there is a single price; its percentage is the Single Supplement, not a saving. A Sold Out sailing carries a banner image with `alt="Sold Out"`. No sample shows a
resident rate, so none is parsed.
"""

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

CABINS = ("inside", "oceanview", "balcony", "suite")
STANDARD = "standard"
RESIDENT = "resident"

_SPACES = re.compile(r"\s+")
_MONEY = re.compile(r"\$\s*([\d,]+)")
_PERCENT = re.compile(r"(\d+)\s*%")
_PORT = re.compile(r"port=(\d+)")
_TITLE = re.compile(
    r"(\d+)[- ]nights?\s+(land tour|hotel stay)\s+plus\s+(\d+)[- ]nights?\s+cruise",
    re.IGNORECASE,
)
_OUTER = "fastdeal-meta-container-outer"
_RATE_LINK = re.compile(r"fastdeal\.cfm\?deal=\d+&(?:disp|pd)=")
_SINGLES_DISP = "107"  # the page's `disp` value
_SINGLES = "singles"  # the rate type
_SINGLE_LABEL = "single "  # how a Singles page labels a single price


@dataclass(frozen=True)
class Package:
    """A Cruisetour's split: nights on land and at sea.

    Attributes:
        land_nights: Nights of the land tour or hotel stay (0 for a plain cruise).
        sea_nights: Nights of the cruise.
        kind: "land tour", "hotel stay", or "" for a plain cruise.
    """

    land_nights: int
    sea_nights: int
    kind: str = ""

    @property
    def is_cruisetour(self) -> bool:
        """Whether the Sailing carries land nights."""
        return self.land_nights > 0

    @property
    def label(self) -> str:
        """The tag shown wherever the Sailing appears ("" for a plain cruise)."""
        if not self.is_cruisetour:
            return ""
        return f"Cruisetour {self.land_nights} land + {self.sea_nights} sea"


@dataclass(frozen=True)
class DetailPrice:
    """One price line on a detail page.

    Attributes:
        cabin_class: inside, oceanview, balcony or suite.
        rate_type: standard, resident, age 55+, all included or singles.
        brochure: Brochure price, or None.
        price: Our price, or None when the class is sold out.
        savings_pct: "You Save" percent, or None.
    """

    cabin_class: str
    rate_type: str
    brochure: int | None
    price: int | None
    savings_pct: int | None


@dataclass(frozen=True)
class Detail:
    """What a detail page says.

    Attributes:
        prices: Every price line, page order.
        package: The title's land/sea split; None when no title line was found.
        sold_out: Whether the page carries the Sold Out banner.
        rate_links: Site paths of the pages for the other rate types, page order.
    """

    prices: list[DetailPrice]
    package: Package | None
    sold_out: bool
    rate_links: list[str]


SCENIC_MARK = "(cruising)"  # in an itinerary line the ship only passes, never docks


@dataclass(frozen=True)
class Stop:
    """One itinerary line.

    Attributes:
        day: The date text as shown ("Wednesday, June 2"; the site omits the year).
        port: The port text, with any "(Cruising)" mark or land-day prose.
        port_id: The site port id from the link, or None.
        arrive: Arrival time text ("" when none).
        depart: Departure time text ("" when none).
    """

    day: str
    port: str
    port_id: int | None
    arrive: str
    depart: str

    @property
    def is_call(self) -> bool:
        """Whether the ship docks here: a linked port, and not just scenic cruising."""
        return self.port_id is not None and SCENIC_MARK not in self.port.lower()


@dataclass
class _Cell:
    text: str
    hrefs: list[str]


class _Walker(HTMLParser):
    """Flatten a page to text chunks outside rows, and rows of cells."""

    def __init__(self) -> None:
        super().__init__()
        self.items: list[str | list[_Cell]] = []
        self._row: list[_Cell] | None = None
        self._cell: _Cell | None = None
        self._buf: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "tr":
            self._flush()
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._end_cell()
            self._cell = _Cell("", [])
        elif tag == "a" and self._cell is not None:
            self._cell.hrefs.extend(v for k, v in attrs if k == "href" and v)
        elif tag in ("br", "p", "div", "h1", "h2", "h3", "h4", "li"):
            self._buf.append(" ")
            if self._row is None:
                self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in ("td", "th"):
            self._end_cell()
        elif tag == "tr" and self._row is not None:
            self._end_cell()
            self.items.append(self._row)
            self._row = None
        elif tag in ("h1", "h2", "h3", "h4", "p", "div", "li") and self._row is None:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        self._buf.append(data)

    def _end_cell(self) -> None:
        if self._cell is not None and self._row is not None:
            self._cell.text = _clean("".join(self._buf))
            self._row.append(self._cell)
        self._cell = None
        self._buf = []

    def _flush(self) -> None:
        text = _clean("".join(self._buf))
        if text and self._row is None:
            self.items.append(text)
        self._buf = []


def _clean(text: str) -> str:
    return _SPACES.sub(" ", text).strip()


def _walk(html: str) -> _Walker:
    walker = _Walker()
    walker.feed(html)
    walker.close()
    walker._flush()
    return walker


def parse_package(text: str) -> Package | None:
    """The land/sea split from a title like "8-night land tour plus 10-night cruise".

    Returns:
        The split, or None when the text has no such title (a plain cruise's title has
        no "plus").
    """
    found = _TITLE.search(_clean(text))
    if found is None:
        return None
    return Package(int(found.group(1)), int(found.group(3)), found.group(2).lower())


@dataclass(frozen=True)
class _Block:
    cabin: str
    kind: str  # brochure, new or you-save
    label: str  # "Our Inside", "Single Inside", "You Save"
    amount: str


class _Page(HTMLParser):
    """Collect the price blocks, rate links, banner and plain text of a detail page."""

    def __init__(self) -> None:
        super().__init__()
        self.blocks: list[_Block] = []
        self.rate_links: list[str] = []
        self.sold_out = False
        self.text: list[str] = []
        self._cabin = ""
        self._kind = ""
        self._label: list[str] = []
        self._amount: list[str] | None = None
        self._in_label = False
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = {k: v or "" for k, v in attrs}
        classes = attr.get("class", "").split()
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "div" and _OUTER in classes:
            self._cabin = next((c for c in classes if c in CABINS), "")
            self._kind = ""
        elif tag == "div" and self._cabin:
            self._kind = next(
                (c for c in classes if c in ("brochure", "new", "you-save")),
                self._kind,
            )
        elif tag == "span" and "price-label" in classes:
            self._label = []
            self._in_label = True
        elif tag == "span" and "price-amount" in classes:
            self._amount = []
        elif tag == "a" and _RATE_LINK.search(attr.get("href", "")):
            self.rate_links.append(attr["href"])
        elif tag == "img" and "fastdeal-banner" in classes:
            self.sold_out = attr.get("alt", "").strip().lower() == "sold out"

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag == "span" and self._amount is not None:
            label = _clean("".join(self._label))
            amount = _clean("".join(self._amount))
            self.blocks.append(_Block(self._cabin, self._kind, label, amount))
            self._amount = None
        elif tag == "span":
            self._in_label = False

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        self.text.append(data)
        if self._amount is not None:
            self._amount.append(data)
        elif self._in_label:
            self._label.append(data)


def _prices(blocks: list[_Block], rate: str) -> list[DetailPrice]:
    if rate == _SINGLES:
        single = {
            b.cabin
            for b in blocks
            if b.kind == "new" and b.label.lower().startswith(_SINGLE_LABEL)
        }
        blocks = [b for b in blocks if b.cabin in single and b.kind != "you-save"]
    by_cabin: dict[str, dict[str, str]] = {}
    for block in blocks:
        if block.cabin:
            by_cabin.setdefault(block.cabin, {})[block.kind] = block.amount

    def money(text: str | None) -> int | None:
        found = _MONEY.search(text or "")
        return int(found.group(1).replace(",", "")) if found else None

    prices = []
    for cabin, kinds in by_cabin.items():
        percent = _PERCENT.search(kinds.get("you-save", ""))
        line = DetailPrice(
            cabin,
            rate,
            money(kinds.get("brochure")),
            money(kinds.get("new")),
            int(percent.group(1)) if percent else None,
        )
        if line.brochure is not None or line.price is not None:
            prices.append(line)
    return prices


def rate_type_of(url: str) -> str:
    """The rate type a detail-page URL shows: Singles `disp=107`, a package `pd=CODE`.

    Returns:
        "standard" for a plain `fastdeal.cfm?deal=N`.
    """
    query = parse_qs(urlsplit(url).query)
    if "pd" in query:
        return f"package {query['pd'][0].lower()}"
    if "disp" in query:
        return (
            _SINGLES
            if query["disp"][0] == _SINGLES_DISP
            else f"disp {query['disp'][0]}"
        )
    return STANDARD


def parse_detail(html: str, rate_type: str = STANDARD) -> Detail:
    """Parse `fastdeal.cfm?deal=N`: price lines, the package title, rate links.

    Args:
        html: The page.
        rate_type: The rate type the page shows (see `rate_type_of`); the markup
            itself never says.
    """
    page = _Page()
    page.feed(html)
    page.close()
    return Detail(
        _prices(page.blocks, rate_type),
        parse_package(" ".join(page.text)),
        page.sold_out,
        page.rate_links,
    )


def parse_itinerary(html: str) -> list[Stop]:
    """Parse the itinerary tab: one `Stop` per body row (Date, Port, Arrive, Depart).

    Land days of a Cruisetour have no times; their prose stays in `port`.
    """
    stops: list[Stop] = []
    for item in _walk(html).items:
        if isinstance(item, str) or len(item) < 4 or item[0].text.lower() == "date":  # noqa: PLR2004
            continue
        day, port, arrive, depart = item[:4]
        found = next((_PORT.search(h) for h in port.hrefs if _PORT.search(h)), None)
        stops.append(
            Stop(
                day.text,
                port.text,
                int(found.group(1)) if found else None,
                arrive.text,
                depart.text,
            )
        )
    return stops
