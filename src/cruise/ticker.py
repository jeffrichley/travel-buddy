"""Parse `ticker.cfm` HTML into rows. Pure: text in, `TickerRow`s out.

The deal table is `table.ticker.deals`; each Sailing is a `<tr>` whose cells are
classed `fd n dt d e ls r br our p st`.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser

_DEAL = re.compile(r"deal=(\d+)")
_PORT = re.compile(r"port=(\d+)")
_SHIP = re.compile(r"shipid=(\d+)")
_SPACES = re.compile(r"\s+")
_COUNT = re.compile(r"search produced ([\d,]+) departures")


@dataclass(frozen=True)
class TickerRow:
    """One Sailing's row on the ticker.

    Attributes:
        fastdeal: The FastDeal number.
        nights: Nights, spanning the whole package for a Cruisetour.
        start_date: Sailing date.
        start_port_id: Row port id of the "Departs From" port.
        start_port_name: Its label.
        end_port_id: Row port id of the "Ends In" port.
        end_port_name: Its label.
        line: Cruise line name.
        ship_id: Site ship id (from `ship.cfm?shipid=`).
        ship_name: Ship name.
        rating: Ship rating, or None.
        brochure_price: Brochure price in USD, or None when not a number.
        price: Our price in USD for the class shown, or None.
        discount_pct: "You Save" percent, or None (the site also says "Info").
        status: The status cell's text, unparsed ("" when empty).
    """

    fastdeal: int
    nights: int
    start_date: date
    start_port_id: int
    start_port_name: str
    end_port_id: int
    end_port_name: str
    line: str
    ship_id: int
    ship_name: str
    rating: float | None
    brochure_price: int | None
    price: int | None
    discount_pct: int | None
    status: str


class _Cell:
    def __init__(self) -> None:
        self.text: list[str] = []
        self.links: list[tuple[str, str]] = []  # (href, link text)


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[dict[str, _Cell]] = []
        self._deals_depth = 0
        self._row: dict[str, _Cell] | None = None
        self._cell: _Cell | None = None
        self._href: str | None = None
        self._link_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        classes = (values.get("class") or "").split()
        if tag == "table":
            if self._deals_depth:
                self._deals_depth += 1
            elif "ticker" in classes and "deals" in classes:
                self._deals_depth = 1
        elif not self._deals_depth:
            return
        elif tag == "tr":
            self._row = {}
        elif tag == "td" and self._row is not None and classes:
            self._cell = _Cell()
            self._row[classes[0]] = self._cell
        elif tag == "a" and self._cell is not None:
            self._href = values.get("href") or ""
            self._link_text = []
        elif tag == "br" and self._cell is not None:
            self._cell.text.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self._deals_depth:
            self._deals_depth -= 1
        elif tag == "a" and self._cell is not None and self._href is not None:
            self._cell.links.append((self._href, _clean("".join(self._link_text))))
            self._href = None
        elif tag == "td":
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.text.append(data)
            if self._href is not None:
                self._link_text.append(data)


def _clean(text: str) -> str:
    return _SPACES.sub(" ", text.replace("\xa0", " ")).strip()


def _text(cell: _Cell | None) -> str:
    return _clean("".join(cell.text)) if cell else ""


def _int(text: str) -> int | None:
    digits = re.sub(r"[^\d]", "", text)
    is_number = "$" in text or text.endswith("%")
    return int(digits) if digits and is_number else None


def _id(cell: _Cell, pattern: re.Pattern[str], index: int = 0) -> tuple[int, str]:
    href, label = cell.links[index]
    match = pattern.search(href)
    if match is None:
        raise ValueError(f"no id in {href!r}")
    return int(match.group(1)), label


_STALE_DAYS = 30  # a yearless date this far before the fetch day is next year's


def _start_date(text: str, fetched_on: date) -> date:
    """The site leaves the year off dates in the year the page is served.

    Sailings on the ticker are upcoming, so a yearless date well before the fetch day
    (more than 30 days) is next year's: `Jan 3` seen on 2026-12-31 is 2027-01-03.
    """
    if "," in text:
        return datetime.strptime(text, "%b %d, %Y").date()
    found = datetime.strptime(f"{text}, {fetched_on.year}", "%b %d, %Y").date()
    if (fetched_on - found).days > _STALE_DAYS:
        found = found.replace(year=found.year + 1)
    return found


def _row(cells: dict[str, _Cell], fetched_on: date) -> TickerRow | None:
    fd = cells.get("fd")
    if fd is None or not fd.links or not _DEAL.search(fd.links[0][0]):
        return None  # a header row
    deal = _DEAL.search(fd.links[0][0])
    assert deal is not None
    start_id, start_name = _id(cells["d"], _PORT)
    end_id, end_name = _id(cells["e"], _PORT)
    ship_id, ship_name = _id(cells["ls"], _SHIP, 1)
    rating = _text(cells.get("r"))
    return TickerRow(
        fastdeal=int(deal.group(1)),
        nights=int(_text(cells["n"])),
        start_date=_start_date(_text(cells["dt"]), fetched_on),
        start_port_id=start_id,
        start_port_name=start_name,
        end_port_id=end_id,
        end_port_name=end_name,
        line=cells["ls"].links[0][1],
        ship_id=ship_id,
        ship_name=ship_name,
        rating=float(rating) if re.fullmatch(r"[\d.]+", rating) else None,
        brochure_price=_int(_text(cells.get("br"))),
        price=_int(_text(cells.get("our"))),
        discount_pct=_int(_text(cells.get("p"))),
        status=_text(cells.get("st")),
    )


def parse_ticker(html: str, fetched_on: date) -> list[TickerRow]:
    """Parse the deal rows out of a ticker page.

    Args:
        html: The page body.
        fetched_on: The local day the page was fetched: a date shown
            without a year is in that day's year.

    Returns:
        One row per Sailing in `table.ticker.deals`, in page order; empty for a login
        page, a "too many" page, or no matches.
    """
    collector = _Collector()
    collector.feed(html)
    rows = (_row(cells, fetched_on) for cells in collector.rows)
    return [row for row in rows if row is not None]


def parse_count(html: str) -> int | None:
    """The true row count a "too many departures" page reports.

    Args:
        html: The page body.

    Returns:
        The count the site says the search produced, or None when the page is not
        the over-the-cap message.
    """
    match = _COUNT.search(_clean(html))
    return int(match.group(1).replace(",", "")) if match else None


# The words the site puts in a status cell for a tag we also write ourselves (a verify
# verdict is stored as a ticker row would be); `parse_status` reads them back.
RESIDENT_WORDS = "Resident Rate"
SOLD_OUT_WORDS = "Sold Out"
SETTLED_WORDS = (
    "Settled"  # ours, not the site's: a price verify settled, not a row seen
)

_TAGS = {
    "reduced-again": re.compile(r"reduced\s+again", re.I),
    "onboard-credit": re.compile(r"onboard\s+credit", re.I),
    "resident-rate": re.compile(RESIDENT_WORDS.replace(" ", r"\s+"), re.I),
    "sold-out": re.compile(SOLD_OUT_WORDS.replace(" ", r"\s+"), re.I),
    "inside": re.compile(r"inside", re.I),
    "oceanview": re.compile(r"oceanview|ocean\s+view", re.I),
    "balcony": re.compile(r"balcony", re.I),
    "suite": re.compile(r"suite", re.I),
}
_PERCENT_OFF = re.compile(r"(\d+)\s*%\s*off", re.I)

TAG_NAMES = frozenset(_TAGS)


def parse_status(text: str) -> frozenset[str]:
    """Parse a status cell into tag names.

    Args:
        text: The `st` cell text, e.g. "Reduced Again! 25% Off Balcony!".

    Returns:
        Tags among: reduced-again, onboard-credit, resident-rate, sold-out, inside,
        oceanview, balcony, suite; plus `off:N` for "N% Off".
    """
    tags = {name for name, pattern in _TAGS.items() if pattern.search(text)}
    tags.update(f"off:{m.group(1)}" for m in _PERCENT_OFF.finditer(text))
    return frozenset(tags)


# The tag the site puts on a cheapest-class row whose price is not for an inside cabin.
_CABIN_WORDS = {"oceanview": "Oceanview!", "balcony": "Balcony!", "suite": "Suite!"}
_CABIN_TAGS = ("suite", "balcony", "oceanview")


def row_cabin(text: str) -> str:
    """The cabin class a cheapest-class row's price is for: its tag, else inside."""
    tags = parse_status(text)
    return next((cabin for cabin in _CABIN_TAGS if cabin in tags), "inside")


def status_words(
    *,
    resident: bool = False,
    sold_out: bool = False,
    settled: bool = False,
    cabin: str = "inside",
) -> str:
    """The status text that says these things: what `parse_status` and `is_*` read back.

    `cabin` is the class the price is for; the site's tag for it is written unless it
    is inside, which a row carries no tag for.
    """
    words = [
        word
        for word, on in (
            (RESIDENT_WORDS, resident),
            (SOLD_OUT_WORDS, sold_out),
            (SETTLED_WORDS, settled),
            (_CABIN_WORDS.get(cabin, ""), cabin in _CABIN_WORDS),
        )
        if on
    ]
    return " ".join(words)


def is_resident(text: str) -> bool:
    """Whether a status cell carries the Resident Rate tag."""
    return "resident-rate" in parse_status(text)


def is_sold_out(text: str) -> bool:
    """Whether a status cell carries the Sold Out tag."""
    return "sold-out" in parse_status(text)


def is_settled(text: str) -> bool:
    """Whether a status cell was written for a price verify settled."""
    return SETTLED_WORDS.lower() in text.lower()
