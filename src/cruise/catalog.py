"""`catalog refresh`: crawl the site broadly and record what it lists.

Reuses nothing from earlier runs and evaluates nothing: every row seen becomes a Price
Observation, nothing else (no Search hits, no Watches). The crawl itself, splitting
past the 1,000-row cap, is `crawl`.
"""

import calendar
from collections.abc import Callable
from datetime import date, datetime
from itertools import count
from pathlib import Path

from cruise.archive import save_page
from cruise.crawl import PARENT_REGIONS, Params, crawl, region_of
from cruise.filters import rate_type
from cruise.http import Fetcher
from cruise.look import LoggedOutError
from cruise.queries import CABIN_RM
from cruise.repository import SEARCH_CABIN, Repository

LABEL = "catalog"  # no `rm`: the cheapest class, which the site calls inside


def run_catalog(  # noqa: PLR0913  (each argument is a seam faked in tests)
    store: Path,
    repo: Repository,
    fetcher: Fetcher,
    *,
    now: datetime,
    member_zip: str | None,
    say: Callable[[str], None],
    region: int | None = None,
    start: date | None = None,
    end: date | None = None,
    cabin: str = SEARCH_CABIN,
) -> int:
    """Crawl the ticker as one run, recording observations only.

    Args:
        store: The store directory (the archive writes under it).
        repo: Where Sailings and observations go.
        fetcher: Fetches the ticker pages.
        now: The run's start time (a datetime).
        member_zip: The member zip to stamp on observations, or None.
        say: Prints a progress line.
        region: Only this region; None for all regions.
        start: First month to cover; None for this month.
        end: Last month to cover; None for the end of the site's calendar.
        cabin: The class to crawl (the ticker's `rm`, as a Search does), stored as that
            class's series. The default is the site's cheapest-class listing. A crawl
            of one class touches only that class's series and never re-links FastDeal
            #s: a Sailing left out of a class's listing may only lack that class.

    Returns:
        How many distinct Sailings were seen.

    Raises:
        LoggedOutError: A page redirected to `login.cfm`.
    """
    params: Params = {}
    if start is not None:
        params["sm"] = [f"{start.year}{start.month}"]
    if end is not None:
        params["tm"] = [f"{end.year}{end.month}"]
    if region is not None:
        params["r"] = [str(region)]
    rm = CABIN_RM[cabin]
    if rm is not None:
        params["rm"] = [str(rm)]
    run_id = repo.start_run(now)
    seqs = count(1)
    seen = 0
    whole = True
    today = now.astimezone().date()
    for crawled in crawl(params, fetcher, today=today, say=say):
        repo.record_page(
            run_id,
            LABEL,
            crawled.url,
            save_page(store, run_id, next(seqs), crawled.page.text),
        )
        if "login.cfm" in crawled.page.url:
            raise LoggedOutError("The site asked for a login; run `cruise login`.")
        whole = whole and not crawled.truncated
        for row in crawled.rows:
            repo.record_observation(
                run_id,
                row,
                cabin_class=cabin,
                rate_type=rate_type(row),
                member_zip=member_zip,
                region=region_of(crawled.url),
            )
            seen += 1
    if whole and cabin == SEARCH_CABIN:  # only a whole crawl can say a # is gone
        first = (start or today).replace(day=1)
        last = date.max if end is None else _month_end(end)
        leaves = None if region is None else PARENT_REGIONS.get(region, (region,))
        linked = repo.relink_renumbered(run_id, regions=leaves, first=first, last=last)
        if linked:
            say(f"{linked} Sailings got a new FastDeal #; their history carries over.")
    return seen


def _month_end(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])
