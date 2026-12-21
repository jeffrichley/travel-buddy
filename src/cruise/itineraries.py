"""`catalog itineraries`: keep the itinerary of each long Sailing, fetched once.

A Journey's must-visit list counts a port of call only for a Sailing whose itinerary is
stored. Itineraries rarely change, so a Sailing that has one is never fetched again, and
a run that stops (the page cap, the site) leaves what it stored: the next call carries
on with the Sailings still missing.
"""

from collections.abc import Callable
from datetime import date, datetime

from cruise.detail import parse_itinerary
from cruise.http import Fetcher
from cruise.journey_verify import itinerary_url
from cruise.look import LoggedOutError
from cruise.repository import Repository

DEFAULT_MIN_NIGHTS = 30


def run_itineraries(  # noqa: PLR0913  (each argument is a seam faked in tests)
    repo: Repository,
    fetcher: Fetcher,
    *,
    now: datetime,
    min_nights: int,
    max_pages: int,
    say: Callable[[str], None],
) -> int:
    """Fetch and store the missing itineraries of upcoming Sailings of `min_nights`+.

    Args:
        repo: Where Sailings and itineraries are.
        fetcher: Fetches the itinerary tabs.
        now: The current time; Sailings leaving before today are skipped.
        min_nights: Fewest nights a Sailing has to be.
        max_pages: The page cap the fetcher enforces, to say how many pages this fetches.
        say: Prints a progress line.

    Returns:
        How many itineraries were stored (one per route: its FastDeal #s share it).

    Raises:
        LoggedOutError: A page redirected to `login.cfm`.
    """
    today: date = now.astimezone().date()
    missing = repo.sailings_lacking_itinerary(min_nights=min_nights, today=today)
    pages = min(len(missing), max_pages)
    say(
        f"Sailings of {min_nights}+ nights without an itinerary: {len(missing)}; "
        f"fetching {pages} {_plural(pages, 'page', 'pages')}."
    )
    stored = 0
    try:
        for found in missing:
            page = fetcher.fetch(itinerary_url(found.fastdeal))
            if "login.cfm" in page.url:
                raise LoggedOutError("The site asked for a login; run `cruise login`.")
            # An empty list is kept too: a page with no stops is not asked for again.
            repo.save_itinerary(found.sailing_id, parse_itinerary(page.text))
            stored += 1
    finally:  # a stop says what it kept
        say(f"Stored {stored} {_plural(stored, 'itinerary', 'itineraries')}.")
    return stored


def _plural(count: int, one: str, many: str) -> str:
    return one if count == 1 else many
