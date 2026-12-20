"""Journeys price each Sailing at a cabin: the site's cheapest class, or one class."""

import time
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from cruise.archive import save_page
from cruise.catalog import run_catalog
from cruise.cli import Deps, app
from cruise.detail import parse_detail
from cruise.filters import rate_type
from cruise.http import SITE, Page
from cruise.journey import Departure, Journey
from cruise.journey_find import catalog_notice
from cruise.journey_results import decode_journey, encode_journey
from cruise.journey_source import StoreSource
from cruise.journey_verify import record_main_page, verify_until_settled
from cruise.reparse import run_reparse
from cruise.repository import Repository
from cruise.saved_journeys import SavedJourney, load_journeys
from cruise.ticker import parse_ticker
from helpers import (
    JUN,
    FakeBrowser,
    FakeFetcher,
    cabin_prices,
    detail_html,
    page_html,
    row_html,
)

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
SOURCE_ARGS = (JUN, JUN + timedelta(days=30))


@pytest.fixture(autouse=True)
def _utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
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


def seed(repo, deal, price, *, status="", cabin="inside", at=NOW, run=None) -> int:  # noqa: PLR0913
    """Record a ticker row as one observation of the `cabin` series (its own run)."""
    [parsed] = parse_ticker(
        page_html(row_html(deal, JUN, 7, 1, 2, price, status)), date(2026, 12, 19)
    )
    run = repo.start_run(at) if run is None else run
    return repo.record_observation(
        run,
        parsed,
        cabin_class=cabin,
        rate_type=rate_type(parsed),
        member_zip=None,
        region=9,
    )


def source(repo, cabin="cheapest", since=NOW - timedelta(days=2)) -> StoreSource:
    return StoreSource(
        repo,
        since=since,
        members=lambda port: [port],
        resolve=lambda port: port,
        cabin=cabin,
    )


def offered(repo, cabin="cheapest") -> dict[int, tuple[int, str]]:
    found = source(repo, cabin).between(*SOURCE_ARGS)
    return {d.sailing_id: (d.price, d.cabin) for d in found}


# What a Sailing's cabin is, from the stored row


def test_the_cabin_is_the_rows_tag_else_inside(repo):
    plain = seed(repo, 1, 700)
    tagged = seed(repo, 2, 900, status="Reduced Again! Balcony!")
    assert offered(repo) == {plain: (700, "inside"), tagged: (900, "balcony")}


def test_inside_means_a_real_inside_cabin_so_tagged_rows_do_not_count(repo):
    plain = seed(repo, 1, 700)
    seed(repo, 2, 900, status="Suite!")
    assert offered(repo, "inside") == {plain: (700, "inside")}


def test_a_class_reads_its_own_series_and_leaves_out_sailings_without_one(repo):
    a = seed(repo, 1, 700)
    seed(repo, 2, 650)  # inside only
    seed(repo, 1, 1500, cabin="balcony")
    assert offered(repo, "balcony") == {a: (1500, "balcony")}
    assert offered(repo, "suite") == {}


def test_a_class_sold_out_drops_the_sailing_from_that_class_only(repo):
    a = seed(repo, 1, 700)
    seed(repo, 1, 1500, cabin="balcony")
    seed(repo, 1, 1500, cabin="balcony", status="Sold Out", at=NOW + timedelta(hours=1))
    assert offered(repo, "balcony") == {}
    assert offered(repo) == {a: (700, "inside")}


def test_a_class_series_does_not_change_what_cheapest_reads(repo):
    a = seed(repo, 1, 700)
    seed(repo, 1, 90, cabin="balcony", at=NOW + timedelta(hours=1))
    assert offered(repo) == {a: (700, "inside")}


# Freshness is per class


def test_the_notice_looks_at_the_class_searched_and_names_the_command(tmp_path, repo):
    run = repo.start_run(NOW)
    repo.record_page(run, "catalog", f"{SITE}/ticker.cfm?r=9", "p.html")
    now = NOW + timedelta(days=5)
    assert "catalog is 5 days old" in (catalog_notice(repo, now) or "")
    balcony = catalog_notice(repo, now, "balcony") or ""
    assert "No balcony catalog yet" in balcony
    assert "cruise catalog refresh --cabin balcony" in balcony
    run = repo.start_run(NOW + timedelta(days=4, hours=12))
    repo.record_page(run, "catalog", f"{SITE}/ticker.cfm?r=9&rm=2", "p.html")
    assert catalog_notice(repo, now, "balcony") is None
    assert "catalog is 5 days old" in (catalog_notice(repo, now, "inside") or "")


def test_the_notice_names_the_searchs_months(repo):
    from cruise.journey import JourneySpec

    spec = JourneySpec(1, None, date(2027, 9, 1), date(2027, 11, 30), max_days=90)
    notice = catalog_notice(repo, NOW, "suite", [spec]) or ""
    assert "--cabin suite --from 2027-09 --to 2028-02" in notice
    assert "--cabin" not in (catalog_notice(repo, NOW, "inside", [spec]) or "")


def test_verify_freshness_follows_the_class(repo):
    sid = seed(repo, 1, 700, at=NOW)
    seed(repo, 1, 1500, cabin="balcony", at=NOW - timedelta(days=1))
    assert repo.newest_priced([sid], "cheapest")[sid] == NOW
    assert repo.newest_priced([sid], "balcony")[sid] == NOW - timedelta(days=1)
    assert repo.newest_priced([sid], "suite") == {}


# Crawling one class


def _crawl(tmp_path, repo, url, text, **options):
    fetcher = FakeFetcher({url: Page(url, 200, text)})
    seen = run_catalog(
        tmp_path,
        repo,
        fetcher,
        now=NOW,
        member_zip=None,
        say=lambda _line: None,
        region=9,
        **options,
    )
    return fetcher, seen


def test_a_class_crawl_fetches_with_rm_and_stores_that_series(tmp_path, repo):
    inside = seed(repo, 1, 700)
    url = f"{SITE}/ticker.cfm?r=9&rm=2"
    text = page_html(row_html(1, JUN, 7, 1, 2, 1500))
    fetcher, seen = _crawl(tmp_path, repo, url, text, cabin="balcony")
    assert fetcher.requested == [url]
    assert seen == 1
    observed = {(o.cabin_class, o.price) for o in repo.observations(inside)}
    assert observed == {("inside", 700), ("balcony", 1500)}
    [page] = repo.pages()
    assert page.search_name == "catalog"


def test_a_class_crawl_leaves_the_other_classes_as_they_were(tmp_path, repo):
    seed(repo, 1, 700)
    seed(repo, 2, 800)
    before_market = repo.market_rows("inside")
    before_offered = offered(repo)
    url = f"{SITE}/ticker.cfm?r=9&rm=2"
    text = page_html(row_html(1, JUN, 7, 1, 2, 1500))
    later = NOW + timedelta(days=20)  # far past the market's freshness window
    repo2 = run_catalog(
        tmp_path,
        repo,
        FakeFetcher({url: Page(url, 200, text)}),
        now=later,
        member_zip=None,
        say=lambda _line: None,
        region=9,
        cabin="balcony",
    )
    assert repo2 == 1
    assert repo.market_rows("inside") == before_market  # not made "gone" by it
    assert len(repo.market_rows("balcony")) == 1
    assert offered(repo) == before_offered


def test_a_class_crawl_never_relinks_fastdeal_numbers(tmp_path, repo):
    old = seed(repo, 1, 700)
    url = f"{SITE}/ticker.cfm?r=9&rm=2"
    # Same ship, date, Ports and nights under a new #: a default crawl would re-link.
    text = page_html(row_html(5, JUN, 7, 1, 2, 1500, ship=1))
    _crawl(tmp_path, repo, url, text, cabin="balcony")
    assert repo.sailing_for_fastdeal(5) != old
    assert repo.latest_fastdeal(old) == 1


def test_the_default_crawl_is_the_cheapest_listing_with_no_rm(tmp_path, repo):
    url = f"{SITE}/ticker.cfm?r=9"
    fetcher, _ = _crawl(tmp_path, repo, url, page_html(row_html(1, JUN, 7, 1, 2, 700)))
    assert fetcher.requested == [url]
    assert {o.cabin_class for o in repo.observations(1)} == {"inside"}


# Verify settles the class searched


def _detail(*blocks):
    return detail_html(*blocks)


def _departure(repo, sid, price, cabin="inside") -> Departure:
    return Departure(sid, 1, 2, JUN, 7, price, "Line", "Ship1", "P1", "P2", cabin=cabin)


def _verify(tmp_path, repo, page, cabin):
    sid = 1
    url = f"{SITE}/fastdeal.cfm?deal=1"
    itin = f"{SITE}/fastdeal_tab.cfm?deal=1&type=itinerary"
    fetcher = FakeFetcher(
        {url: Page(url, 200, page), itin: Page(itin, 200, "<html></html>")}
    )

    def search():
        found = source(repo, cabin).between(*SOURCE_ARGS)
        return [Journey((d,)) for d in found]

    return verify_until_settled(
        tmp_path,
        repo,
        fetcher,
        search,
        now=NOW + timedelta(days=1),
        member_zip=None,
        say=lambda _line: None,
        verify_age=0,
        cabin=cabin,
    ), sid


def test_a_cheapest_verify_says_which_class_the_page_priced_lowest(tmp_path, repo):
    seed(repo, 1, 700)
    page = _detail(cabin_prices("Inside", 1500), cabin_prices("Balcony", 900))
    result, sid = _verify(tmp_path, repo, page, "cheapest")
    [journey] = result.journeys
    assert (journey.legs[0].price, journey.legs[0].cabin) == (900, "balcony")
    assert offered(repo, "inside") == {}  # the settled price is not an inside one


def test_a_class_verify_settles_that_classes_price(tmp_path, repo):
    seed(repo, 1, 700)
    seed(repo, 1, 1500, cabin="balcony")
    page = _detail(cabin_prices("Inside", 650), cabin_prices("Balcony", 1400))
    result, _ = _verify(tmp_path, repo, page, "balcony")
    [journey] = result.journeys
    assert (journey.legs[0].price, journey.legs[0].cabin) == (1400, "balcony")
    assert offered(repo) == {1: (650, "inside")}  # the page's inside line, as seen


def test_a_class_the_page_no_longer_prices_drops_that_class_only(tmp_path, repo):
    seed(repo, 1, 700)
    seed(repo, 1, 1500, cabin="balcony")
    page = _detail(cabin_prices("Inside", 650))
    result, _ = _verify(tmp_path, repo, page, "balcony")
    assert result.journeys == []
    assert result.sold_out == 1
    assert offered(repo, "balcony") == {}
    assert 1 in offered(repo, "inside")


def test_a_class_verify_survives_reparse(tmp_path, repo):
    url = f"{SITE}/ticker.cfm?r=9&rm=2"
    _crawl(
        tmp_path, repo, url, page_html(row_html(1, JUN, 7, 1, 2, 1500)), cabin="balcony"
    )
    page = _detail(cabin_prices("Inside", 650), cabin_prices("Balcony", 1400))
    # Kept as verify keeps it: the URL carries the class in a fragment.
    run = repo.start_run(NOW + timedelta(days=1))
    detail_url = f"{SITE}/fastdeal.cfm?deal=1#cabin=balcony"
    repo.record_page(run, "verify", detail_url, save_page(tmp_path, run, 1, page))
    record_main_page(
        repo,
        run,
        1,
        parse_detail(page),
        repo.search_price(1, "balcony"),
        None,
        "balcony",
    )
    before = repo.search_price(1, "balcony")
    assert before is not None
    assert before.price == 1400
    run_reparse(tmp_path, repo, say=lambda _line: None)
    assert repo.search_price(1, "balcony") == before


def test_a_class_crawl_page_reparses_into_its_class(tmp_path, repo):
    url = f"{SITE}/ticker.cfm?r=9&rm=2"
    text = page_html(row_html(1, JUN, 7, 1, 2, 1500))
    _crawl(tmp_path, repo, url, text, cabin="balcony")
    run_reparse(tmp_path, repo, say=lambda _line: None)
    assert {o.cabin_class for o in repo.observations(1)} == {"balcony"}


# The Journey keeps its cabin


def test_a_stored_journey_keeps_its_cabin_and_an_old_one_has_none():
    leg = _departure(None, 1, 700, "balcony")
    assert decode_journey(encode_journey(Journey((leg,)))).legs[0].cabin == "balcony"
    old = '{"legs": [], "end_transfer_km": 0, "end_name": "", "ashore_rate": 0}'
    assert decode_journey(old).legs == ()


def test_the_journey_view_names_each_sailings_cabin():
    from rich.console import Console

    from cruise.output import journeys_view

    leg = _departure(None, 1, 700, "balcony")
    console = Console(width=100, record=True)
    console.print(journeys_view("t", [Journey((leg,))]))
    assert "$700 balcony" in console.export_text()


# The command line


def _world(home: Path):
    from helpers import journey_world

    return journey_world(home)


ARGS = [
    "journey", "find", "1", "--end", "3", "--from", "2027-06-01", "--to", "2027-06-10",
]  # fmt: skip


def test_find_prints_the_cabin_of_every_sailing(cli, tmp_path):
    deps, _ = _world(tmp_path)
    result = cli.invoke(app, ARGS, obj=deps)
    assert result.exit_code == 0, result.output
    assert "$700 inside" in result.output


def test_find_by_class_leaves_out_sailings_with_no_price_in_it(cli, tmp_path):
    deps, _ = _world(tmp_path)
    result = cli.invoke(app, [*ARGS, "--cabin", "balcony"], obj=deps)
    assert result.exit_code == 0, result.output
    assert "No Journeys found." in result.output
    assert "balcony catalog" in result.output  # the notice names the class


def test_cabin_round_trips_through_save_check_and_look(cli, tmp_path):
    deps, _ = _world(tmp_path)
    result = cli.invoke(app, [*ARGS, "--cabin", "inside", "--save", "trip"], obj=deps)
    assert result.exit_code == 0, result.output
    (saved,) = load_journeys(tmp_path / "queries.toml")
    assert saved.cabin == "inside"
    assert 'cabin = "inside"' in (tmp_path / "queries.toml").read_text()
    assert cli.invoke(app, ["check"], obj=deps).exit_code == 0
    looked = cli.invoke(app, ["look", "--no-open"], obj=deps)
    assert looked.exit_code == 0, looked.output
    repo = Repository(tmp_path / "cruise.db")
    try:
        stored = repo.latest_journeys("trip")
    finally:
        repo.close()
    assert stored is not None
    assert {leg.cabin for j in stored.journeys for leg in j.legs} == {"inside"}
    assert "inside" in (tmp_path / "report.html").read_text()


def test_the_default_cabin_is_not_written_and_a_bad_one_is_refused(cli, tmp_path):
    deps, _ = _world(tmp_path)
    cli.invoke(app, [*ARGS, "--save", "trip"], obj=deps)
    assert "cabin" not in (tmp_path / "queries.toml").read_text()
    bad = cli.invoke(app, [*ARGS, "--cabin", "penthouse"], obj=deps)
    assert bad.exit_code == 1
    (tmp_path / "queries.toml").write_text(
        '[journey.x]\nstart = 1\nfrom = "2027-06-01"\nto = "2027-06-10"\ncabin = "attic"\n'
    )
    checked = cli.invoke(app, ["check"], obj=deps)
    assert checked.exit_code != 0
    assert "journey.x" in checked.output


def test_catalog_refresh_cabin_crawls_that_class(cli, tmp_path):
    import json

    from cruise.cookies import COOKIE_NAMES

    (tmp_path / "cookies.json").write_text(json.dumps({n: "v" for n in COOKIE_NAMES}))
    url = f"{SITE}/ticker.cfm?sm=20276&tm=20276&r=9&rm=3"
    text = page_html(row_html(1, JUN, 7, 1, 2, 4000))
    fetcher = FakeFetcher({url: Page(url, 200, text)})
    deps = Deps(tmp_path, FakeBrowser({}), lambda _: fetcher, clock=lambda: NOW)
    args = ["catalog", "refresh", "--region", "9", "--from", "2027-06"]
    ok = cli.invoke(app, [*args, "--to", "2027-06", "--cabin", "suite"], obj=deps)
    assert ok.exit_code == 0, ok.output
    assert fetcher.requested == [url]
    bad = cli.invoke(app, [*args, "--cabin", "inside"], obj=deps)
    assert bad.exit_code != 0


def test_saved_journey_cabin_defaults_to_cheapest():
    assert SavedJourney("x", 1, JUN, JUN).cabin == "cheapest"
