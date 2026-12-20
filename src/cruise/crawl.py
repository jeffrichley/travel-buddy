"""Get every Sailing a ticker query matches, past the site's 1,000-row display cap.

A query over the cap returns no rows, only the true count. So a query is fetched as
given; when the site answers "too many", it is split into smaller pieces and each piece
is fetched the same way, recursively, until every piece fits. Order of splitting: region
(leaf regions), then months, then `sd`/`td` day windows, then length (`n`), then line
(`l`). Pieces can overlap (regions overlap), so Sailings are de-duplicated on the way
out, on the FastDeal #.

Pure planning over a `Fetcher`: no archive, no database. Callers archive each page.
"""

import calendar
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from urllib.parse import parse_qs, urlencode, urlsplit

from cruise.http import SITE, Fetcher, Page
from cruise.ticker import TickerRow, parse_count, parse_ticker

Params = dict[str, list[str]]  # as `queries.ticker_params` builds them


def _first(params: Params, key: str, default: str = "") -> str:
    return params[key][0] if params.get(key) else default


# Region ids from the site's region list (47). A parent is walked as its children.
PARENT_REGIONS: dict[int, tuple[int, ...]] = {13: (42, 43, 44), 11: (91, 90)}
REGIONS: tuple[int, ...] = (
    16, 9, 31, 36, 80, 17, 49, 15, 48, 30, 84, 18, 83, 82, 42, 43, 44, 19, 51, 71,
    45, 68, 87, 37, 21, 88, 91, 90, 22, 33, 24, 86, 81, 39, 27, 14, 41, 25, 47, 89,
    50, 26, 34, 10, 35,
)  # fmt: skip
LINES: tuple[int, ...] = (
    105, 35, 55, 8, 11, 25, 12, 13, 6, 16, 60, 38, 124, 5, 58, 32, 29, 41, 107, 17,
    47, 101, 102, 109, 3, 113, 18, 117, 14, 123, 19, 48, 20, 49, 51, 45, 122, 15,
)  # fmt: skip
NIGHT_BUCKETS: tuple[int, ...] = (1, 2, 3, 4)  # 3-6, 7, 8-13, 14+ nights
CALENDAR_END = (2031, 11)  # the last month the site's dropdown offers


@dataclass(frozen=True)
class CrawledPage:
    """One page fetched while crawling.

    Attributes:
        url: The URL asked for.
        page: What came back (kept whole, so the caller can archive it).
        rows: The Sailings on it not already seen earlier in this crawl.
        truncated: The site said "too many" and no smaller query exists, so
            Sailings were left out.
    """

    url: str
    page: Page
    rows: list[TickerRow]
    truncated: bool = False


def region_of(url: str) -> int | None:
    """The single region id (`r`) a ticker URL asks for, else None."""
    values = parse_qs(urlsplit(url).query).get("r", [])
    return int(values[0]) if len(values) == 1 and values[0].isdigit() else None


def ticker_url_for(params: Params) -> str:
    """The `ticker.cfm` URL for a param dict."""
    query = urlencode(params, doseq=True)
    base = f"{SITE}/ticker.cfm"
    return f"{base}?{query}" if query else base


def _split_regions(params: Params) -> list[Params] | None:
    """One piece per listed region (a parent as its children); None if no smaller."""
    listed = [int(r) for r in params.get("r", []) if r.isdigit() and int(r) != 0]
    if not listed:
        wanted: list[int] = list(REGIONS)
    else:
        wanted = [
            leaf for region in listed for leaf in PARENT_REGIONS.get(region, (region,))
        ]
        wanted = list(dict.fromkeys(wanted))
        if len(wanted) == 1 and listed == wanted:
            return None
    return [{**params, "r": [str(child)]} for child in wanted]


def _month(value: str) -> tuple[int, int]:
    return int(value[:4]), int(value[4:])


def _month_param(year: int, month: int) -> str:
    return f"{year}{month}"


def _split_months(params: Params, today: date) -> list[Params] | None:
    first = (
        _month(_first(params, "sm")) if "sm" in params else (today.year, today.month)
    )
    last = _month(_first(params, "tm")) if "tm" in params else CALENDAR_END
    low, high = first[0] * 12 + first[1] - 1, last[0] * 12 + last[1] - 1
    if high <= low:
        return None
    mid = (low + high) // 2
    left_end = (mid // 12, mid % 12 + 1)
    right_start = ((mid + 1) // 12, (mid + 1) % 12 + 1)
    left = {k: v for k, v in params.items() if k != "td"}
    right = {k: v for k, v in params.items() if k != "sd"}
    return [
        {**left, "sm": [_month_param(*first)], "tm": [_month_param(*left_end)]},
        {**right, "sm": [_month_param(*right_start)], "tm": [_month_param(*last)]},
    ]


def _split_days(params: Params, today: date) -> list[Params] | None:
    year, month = (
        _month(_first(params, "sm")) if "sm" in params else (today.year, today.month)
    )
    first = int(_first(params, "sd", "1")) or 1
    last = int(_first(params, "td", "0")) or calendar.monthrange(year, month)[1]
    if last <= first:
        return None
    mid = (first + last) // 2
    base = {
        **params,
        "sm": [_month_param(year, month)],
        "tm": [_month_param(year, month)],
    }
    return [
        {**base, "sd": [str(first)], "td": [str(mid)]},
        {**base, "sd": [str(mid + 1)], "td": [str(last)]},
    ]


def _split_by(params: Params, key: str, values: tuple[int, ...]) -> list[Params] | None:
    if key in params:
        return None
    return [{**params, key: [str(value)]} for value in values]


def _single_month(params: Params, today: date) -> bool:
    first = _first(params, "sm") or _month_param(today.year, today.month)
    return first == _first(params, "tm")


def split(params: Params, today: date) -> list[Params] | None:
    """Break a query the site said is too big into smaller ones.

    Args:
        params: The ticker params that came back over the cap.
        today: Where an open start month begins.

    Returns:
        The pieces, which together cover the same Sailings (they may overlap), or
        None when no further split exists.
    """
    pieces = _split_regions(params)
    if pieces is None and not _single_month(params, today):
        pieces = _split_months(params, today)
    if pieces is None and _single_month(params, today):
        pieces = _split_days(params, today)
    if pieces is None:
        pieces = _split_by(params, "n", NIGHT_BUCKETS)
    if pieces is None:
        pieces = _split_by(params, "l", LINES)
    return pieces


def sailing_key(row: TickerRow) -> int:
    """What identifies a Sailing: its FastDeal #.

    One ship, date, start Port and length can be sold as several deals (packages, end
    Ports, prices); each is its own Sailing.
    """
    return row.fastdeal


def crawl(
    params: Params,
    fetcher: Fetcher,
    *,
    today: date,
    say: Callable[[str], None],
) -> Iterator[CrawledPage]:
    """Fetch a query, splitting it adaptively when it is over the row cap.

    Args:
        params: The ticker params (as `queries.ticker_params` builds them).
        fetcher: Fetches the ticker pages.
        today: Where an open start month begins.
        say: Prints a progress line.

    Yields:
        Each page fetched, in order, with the Sailings new to this crawl. A page that
        was over the cap is yielded too (with no rows) so the caller archives it.
    """
    seen: set[int] = set()
    pending = [params]
    while pending:
        current = pending.pop(0)
        url = ticker_url_for(current)
        page = fetcher.fetch(url)
        rows: list[TickerRow] = []
        cut = False
        count = parse_count(page.text)
        if count is not None:
            pieces = split(current, today)
            if pieces is None:
                say(f"Over the cap ({count} rows) and cannot be split further: {url}")
                cut = True
            else:
                say(f"{count} rows is over the cap; splitting {url}")
                pending = pieces + pending
        else:
            for row in parse_ticker(page.text, today):
                if sailing_key(row) not in seen:
                    seen.add(sailing_key(row))
                    rows.append(row)
        yield CrawledPage(url, page, rows, cut)
