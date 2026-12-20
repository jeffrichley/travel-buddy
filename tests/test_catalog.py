import json
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from cruise.catalog import run_catalog
from cruise.cli import Deps, app
from cruise.cookies import COOKIE_NAMES
from cruise.crawl import REGIONS, CrawledPage
from cruise.http import SITE, Page
from cruise.look import LoggedOutError
from cruise.repository import Repository
from cruise.ticker import parse_ticker
from helpers import FakeBrowser, FakeFetcher

SAMPLE = (
    Path(__file__).parent / "samples" / "ticker-alaska-jun2027-balcony.html"
).read_text()
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
EMPTY = '<table class="ticker deals"></table>'


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Repository]:
    opened = Repository(tmp_path / "cruise.db")
    yield opened
    opened.close()


def _url(query: str) -> str:
    return f"{SITE}/ticker.cfm?{query}"


def _catalog(tmp_path, repo, pages, **options):
    fetcher = FakeFetcher(pages)
    said: list[str] = []
    seen = run_catalog(
        tmp_path,
        repo,
        fetcher,
        now=NOW,
        member_zip="98101",
        say=said.append,
        **options,
    )
    return fetcher, seen, said


def test_a_narrowed_refresh_fetches_just_that_region_and_window(tmp_path, repo):
    url = _url("sm=20276&tm=20276&r=9")
    fetcher, seen, _ = _catalog(
        tmp_path,
        repo,
        {url: Page(url, 200, SAMPLE)},
        region=9,
        start=date(2027, 6, 1),
        end=date(2027, 6, 1),
    )
    assert fetcher.requested == [url]
    assert seen == 7


def test_it_records_observations_only_no_search_hits(tmp_path, repo):
    url = _url("r=9")
    _catalog(tmp_path, repo, {url: Page(url, 200, SAMPLE)}, region=9)
    assert repo.matches(1, "catalog") == []
    [page] = repo.pages()
    assert page.search_name == "catalog"
    assert repo.observations(1) and repo.observations(1)[0].price is not None


def test_no_options_covers_every_region_and_all_months(tmp_path, repo):
    root = f"{SITE}/ticker.cfm"
    pages = {
        root: Page(root, 200, "Your search produced 53,239 departures, too many"),
    }
    for region in REGIONS:
        url = _url(f"r={region}")
        pages[url] = Page(url, 200, SAMPLE if region == 9 else EMPTY)
    fetcher, seen, _ = _catalog(tmp_path, repo, pages)
    assert fetcher.requested[0] == root
    assert sorted(int(u.rsplit("=", 1)[1]) for u in fetcher.requested[1:]) == sorted(
        REGIONS
    )
    assert seen == 7


def test_a_logged_out_refresh_stops(tmp_path, repo):
    root = f"{SITE}/ticker.cfm"
    with pytest.raises(LoggedOutError):
        _catalog(tmp_path, repo, {root: Page(f"{SITE}/login.cfm", 200, "log in")})


def _deps(home: Path, pages: dict[str, Page]) -> tuple[Deps, FakeFetcher]:
    (home / "cookies.json").write_text(json.dumps({n: "v" for n in COOKIE_NAMES}))
    fetcher = FakeFetcher(pages)
    deps = Deps(home, FakeBrowser({}), lambda _: fetcher, clock=lambda: NOW)
    return deps, fetcher


def test_cli_catalog_refresh_with_options_narrows_the_crawl(cli, tmp_path):
    url = _url("sm=20276&tm=20277&r=9")
    deps, fetcher = _deps(tmp_path, {url: Page(url, 200, SAMPLE)})
    result = cli.invoke(
        app,
        ["catalog", "refresh", "--region", "9", "--from", "2027-06", "--to", "2027-07"],
        obj=deps,
    )
    assert result.exit_code == 0, result.output
    assert fetcher.requested == [url]
    stored = Repository(tmp_path / "cruise.db")
    try:
        assert len(stored.market_rows("inside")) == 7
    finally:
        stored.close()


def test_cli_catalog_refresh_rejects_a_bad_month(cli, tmp_path):
    deps, fetcher = _deps(tmp_path, {})
    result = cli.invoke(app, ["catalog", "refresh", "--from", "June"], obj=deps)
    assert result.exit_code != 0
    assert fetcher.requested == []


def test_sailings_are_stamped_with_the_region_the_page_was_fetched_for(tmp_path, repo):
    url = _url("r=9")
    _catalog(tmp_path, repo, {url: Page(url, 200, SAMPLE)}, region=9)
    assert {r.region_id for r in repo.market_rows("inside")} == {9}


class _Refused:
    """A fetcher whose site resets every connection after `ok` pages."""

    def __init__(self, pages: dict[str, Page], ok: int) -> None:
        self.pages, self.ok, self.requested = pages, ok, []

    def fetch(self, url: str) -> Page:
        self.requested.append(url)
        if len(self.requested) > self.ok:
            raise httpx.ConnectError("reset")
        return self.pages[url]


def _full_site() -> dict[str, Page]:
    root = f"{SITE}/ticker.cfm"
    pages = {root: Page(root, 200, "Your search produced 53,239 departures, too many")}
    for region in REGIONS:
        url = _url(f"r={region}")
        pages[url] = Page(url, 200, SAMPLE if region == 9 else EMPTY)
    return pages


def test_a_refresh_stops_cleanly_at_the_page_cap_keeping_what_it_had(cli, tmp_path):
    deps, fetcher = _deps(tmp_path, _full_site())
    result = cli.invoke(app, ["catalog", "refresh", "--max-pages", "3"], obj=deps)
    assert result.exit_code == 1
    assert "page cap 3 reached after 3 pages; what was fetched is kept" in result.output
    assert "Traceback" not in result.output
    assert len(fetcher.requested) == 3
    stored = Repository(tmp_path / "cruise.db")
    try:
        assert len(stored.pages()) == 3
    finally:
        stored.close()


def test_the_page_cap_comes_from_config_unless_overridden(cli, tmp_path):
    (tmp_path / "config.toml").write_text("max_pages = 2\n")
    deps, fetcher = _deps(tmp_path, _full_site())
    result = cli.invoke(app, ["catalog", "refresh"], obj=deps)
    assert "page cap 2 reached after 2 pages" in result.output
    assert len(fetcher.requested) == 2
    result = cli.invoke(app, ["catalog", "refresh", "--max-pages", "4"], obj=deps)
    assert "page cap 4 reached after 4 pages" in result.output


def test_a_site_that_stops_answering_ends_the_run_cleanly(cli, tmp_path):
    (tmp_path / "cookies.json").write_text(json.dumps({n: "v" for n in COOKIE_NAMES}))
    refused = _Refused(_full_site(), 2)
    deps = Deps(tmp_path, FakeBrowser({}), lambda _: refused, clock=lambda: NOW)
    result = cli.invoke(app, ["catalog", "refresh"], obj=deps)
    assert result.exit_code == 1
    assert (
        "site stopped answering after 3 pages; what was fetched is kept"
        in result.output
    )
    assert "Traceback" not in result.output
    stored = Repository(tmp_path / "cruise.db")
    try:
        assert len(stored.pages()) == 2
    finally:
        stored.close()


# A Sailing the site renumbered

JUNE = {"region": 9, "start": date(2027, 6, 1), "end": date(2027, 6, 30)}
OLD_DEAL, NEW_DEAL = 28271, 99001


def _june_page(text: str) -> dict[str, Page]:
    url = _url("sm=20276&tm=20276&r=9")
    return {url: Page(url, 200, text)}


def _sailings(repo: Repository) -> int:
    return repo._db.execute("SELECT COUNT(*) FROM sailings").fetchone()[0]  # noqa: SLF001


def test_a_finished_refresh_gives_a_renumbered_sailing_its_old_history(tmp_path, repo):
    _catalog(tmp_path, repo, _june_page(SAMPLE), **JUNE)
    old = repo.sailing_for_fastdeal(OLD_DEAL)
    assert old is not None
    renumbered = SAMPLE.replace(str(OLD_DEAL), str(NEW_DEAL))
    _, _, said = _catalog(tmp_path, repo, _june_page(renumbered), **JUNE)
    assert repo.sailing_for_fastdeal(NEW_DEAL) == old
    assert repo.latest_fastdeal(old) == NEW_DEAL
    assert _sailings(repo) == 7
    assert len(repo.observations(old)) == 2
    assert any("new FastDeal #" in line for line in said)


def test_a_refresh_that_leaves_the_old_sailings_region_out_does_not_relink(
    tmp_path, repo
):
    _catalog(tmp_path, repo, _june_page(SAMPLE), **JUNE)
    renumbered = SAMPLE.replace(str(OLD_DEAL), str(NEW_DEAL))
    other = _url("sm=20276&tm=20276&r=31")
    pages = {other: Page(other, 200, renumbered)}
    _catalog(tmp_path, repo, pages, region=31, start=JUNE["start"], end=JUNE["end"])
    assert repo.sailing_for_fastdeal(NEW_DEAL) != repo.sailing_for_fastdeal(OLD_DEAL)
    assert _sailings(repo) == 8


def test_a_refresh_that_could_not_split_a_page_does_not_relink(
    tmp_path, repo, monkeypatch
):
    _catalog(tmp_path, repo, _june_page(SAMPLE), **JUNE)
    renumbered = SAMPLE.replace(str(OLD_DEAL), str(NEW_DEAL))
    rows = parse_ticker(renumbered, date(2027, 1, 1))
    url = _url("sm=20276&tm=20276&r=9")
    left_out = CrawledPage(url, Page(url, 200, "too many"), [], True)
    monkeypatch.setattr(
        "cruise.catalog.crawl",
        lambda *_a, **_k: iter(
            [CrawledPage(url, Page(url, 200, renumbered), rows), left_out]
        ),
    )
    _catalog(tmp_path, repo, {}, **JUNE)
    assert repo.sailing_for_fastdeal(NEW_DEAL) != repo.sailing_for_fastdeal(OLD_DEAL)


def test_a_logged_out_refresh_does_not_relink(tmp_path, repo):
    _catalog(tmp_path, repo, _june_page(SAMPLE), **JUNE)
    url = _url("sm=20276&tm=20276&r=9")
    with pytest.raises(LoggedOutError):
        _catalog(
            tmp_path, repo, {url: Page(f"{SITE}/login.cfm", 200, "log in")}, **JUNE
        )
    assert _sailings(repo) == 7
