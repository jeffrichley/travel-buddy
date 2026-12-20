"""`look`: fetch every Search, archive the pages, record what was seen.

Orchestration only. Fetching comes in as a `Fetcher`, parsing is `ticker`, writing is
`repository` and `archive`; printing is `output`.
"""

from collections.abc import Callable, Iterable
from datetime import datetime
from itertools import count
from pathlib import Path

from cruise.archive import save_page
from cruise.crawl import crawl, region_of
from cruise.filters import keeps, rate_type
from cruise.http import Fetcher
from cruise.ports import Ports
from cruise.queries import Search, ticker_params
from cruise.repository import Match, Repository
from cruise.ticker import TickerRow, parse_status


class LoggedOutError(RuntimeError):
    """A fetch landed on the login page; the session cookies are no good."""


def ingest_page(  # noqa: PLR0913  (a page and the context it was fetched under)
    repo: Repository,
    run_id: int,
    search: Search,
    rows: Iterable[TickerRow],
    *,
    member_zip: str | None,
    cabin: str,
    region: int | None = None,
    hits: bool = True,
    ports: Ports | None = None,
) -> None:
    """Store the rows of one ticker page. `reparse` reuses this.

    Every row is recorded; only rows the Search keeps become its hits. `region` is the
    site region the page was fetched for (`region_of(url)`), if one. `hits` is False
    for pages no Search asked for (catalog, Journey sources): observations only.
    `ports` merges Port Aliases for the Search's port filters.
    """
    for row in rows:
        sailing_id = repo.record_observation(
            run_id,
            row,
            cabin_class=cabin,
            rate_type=rate_type(row),
            member_zip=member_zip,
            region=region,
        )
        if hits and keeps(search, row, ports):
            repo.record_hit(
                run_id,
                search.name,
                sailing_id,
                cabin,
                sold_out="sold-out" in parse_status(row.status),
            )


def run_look(  # noqa: PLR0913  (each argument is a seam faked in tests)
    store: Path,
    repo: Repository,
    searches: list[Search],
    fetcher: Fetcher,
    *,
    now: datetime,
    member_zip: str | None,
    say: Callable[[str], None],
    ports: Ports | None = None,
    run_id: int | None = None,
) -> dict[str, list[Match]]:
    """Run each Search once as a new run.

    Args:
        store: The store directory (the archive writes under it).
        repo: Where Sailings and observations go.
        searches: The Searches to run, in order.
        fetcher: Fetches the ticker pages.
        now: The run's start time.
        member_zip: The member zip to stamp on observations, or None.
        say: Prints a progress line.
        ports: The Ports, to merge Port Aliases in the port filters.
        run_id: The run to record under, already started; a new run when None.

    Returns:
        Each Search's name to its Sailings this run, cheapest first.

    Raises:
        LoggedOutError: A page redirected to `login.cfm`.
    """
    run_id = repo.start_run(now) if run_id is None else run_id
    results: dict[str, list[Match]] = {}
    seqs = count(1)
    for search in searches:
        for cabin in search.cabins:
            say(f"Fetching {search.name} ({cabin}) ...")
            params = ticker_params(search, cabin)
            for crawled in crawl(
                params, fetcher, today=now.astimezone().date(), say=say
            ):
                repo.record_page(
                    run_id,
                    search.name,
                    crawled.url,
                    save_page(store, run_id, next(seqs), crawled.page.text),
                )
                if "login.cfm" in crawled.page.url:
                    raise LoggedOutError(
                        "The site asked for a login; run `cruise login`."
                    )
                ingest_page(
                    repo,
                    run_id,
                    search,
                    crawled.rows,
                    member_zip=member_zip,
                    cabin=cabin,
                    region=region_of(crawled.url),
                    ports=ports,
                )
        results[search.name] = repo.matches(run_id, search.name)
    return results
