"""Verify Journeys: refetch the old Sailings' detail pages, then search again.

A search prices Sailings at a cabin (`cheapest` or one class). What a page settles is
for that cabin: the page's lowest price over every class for `cheapest` (the row says
which class it was, so the Journey shows it), the class's own lowest price for a class.
A class the page no longer prices drops the Sailing from that class only.

`verify_until_settled` is what `journey find --verify` and `look` call. A Sailing whose
newest stored price (the one the search reads) is at least `verify_age` local days old gets `fastdeal.cfm?deal=N`
read (once per command, however the rounds go). Every class and rate type (the page's
own, then each linked extra-rate page) is stored as a Price Observation, and what the
page settles for the Journey search (the lowest price, or Sold Out) is stored in the
series the search reads, so the next search sees it. A price rise or a Sold Out can
bring in a Journey that was outside the top, so the search reruns on the updated store
and verifies what is newly in the top, until every Sailing in it is fresh (at most
`MAX_ROUNDS` rounds). The Cruisetour mark (land/sea split) and the itinerary are read
once and stored: a Sailing with a stored mark is never asked for them again.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple

from cruise.archive import save_page
from cruise.detail import (
    RESIDENT,
    STANDARD,
    Detail,
    DetailPrice,
    Package,
    parse_detail,
    parse_itinerary,
    rate_type_of,
)
from cruise.http import SITE, Fetcher
from cruise.journey import Departure, Journey
from cruise.journey_find import DEFAULT_VERIFY_AGE, MAX_VERIFY_AGE
from cruise.look import LoggedOutError
from cruise.repository import (
    CABINS,
    CHEAPEST,
    Repository,
    SearchPrice,
    search_series,
)
from cruise.ticker import status_words

SEARCH_NAME = "verify"


def detail_url(deal: int) -> str:
    """The detail page of a FastDeal."""
    return f"{SITE}/fastdeal.cfm?deal={deal}"


def itinerary_url(deal: int) -> str:
    """The itinerary tab of a FastDeal."""
    return f"{SITE}/fastdeal_tab.cfm?deal={deal}&type=itinerary"


@dataclass(frozen=True)
class VerifyResult:
    """The outcome of a verify.

    Attributes:
        journeys: The final top list: a fresh search over the updated store.
        fetched: Sailings whose detail page was fetched.
        fresh: Sailings in the final list that were new enough not to be fetched.
        unverified: Sailings whose page could not be read; their stored price stays.
        sold_out: Sailings a page showed as Sold Out.
        rounds: Rounds of fetching it took.
        settled: False when it stopped at `MAX_ROUNDS` with old Sailings in the list.
        changed: Whether verifying changed the top list (Sailings or total prices).
        run_id: The verify run the fetched pages and prices were recorded under.
    """

    journeys: list[Journey]
    fetched: int
    fresh: int
    unverified: int
    sold_out: int
    rounds: int
    settled: bool
    changed: bool
    run_id: int


class _Fetch(NamedTuple):
    store: Path
    repo: Repository
    fetcher: Fetcher
    run_id: int
    member_zip: str | None
    seq: list[int]
    cabin: str


def cabin_note(cabin: str) -> str:
    """The URL fragment that records, on a kept page, which cabin a verify settled.

    Not sent to the site; `reparse` reads it to settle the same price again.
    """
    return "" if cabin == CHEAPEST else f"#cabin={cabin}"


def _get(ctx: _Fetch, url: str, note: str = "") -> str:
    page = ctx.fetcher.fetch(url)
    ctx.seq[0] += 1
    ctx.repo.record_page(
        ctx.run_id,
        SEARCH_NAME,
        url + note,
        save_page(ctx.store, ctx.run_id, ctx.seq[0], page.text),
    )
    if "login.cfm" in page.url:
        raise LoggedOutError("The site asked for a login; run `cruise login`.")
    return page.text


MAX_ROUNDS = 10


class Outcome(StrEnum):
    """How verifying one Sailing went."""

    OK = "ok"
    SOLD_OUT = "sold out"
    UNREADABLE = "unreadable"


_CLASS_ORDER = {"inside": 0, "oceanview": 1, "balcony": 2, "suite": 3}


def _lowest(lines: list[DetailPrice]) -> DetailPrice | None:
    """The cheapest line; of equal prices, the lower class."""
    return min(
        lines, key=lambda p: (p.price, _CLASS_ORDER.get(p.cabin_class, 9)), default=None
    )


def _in_cabin(line: DetailPrice, cabin: str) -> bool:
    """Whether the line is an available price in `cabin` (any class for `cheapest`)."""
    return bool(line.price) and (cabin in (CHEAPEST, line.cabin_class))


def prices_class(detail: Detail, cabin: str) -> bool:
    """Whether the page has an available price in `cabin` (any class for `cheapest`)."""
    return any(_in_cabin(p, cabin) for p in detail.prices)


def settle(
    prior: SearchPrice | None, detail: Detail, cabin: str = CHEAPEST
) -> SearchPrice | None:
    """The cheapest price the page shows in `cabin`, given the price read before.

    Args:
        prior: The price the search read for the Sailing, if any. A resident one stays
            a candidate: the page shows none.
        detail: The page.
        cabin: `cheapest` for the lowest over every class, or one class.

    Returns:
        The page's lowest standard price, or the resident price when that is lower,
        with the class it is for; None when the page prices nothing in `cabin`.
    """
    lines = [p for p in detail.prices if _in_cabin(p, cabin)]
    std = _lowest([p for p in lines if p.rate_type == STANDARD])
    res = _lowest([p for p in lines if p.rate_type == RESIDENT])
    if res is None and prior is not None and prior.resident:
        res = DetailPrice(prior.cabin, RESIDENT, None, prior.price, None)
    if std is None and res is None:
        return None
    if (
        res is not None
        and res.price is not None
        and (std is None or res.price < (std.price or 0))
    ):
        return SearchPrice(res.price, True, False, res.cabin_class)
    assert std is not None
    assert std.price is not None
    return SearchPrice(std.price, False, False, std.cabin_class)


def _store_verdict(  # noqa: PLR0913, PLR0917  (the verdict and where it goes)
    repo: Repository,
    run_id: int,
    sailing_id: int,
    verdict: SearchPrice,
    member_zip: str | None,
    cabin: str,
) -> None:
    """Store the verdict in the series the search reads: a price, or Sold Out.

    A `cheapest` verdict goes under the cheapest class's series (inside) and is marked
    settled: the price may be another class's (the Journey search wants the cheapest,
    as with a ticker row, which tags it so), so the Market must not take it for an
    inside price. A class's verdict goes under that class's series, marked settled too.
    """
    line = DetailPrice(
        search_series(cabin),
        RESIDENT if verdict.resident else STANDARD,
        None,
        verdict.price,
        None,
    )
    repo.record_detail_price(
        run_id,
        sailing_id,
        line,
        member_zip=member_zip,
        status_tags=status_words(
            resident=verdict.resident,
            sold_out=verdict.sold_out,
            settled=True,
            cabin=verdict.cabin if cabin == CHEAPEST else search_series(cabin),
        ),
    )


def record_main_page(  # noqa: PLR0913, PLR0917  (the page and the context it was read in)
    repo: Repository,
    run_id: int,
    sailing_id: int,
    detail: Detail,
    prior: SearchPrice | None,
    member_zip: str | None,
    cabin: str = CHEAPEST,
) -> SearchPrice | None:
    """Store a Sailing's own detail page: its price lines and what it settles.

    A Sold Out page stores only the Sold Out mark (at the prior price), so the next
    search drops the Sailing until a later observation shows it available. A page
    that prices nothing in the searched class does the same for that class (the other
    classes' lines are still stored). Reparse calls this too, so a rebuilt store reads
    the same.

    Args:
        repo: Where it goes.
        run_id: The verify run.
        sailing_id: The Sailing.
        detail: The parsed page.
        prior: The price the search read before, or None when unknown.
        member_zip: The member zip to stamp.
        cabin: The cabin the search prices at: `cheapest` or one class.

    Returns:
        What the page settled; None when sold out or when it prices nothing.
    """
    if detail.sold_out:
        if prior is not None:
            _store_verdict(
                repo,
                run_id,
                sailing_id,
                prior._replace(sold_out=True),
                member_zip,
                cabin,
            )
        return None
    settled = settle(prior, detail, cabin)
    for line in detail.prices:
        repo.record_detail_price(run_id, sailing_id, line, member_zip=member_zip)
    if settled is None:
        gone = cabin != CHEAPEST and detail.prices and not prices_class(detail, cabin)
        if prior is not None and gone:
            _store_verdict(
                repo,
                run_id,
                sailing_id,
                prior._replace(sold_out=True),
                member_zip,
                cabin,
            )
        return None
    _store_verdict(repo, run_id, sailing_id, settled, member_zip, cabin)
    return settled


def _record(ctx: _Fetch, sailing_id: int, detail: Detail) -> None:
    for line in detail.prices:
        ctx.repo.record_detail_price(
            ctx.run_id, sailing_id, line, member_zip=ctx.member_zip
        )


def _verify_leg(leg: Departure, ctx: _Fetch) -> Outcome:
    """Fetch and store one Sailing's pages; how it went."""
    deal = ctx.repo.latest_fastdeal(leg.sailing_id)
    if deal is None:
        return Outcome.UNREADABLE
    detail = parse_detail(_get(ctx, detail_url(deal), cabin_note(ctx.cabin)))
    settled = record_main_page(
        ctx.repo,
        ctx.run_id,
        leg.sailing_id,
        detail,
        SearchPrice(
            leg.price, leg.resident, sold_out=False, cabin=leg.cabin or "inside"
        ),
        ctx.member_zip,
        ctx.cabin,
    )
    class_gone = (
        ctx.cabin != CHEAPEST
        and bool(detail.prices)
        and not prices_class(detail, ctx.cabin)
    )
    if detail.sold_out or class_gone:
        return Outcome.SOLD_OUT
    if settled is None:
        return Outcome.UNREADABLE
    for link in detail.rate_links:  # Singles, package rates: their own series
        url = f"{SITE}{link}"
        _record(ctx, leg.sailing_id, parse_detail(_get(ctx, url), rate_type_of(url)))
    known = ctx.repo.packages([leg.sailing_id]).get(leg.sailing_id)
    if known is None:
        known = detail.package or Package(0, leg.nights)
        ctx.repo.save_package(ctx.run_id, leg.sailing_id, known)
    if ctx.repo.itinerary(leg.sailing_id) is None:
        ctx.repo.save_itinerary(
            leg.sailing_id, parse_itinerary(_get(ctx, itinerary_url(deal)))
        )
    return Outcome.OK


def _day(moment: datetime) -> date:
    return moment.astimezone().date()


def is_old(newest: datetime | None, now: datetime, verify_age: int) -> bool:
    """Whether data stored at `newest` is at least `verify_age` local days old."""
    return newest is None or (_day(now) - _day(newest)).days >= verify_age


def _shape(journeys: list[Journey]) -> list[tuple[tuple[int, ...], int]]:
    return [(tuple(leg.sailing_id for leg in j.legs), j.cost) for j in journeys]


def _with_standard(journey: Journey, repo: Repository, cabin: str) -> Journey:
    """The Journey with the standard price stored beside each resident leg's price."""
    legs = tuple(
        replace(leg, standard_price=repo.standard_beside(leg.sailing_id, cabin))
        if leg.resident
        else leg
        for leg in journey.legs
    )
    return replace(journey, legs=legs)


def verify_until_settled(  # noqa: PLR0913  (each argument is a seam faked in tests)
    store: Path,
    repo: Repository,
    fetcher: Fetcher,
    search: Callable[[], list[Journey]],
    *,
    now: datetime,
    member_zip: str | None,
    say: Callable[[str], None],
    verify_age: int = DEFAULT_VERIFY_AGE,
    cabin: str = CHEAPEST,
) -> VerifyResult:
    """Verify the old Sailings of the top Journeys and search again until it settles.

    Each round fetches the detail page of every Sailing in the top list that is old
    enough and not yet tried, then reruns `search` on the updated store. A Sailing is
    fetched at most once per call (a page that cannot be read counts as tried and keeps
    its stored price). It ends when every Sailing in the list is fresh or tried, or
    when `MAX_ROUNDS` rounds of fetching left old Sailings in it (`settled` is False).

    Args:
        store: The store directory (pages are archived under it).
        repo: Where observations and Sailing details go.
        fetcher: Fetches detail pages (wrap it with `ReloginFetcher`); not used when
            nothing is old.
        search: Runs the Journey search over the store and returns the top Journeys.
        now: The verify run's start time.
        member_zip: The member zip to stamp on observations.
        say: Prints a progress line.
        verify_age: Fetch a Sailing whose newest search price is at least this many local
            calendar days old (0 fetches every Sailing once); at most
            `MAX_VERIFY_AGE`, the age past which the search no longer reads data.
        cabin: What the search prices at; a Sailing is old when its price in that
            cabin's series is, and the page settles that cabin's price.

    Returns:
        The final list, which is what `search` returns on the updated store.

    Raises:
        LoggedOutError: A page redirected to `login.cfm`.
        ValueError: `verify_age` is outside 0 to `MAX_VERIFY_AGE`.
    """
    if not 0 <= verify_age <= MAX_VERIFY_AGE:
        raise ValueError(
            f"verify_age must be 0 to {MAX_VERIFY_AGE} days: the search reads"
            f" nothing older than {MAX_VERIFY_AGE}"
        )
    if cabin not in CABINS:
        raise ValueError(f"cabin must be one of {', '.join(CABINS)}")
    ctx = _Fetch(store, repo, fetcher, repo.start_run(now), member_zip, [0], cabin)
    outcome: dict[int, Outcome] = {}
    first = journeys = search()
    rounds = 0
    settled = True
    while True:
        legs = {leg.sailing_id: leg for j in journeys for leg in j.legs}
        ids = [i for i in legs if i not in outcome]
        newest = repo.newest_priced(ids, cabin)
        old = [i for i in ids if is_old(newest.get(i), now, verify_age)]
        if not old:
            break
        if rounds == MAX_ROUNDS:
            settled = False
            break
        rounds += 1
        say(f"Verifying {len(old)} Sailings (round {rounds}) ...")
        for sailing_id in old:
            outcome[sailing_id] = _verify_leg(legs[sailing_id], ctx)
        journeys = search()
    final = [_with_standard(j, repo, cabin) for j in journeys]
    return VerifyResult(
        final,
        fetched=len(outcome),
        fresh=len({leg.sailing_id for j in final for leg in j.legs} - set(outcome)),
        unverified=sum(o is Outcome.UNREADABLE for o in outcome.values()),
        sold_out=sum(o is Outcome.SOLD_OUT for o in outcome.values()),
        rounds=rounds,
        settled=settled,
        changed=_shape(first) != _shape(final),
        run_id=ctx.run_id,
    )


def summary(result: VerifyResult) -> list[str]:
    """The lines that say what a verify did (how much it fetched, whether it settled)."""
    lines = [
        f"Verified: fetched {result.fetched} Sailings, {result.fresh} already fresh"
        f" ({result.rounds} rounds); {result.sold_out} sold out,"
        f" {result.unverified} unreadable."
    ]
    if result.changed:
        lines.append("Verifying changed the top list.")
    if not result.settled:
        lines.append(
            f"The list isn't settled after {MAX_ROUNDS} rounds: some Sailings in it"
            " are still unverified; run again to continue."
        )
    return lines
