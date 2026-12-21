"""`catalog itineraries`: keep the itinerary of each long Sailing, fetched once.

A Journey's must-visit list counts a port of call only for a Sailing whose itinerary is
stored. Itineraries rarely change, so a Sailing that has one is never fetched again, and
a run that stops (the page cap, the site) leaves what it stored: the next call carries
on with the Sailings still missing.
"""

from collections.abc import Callable
from datetime import date, datetime, timedelta

from cruise.detail import parse_itinerary
from cruise.http import Fetcher
from cruise.journey_verify import itinerary_url
from cruise.look import LoggedOutError
from cruise.repository import MARKET_FRESH_DAYS, Repository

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
        How many itineraries were stored.

    Raises:
        LoggedOutError: A page redirected to `login.cfm`.
    """
    today: date = now.astimezone().date()
    missing = repo.sailings_lacking_itinerary(
        min_nights=min_nights,
        today=today,
        seen_since=now - timedelta(days=MARKET_FRESH_DAYS),
    )
    pages = min(len(missing), max_pages)
    say(
        f"{len(missing)} Sailings of {min_nights}+ nights have no itinerary; "
        f"fetching {pages} pages."
    )
    stored = 0
    for sailing_id, deal in missing:
        page = fetcher.fetch(itinerary_url(deal))
        if "login.cfm" in page.url:
            raise LoggedOutError("The site asked for a login; run `cruise login`.")
        stops = parse_itinerary(page.text)
        if stops:  # an unreadable page is left to the next run
            repo.save_itinerary(sailing_id, stops)
            stored += 1
    return stored
