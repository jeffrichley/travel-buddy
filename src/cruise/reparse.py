"""`reparse`: rebuild Sailings and observations from the raw pages kept in the store.

No network: it reads the archive and runs each page through the same parse-and-store
step `look` uses, in run order. Runs, page records, firing logs and Watch state stay.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from cruise.archive import read_page
from cruise.catalog import LABEL as CATALOG_LABEL
from cruise.crawl import region_of, sailing_key
from cruise.detail import STANDARD, parse_detail, rate_type_of
from cruise.journey_source import JOURNEY_PREFIX
from cruise.journey_verify import SEARCH_NAME as VERIFY_NAME
from cruise.journey_verify import record_main_page
from cruise.look import ingest_page
from cruise.ports import Ports
from cruise.queries import Search, cabin_for_url
from cruise.repository import CABINS, CHEAPEST, SEARCH_CABIN, Repository
from cruise.ticker import parse_ticker

_DETAIL_PAGE = "/fastdeal.cfm"


def _deal_of(url: str) -> int | None:
    """The FastDeal number a detail-page URL asks for, else None."""
    parsed = urlsplit(url)
    deal = parse_qs(parsed.query).get("deal", [""])[0]
    return int(deal) if parsed.path.endswith(_DETAIL_PAGE) and deal.isdigit() else None


def _cabin_of(url: str) -> str:
    """The cabin a verify settled, as `journey_verify.cabin_note` kept it on the page."""
    note = parse_qs(urlsplit(url).fragment).get("cabin", [CHEAPEST])[0]
    return note if note in CABINS else CHEAPEST


def _reparse_detail(
    repo: Repository, run_id: int, url: str, text: str, member_zip: str | None
) -> None:
    """Rebuild what a detail page gave (verify).

    That is its Price Observations and, for a Sailing's own page, what it settled for
    the Journey search (Sold Out included).
    """
    deal = _deal_of(url)
    sailing_id = None if deal is None else repo.sailing_for_fastdeal(deal)
    if sailing_id is None:
        return
    rate = rate_type_of(url)
    detail = parse_detail(text, rate)
    cabin = _cabin_of(url)
    if rate != STANDARD:  # a linked page: its own series, never read by the search
        for line in detail.prices:
            repo.record_detail_price(run_id, sailing_id, line, member_zip=member_zip)
        return
    record_main_page(
        repo,
        run_id,
        sailing_id,
        detail,
        repo.search_price(sailing_id, cabin),
        member_zip,
        cabin,
    )


@dataclass(frozen=True)
class ReparseSummary:
    """What a reparse did.

    Attributes:
        pages: How many kept pages were read.
    """

    pages: int


def run_reparse(
    store: Path,
    repo: Repository,
    *,
    say: Callable[[str], None],
    searches: Mapping[str, Search] | None = None,
    ports: Ports | None = None,
) -> ReparseSummary:
    """Clear the derived tables and rebuild them from every kept page.

    Each run keeps the member zip its observations had; a page is read before
    anything is cleared, so a missing archive file fails with the store untouched.

    Args:
        store: The store directory (the archive lives under it).
        repo: The store's database.
        say: Prints a progress line.
        searches: The saved Searches and Watches' Searches by name, for their filters; a page whose Search
            is gone is reparsed under default filters.
        ports: The Ports, to merge Port Aliases in the Searches' port filters.

    Returns:
        The count of pages read.
    """
    pages = [(page, read_page(store, page.path)) for page in repo.pages()]
    zips = repo.run_member_zips()
    days = repo.run_days()
    repo.clear_derived()
    seen: set[tuple[object, ...]] = set()
    current: int | None = None
    for page, text in pages:
        if current is not None and page.run_id != current:
            repo.replay_relinks(current)
        current = page.run_id
        say(f"Reparsing run {page.run_id} {page.search_name} ...")
        if page.search_name == VERIFY_NAME:  # detail pages: prices only
            _reparse_detail(repo, page.run_id, page.url, text, zips.get(page.run_id))
            continue
        # Catalog and Journey pages record observations only, never Search hits.
        is_journey = page.search_name.startswith(JOURNEY_PREFIX)
        is_search = page.search_name != CATALOG_LABEL and not is_journey
        search = (searches or {}).get(page.search_name) or Search(page.search_name)
        cabin = cabin_for_url(page.url)
        if is_journey:  # Journey pages are the cheapest class
            cabin = SEARCH_CABIN
        rows = []
        for row in parse_ticker(text, days[page.run_id]):
            key = (page.run_id, page.search_name, cabin, sailing_key(row))
            if key not in seen:  # split pieces overlap
                seen.add(key)
                rows.append(row)
        ingest_page(
            repo,
            page.run_id,
            search,
            rows,
            member_zip=zips.get(page.run_id),
            cabin=cabin,
            region=None if is_journey else region_of(page.url),
            hits=is_search,
            ports=ports,
        )
    if current is not None:
        repo.replay_relinks(current)
    repo.reparsed()
    return ReparseSummary(len(pages))
