import time
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from cruise.archive import read_page
from cruise.detail import DetailPrice, Package
from cruise.http import SITE, Page
from cruise.journey import COST_PER_NIGHT, Departure, Journey, rank_journeys
from cruise.journey_source import StoreSource
from cruise.journey_verify import MAX_ROUNDS, verify_until_settled
from cruise.look import LoggedOutError
from cruise.repository import Repository
from helpers import JUN, FakeFetcher, price_block
from helpers import cabin_prices as price_row
from helpers import detail_html as detail
from helpers import page_html as page
from helpers import row_html as row

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
SAMPLES = Path(__file__).parent / "samples"
ITIN = (SAMPLES / "itinerary-12577.html").read_text()


def sample(name: str) -> str:
    return (SAMPLES / name).read_text()


def detail_url(deal: int) -> str:
    return f"{SITE}/fastdeal.cfm?deal={deal}"


def itin_url(deal: int) -> str:
    return f"{SITE}/fastdeal_tab.cfm?deal={deal}&type=itinerary"


@pytest.fixture(autouse=True)
def _utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Verify counts local calendar days: pin the zone so a test's days are certain."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Repository]:
    opened = Repository(tmp_path / "cruise.db")
    yield opened
    opened.close()


def leg(
    repo: Repository,
    deal: int,
    start: int,
    end: int,
    price: int,
    *,
    seen: datetime = NOW,
    status: str = "",
    **kw,
) -> Departure:
    """Record a ticker row (seen at `seen`) and describe it as a Departure."""
    from cruise.filters import rate_type
    from cruise.ticker import parse_ticker

    [parsed] = parse_ticker(
        page(row(deal, JUN, 7, start, end, price, status)), date(2026, 12, 19)
    )
    run = repo.start_run(seen)
    sid = repo.record_observation(
        run,
        parsed,
        cabin_class="inside",
        rate_type=rate_type(parsed),
        member_zip=None,
    )
    return Departure(
        sid,
        start,
        end,
        JUN,
        7,
        price,
        "Line",
        f"Ship{deal}",
        f"P{start}",
        f"P{end}",
        **kw,
    )


def searcher(repo, *shapes, top=None, budget=None, key=COST_PER_NIGHT.key):
    """A search over the store: each shape (Sailing ids) becomes a Journey, on stored prices.

    A Journey is left out when one of its Sailings is no longer available or it is over
    `budget`: what the real search does, in the small.
    """
    source = StoreSource(
        repo,
        since=NOW - timedelta(days=2),
        members=lambda port: [port],
        resolve=lambda port: port,
    )

    def search():
        found = {d.sailing_id: d for d in source.between(JUN, JUN + timedelta(days=40))}
        journeys = [
            Journey(tuple(found[i] for i in shape))
            for shape in shapes
            if all(i in found for i in shape)
        ]
        kept = [j for j in journeys if budget is None or j.cost <= budget]
        return rank_journeys(kept, key, top)

    return search


def run(tmp_path, repo, search, pages, *, verify_age=0, **kw):
    fetcher = FakeFetcher({u: Page(u, 200, t) for u, t in pages.items()})
    result = verify_until_settled(
        tmp_path,
        repo,
        fetcher,
        search,
        now=NOW,
        member_zip="98101",
        say=lambda _line: None,
        verify_age=verify_age,
        **kw,
    )
    return result, fetcher


def one(repo, *legs, **kw):
    """A search over one-Sailing Journeys of these legs."""
    return searcher(repo, *[(x.sailing_id,) for x in legs], **kw)


def prices(result):
    return [j.cost for j in result.journeys]


def test_verified_prices_replace_ticker_prices_and_rerank(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    b = leg(repo, 2, 1, 2, 800)
    pages = {
        detail_url(1): detail(price_row("Inside", 1500), price_row("Balcony", 2500)),
        itin_url(1): ITIN,
        detail_url(2): detail(price_row("Inside", 810)),
        itin_url(2): ITIN,
    }
    result, _ = run(tmp_path, repo, one(repo, a, b), pages)
    assert prices(result) == [810, 1500]  # re-ranked
    assert result.fetched == 2


def test_every_class_is_recorded_as_a_price_observation(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    pages = {
        detail_url(1): detail(price_row("Inside", 900), price_row("Suite", 2500)),
        itin_url(1): ITIN,
    }
    run(tmp_path, repo, one(repo, a), pages)
    seen = {(o.cabin_class, o.price) for o in repo.observations(a.sailing_id)}
    assert {("inside", 900), ("suite", 2500)} <= seen
    assert len(repo.runs()) == 2  # the leg's own run and the verify run


def test_sold_out_sailing_drops_its_journeys(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    b = leg(repo, 2, 2, 3, 700)
    c = leg(repo, 3, 1, 2, 900)
    pages = {
        detail_url(1): detail(
            price_block("new", "inside", "Cheapest Inside", "$500"), sold_out=True
        ),
        itin_url(1): ITIN,
        detail_url(2): detail(price_row("Inside", 700)),
        itin_url(2): ITIN,
        detail_url(3): detail(price_row("Inside", 900)),
        itin_url(3): ITIN,
    }
    ids = [(a.sailing_id, b.sailing_id), (c.sailing_id,)]
    result, _ = run(tmp_path, repo, searcher(repo, *ids), pages)
    assert [j.legs[0].sailing_id for j in result.journeys] == [c.sailing_id]
    assert result.sold_out == 1


def test_sold_out_is_stored_so_a_later_search_drops_it_until_available_again(
    tmp_path, repo
):
    a = leg(repo, 1, 1, 2, 700)
    sold = detail(
        price_block("new", "inside", "Cheapest Inside", "$500"), sold_out=True
    )
    run(tmp_path, repo, one(repo, a), {detail_url(1): sold})
    assert tuple(repo.search_price(a.sailing_id))[:3] == (700, False, True)
    assert one(repo, a)() == []
    again = {detail_url(1): detail(price_row("Inside", 650)), itin_url(1): ITIN}
    result, _ = run(tmp_path, repo, one(repo, a), again, verify_age=0)
    assert result.journeys == []  # the search never offers it, so nothing to fetch
    assert tuple(repo.search_price(a.sailing_id))[:3] == (700, False, True)


def test_a_later_observation_shows_it_available_again(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    sold = detail(
        price_block("new", "inside", "Cheapest Inside", "$500"), sold_out=True
    )
    run(tmp_path, repo, one(repo, a), {detail_url(1): sold})
    run_id = repo.start_run(NOW + timedelta(hours=1))
    line = DetailPrice("inside", "standard", None, 650, None)
    repo.record_detail_price(run_id, a.sailing_id, line, member_zip=None)
    assert [d.price for d in one(repo, a)()[0].legs] == [650]


def test_resident_not_shown_on_detail_keeps_the_resident_price(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700, status="Resident Rate")
    pages = {detail_url(1): detail(price_row("Inside", 900)), itin_url(1): ITIN}
    result, _ = run(tmp_path, repo, one(repo, a), pages)
    [verified] = result.journeys[0].legs
    assert (verified.price, verified.resident, verified.standard_price) == (
        700,
        True,
        900,
    )


def test_a_dearer_resident_price_gives_way_to_the_standard_one(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700, status="Resident Rate")
    pages = {detail_url(1): detail(price_row("Inside", 600)), itin_url(1): ITIN}
    result, _ = run(tmp_path, repo, one(repo, a), pages)
    [verified] = result.journeys[0].legs
    assert (verified.price, verified.resident) == (600, False)


def test_the_next_search_reads_the_cheapest_class_left_when_inside_is_gone(
    tmp_path, repo
):
    a = leg(repo, 1, 1, 2, 700)
    pages = {detail_url(1): detail(price_row("Balcony", 1500)), itin_url(1): ITIN}
    result, _ = run(tmp_path, repo, one(repo, a), pages)
    assert prices(result) == [1500]
    assert one(repo, a)()[0].cost == 1500  # a later command reads it too


def test_cruisetour_mark_is_stored_once_and_never_refetched(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    title = "8-night land tour plus 10-night cruise departing June 1, 2027"
    pages = {
        detail_url(1): detail(price_row("Balcony", 19600), title=title),
        itin_url(1): ITIN,
    }
    first, fetcher = run(tmp_path, repo, one(repo, a), pages)
    assert first.journeys[0].legs[0].package == Package(8, 10, "land tour")
    assert repo.packages([a.sailing_id]) == {a.sailing_id: Package(8, 10, "land tour")}
    assert repo.itinerary(a.sailing_id) is not None
    # second verify: the price page is read again, the title and itinerary are not
    plain = {detail_url(1): detail(price_row("Balcony", 19000))}
    second, fetcher2 = run(tmp_path, repo, one(repo, a), plain)
    assert fetcher2.requested == [detail_url(1)]
    assert second.journeys[0].legs[0].package == Package(8, 10, "land tour")
    assert second.journeys[0].legs[0].price == 19000
    assert fetcher.requested == [detail_url(1), itin_url(1)]


def test_real_pages_are_recorded_and_the_itinerary_is_fetched_and_stored(
    tmp_path, repo
):
    a = leg(repo, 1, 1, 2, 700)
    pages = {
        detail_url(1): sample("detail-25037-all-classes.html"),
        itin_url(1): sample("itinerary-25037.html"),
    }
    for code in ("disp=107", "pd=PLUS", "pd=PREMIER"):
        pages[f"{SITE}/fastdeal.cfm?deal=25037&{code}"] = detail()
    result, fetcher = run(tmp_path, repo, one(repo, a), pages)
    seen = {
        (o.cabin_class, o.rate_type, o.price) for o in repo.observations(a.sailing_id)
    }
    assert {
        ("inside", "standard", 769),
        ("oceanview", "standard", 899),
        ("balcony", "standard", 1699),
        ("suite", "standard", 1799),
    } <= seen
    assert result.journeys[0].legs[0].price == 769
    assert fetcher.requested[0] == detail_url(1)
    assert itin_url(1) in fetcher.requested
    assert [s.port_id for s in repo.itinerary(a.sailing_id) or []][:3] == [
        253,
        None,
        118,
    ]
    assert repo.packages([a.sailing_id]) == {a.sailing_id: Package(0, 7)}


def test_extra_rate_pages_are_fetched_and_kept_as_their_own_series(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    singles = f"{SITE}/fastdeal.cfm?deal=1&disp=107"
    plus = f"{SITE}/fastdeal.cfm?deal=1&pd=PLUS"
    links = (
        '<a href="/fastdeal.cfm?deal=1&disp=107">Singles</a>'
        '<a href="/fastdeal.cfm?deal=1&pd=PLUS">Plus</a>'
    )
    pages = {
        detail_url(1): detail(price_row("Inside", 900), links=links),
        singles: detail(price_row("Inside", 1500, whose="Single")),
        plus: detail(price_row("Inside", 1100)),
        itin_url(1): ITIN,
    }
    result, _ = run(tmp_path, repo, one(repo, a), pages)
    seen = {(o.rate_type, o.price) for o in repo.observations(a.sailing_id)}
    assert {("standard", 900), ("singles", 1500), ("package plus", 1100)} <= seen
    # extras never set the price, not on this search and not on the next one
    assert result.journeys[0].legs[0].price == 900
    assert one(repo, a)()[0].cost == 900


def test_a_cruisetour_page_stores_the_split_from_its_title(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    pages = {
        detail_url(1): sample("detail-27834-land-tour.html"),
        itin_url(1): sample("itinerary-27834-land-tour.html"),
    }
    result, _ = run(tmp_path, repo, one(repo, a), pages)
    assert result.journeys[0].legs[0].package == Package(8, 10, "land tour")
    assert len(repo.itinerary(a.sailing_id) or []) == 25


def test_the_sold_out_banner_drops_the_journey_despite_a_cheapest_price(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    pages = {detail_url(1): sample("detail-43054-hotel-stay-sold-out.html")}
    result, _ = run(tmp_path, repo, one(repo, a), pages)
    assert result.journeys == []
    seen = [(o.price, o.status_tags) for o in repo.observations(a.sailing_id)]
    assert seen == [(700, ""), (700, "Sold Out Settled")]  # no price line of the page


def test_a_plain_cruise_is_stored_as_no_land_nights(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    pages = {detail_url(1): detail(price_row("Inside", 700)), itin_url(1): ITIN}
    run(tmp_path, repo, one(repo, a), pages)
    assert repo.packages([a.sailing_id]) == {a.sailing_id: Package(0, 7)}


def test_unreadable_page_keeps_the_stored_price_counts_it_and_is_not_retried(
    tmp_path, repo
):
    a = leg(repo, 1, 1, 2, 700)
    result, fetcher = run(tmp_path, repo, one(repo, a), {detail_url(1): "<p>hm</p>"})
    assert prices(result) == [700]
    assert (result.unverified, result.rounds, result.settled) == (1, 1, True)
    assert fetcher.requested == [detail_url(1)]
    assert repo.packages([a.sailing_id]) == {}


def test_shared_sailing_is_fetched_once(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    b = leg(repo, 2, 2, 3, 700)
    c = leg(repo, 3, 2, 4, 700)
    pages = {detail_url(n): detail(price_row("Inside", 700)) for n in (1, 2, 3)} | {
        itin_url(n): ITIN for n in (1, 2, 3)
    }
    shapes = [(a.sailing_id, b.sailing_id), (a.sailing_id, c.sailing_id)]
    _, fetcher = run(tmp_path, repo, searcher(repo, *shapes), pages)
    assert fetcher.requested.count(detail_url(1)) == 1


def test_pages_are_archived(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    pages = {detail_url(1): detail(price_row("Inside", 700)), itin_url(1): ITIN}
    run(tmp_path, repo, one(repo, a), pages)
    archived = [p for p in repo.pages() if p.search_name == "verify"]
    assert [p.url for p in archived] == [detail_url(1), itin_url(1)]
    assert read_page(tmp_path, archived[1].path) == ITIN


def test_logged_out_raises(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    login = f"{SITE}/login.cfm"
    fetcher = FakeFetcher({detail_url(1): Page(login, 200, "login")})
    with pytest.raises(LoggedOutError):
        verify_until_settled(
            tmp_path,
            repo,
            fetcher,
            one(repo, a),
            now=NOW,
            member_zip=None,
            say=lambda _l: None,
            verify_age=0,
        )


def test_budget_is_rechecked_on_verified_prices(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    pages = {detail_url(1): detail(price_row("Inside", 1200)), itin_url(1): ITIN}
    result, _ = run(tmp_path, repo, one(repo, a, budget=1000), pages)
    assert result.journeys == []


def test_sailing_without_a_fastdeal_number_is_unverified(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    repo._db.execute("UPDATE sailings SET fastdeal = -id")  # noqa: SLF001
    result, fetcher = run(tmp_path, repo, one(repo, a), {})
    assert result.unverified == 1
    assert fetcher.requested == []


# Freshness


def pages_for(*deals, price=900):
    return {detail_url(n): detail(price_row("Inside", price)) for n in deals} | {
        itin_url(n): ITIN for n in deals
    }


def test_a_sailing_seen_today_is_not_fetched_by_default(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700, seen=NOW - timedelta(hours=3))
    result, fetcher = run(tmp_path, repo, one(repo, a), {}, verify_age=1)
    assert fetcher.requested == []
    assert (result.fetched, result.fresh, result.rounds) == (0, 1, 0)


def test_a_sailing_last_seen_yesterday_is_fetched_by_default(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700, seen=NOW - timedelta(days=1))
    result, fetcher = run(tmp_path, repo, one(repo, a), pages_for(1), verify_age=1)
    assert fetcher.requested[0] == detail_url(1)
    assert (result.fetched, result.fresh) == (1, 0)


def test_age_zero_always_fetches_and_age_two_waits_two_days(tmp_path, repo):
    today = leg(repo, 1, 1, 2, 700)
    two_days = leg(repo, 2, 1, 2, 700, seen=NOW - timedelta(days=2))
    pages = pages_for(1, 2)
    _, always = run(tmp_path, repo, one(repo, today), pages, verify_age=0)
    assert detail_url(1) in always.requested
    _, waits = run(tmp_path, repo, one(repo, today), pages, verify_age=2)
    assert waits.requested == []  # seen today is not yet two days old
    _, goes = run(tmp_path, repo, one(repo, two_days), pages, verify_age=2)
    assert detail_url(2) in goes.requested


def test_an_age_beyond_what_the_search_reads_is_refused(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    with pytest.raises(ValueError, match="verify_age"):
        run(tmp_path, repo, one(repo, a), {}, verify_age=3)


def test_the_age_counts_local_calendar_days_not_hours(tmp_path, repo):
    late = datetime(2026, 12, 17, 23, 30, tzinfo=UTC)  # 9.5 hours before NOW
    a = leg(repo, 1, 1, 2, 700, seen=late)
    _, fetcher = run(tmp_path, repo, one(repo, a), pages_for(1), verify_age=1)
    assert detail_url(1) in fetcher.requested


def test_any_run_kind_counts_as_newest_data(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700, seen=NOW - timedelta(days=1))
    run_id = repo.start_run(NOW - timedelta(hours=1))  # a Watch's run, say
    line = DetailPrice("inside", "standard", None, 800, None)
    repo.record_detail_price(run_id, a.sailing_id, line, member_zip=None)
    _, fetcher = run(tmp_path, repo, one(repo, a), pages_for(1), verify_age=1)
    assert fetcher.requested == []


def test_only_the_price_the_search_reads_counts_as_fresh(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700, seen=NOW - timedelta(days=1))
    run_id = repo.start_run(NOW - timedelta(hours=1))  # a balcony-only Search today
    for cabin, rate in (("balcony", "standard"), ("inside", "singles")):
        line = DetailPrice(cabin, rate, None, 800, None)
        repo.record_detail_price(run_id, a.sailing_id, line, member_zip=None)
    _, fetcher = run(tmp_path, repo, one(repo, a), pages_for(1), verify_age=1)
    assert detail_url(1) in fetcher.requested


def test_a_resident_sailing_verified_earlier_today_still_shows_its_standard_price(
    tmp_path, repo
):
    a = leg(repo, 1, 1, 2, 700, status="Resident Rate", resident=True)
    pages = {
        detail_url(1): detail(price_row("Inside", 1000)),
        itin_url(1): ITIN,
    }
    first, _ = run(tmp_path, repo, one(repo, a), pages, verify_age=0)
    assert first.journeys[0].legs[0].standard_price == 1000
    again, fetcher = run(tmp_path, repo, one(repo, a), pages, verify_age=1)
    assert fetcher.requested == []  # verified today: nothing to fetch
    assert again.journeys[0].legs[0].standard_price == 1000


def test_a_settled_price_from_another_class_is_the_search_price_not_an_inside_deal(
    tmp_path, repo
):
    a = leg(repo, 1, 1, 2, 700)
    pages = {
        detail_url(1): detail(price_row("Inside", 900), price_row("Balcony", 600)),
        itin_url(1): ITIN,
    }
    result, _ = run(tmp_path, repo, one(repo, a), pages)
    assert prices(result) == [600]  # the search reads the cheapest class
    [deal] = repo.market_rows("inside", fresh_days=30)
    assert deal.price == 900  # the market's inside Deal is the inside price


# Searching again


def test_a_price_rise_brings_in_a_journey_from_outside_the_top_and_verifies_it(
    tmp_path, repo
):
    a = leg(repo, 1, 1, 2, 700)
    b = leg(repo, 2, 1, 2, 800)
    c = leg(repo, 3, 1, 2, 900)
    pages = pages_for(1, 2, 3) | {
        detail_url(1): detail(price_row("Inside", 1500)),
        detail_url(2): detail(price_row("Inside", 800)),
    }
    result, fetcher = run(tmp_path, repo, one(repo, a, b, c, top=2), pages)
    assert prices(result) == [800, 900]
    assert [u for u in fetcher.requested if "tab" not in u] == [
        detail_url(1),
        detail_url(2),
        detail_url(3),
    ]
    assert (result.rounds, result.fetched, result.changed) == (2, 3, True)


def test_a_sold_out_brings_in_a_journey_from_outside_the_top(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    b = leg(repo, 2, 1, 2, 800)
    sold = detail(price_block("new", "inside", "Cheapest Inside", "$1"), sold_out=True)
    pages = pages_for(1, 2) | {detail_url(1): sold}
    result, _ = run(tmp_path, repo, one(repo, a, b, top=1), pages)
    assert [j.legs[0].sailing_id for j in result.journeys] == [b.sailing_id]


def test_nothing_is_said_to_change_when_the_top_stands(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    result, _ = run(tmp_path, repo, one(repo, a), pages_for(1, price=700))
    assert (result.rounds, result.changed) == (1, False)


@pytest.mark.parametrize("key", [COST_PER_NIGHT.key, lambda j: (-j.cost,)])
def test_the_final_list_is_a_fresh_search_over_the_updated_store(tmp_path, repo, key):
    legs = [leg(repo, n, 1, 2, 500 + n * 100) for n in (1, 2, 3, 4)]
    pages = pages_for(1, 2, 3, 4) | {detail_url(1): detail(price_row("Inside", 2000))}
    search = one(repo, *legs, top=2, key=key)
    result, _ = run(tmp_path, repo, search, pages)
    fresh = search()
    assert [[x.sailing_id for x in j.legs] for j in result.journeys] == [
        [x.sailing_id for x in j.legs] for j in fresh
    ]
    assert prices(result) == [j.cost for j in fresh]


def test_no_sailing_is_fetched_twice_even_with_age_zero(tmp_path, repo):
    legs = [leg(repo, n, 1, 2, 500 + n * 100) for n in (1, 2, 3)]
    pages = pages_for(1, 2, 3) | {detail_url(1): detail(price_row("Inside", 2000))}
    _, fetcher = run(tmp_path, repo, one(repo, *legs, top=2), pages, verify_age=0)
    assert len(fetcher.requested) == len(set(fetcher.requested))


def test_it_stops_after_ten_rounds_and_says_the_list_is_not_settled(tmp_path, repo):
    legs = [leg(repo, n, 1, 2, 500 + n) for n in range(1, MAX_ROUNDS + 4)]
    sold = detail(price_block("new", "inside", "Cheapest Inside", "$1"), sold_out=True)
    pages = {detail_url(n): sold for n in range(1, MAX_ROUNDS + 4)}
    result, fetcher = run(tmp_path, repo, one(repo, *legs, top=1), pages)
    assert (result.rounds, result.settled) == (MAX_ROUNDS, False)
    assert len(fetcher.requested) == MAX_ROUNDS


def test_a_settled_search_says_so(tmp_path, repo):
    a = leg(repo, 1, 1, 2, 700)
    result, _ = run(tmp_path, repo, one(repo, a), pages_for(1))
    assert result.settled
