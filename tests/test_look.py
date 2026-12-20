from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from cruise.archive import read_page
from cruise.http import SITE, Page
from cruise.look import LoggedOutError, run_look
from cruise.queries import Search
from cruise.reparse import run_reparse
from cruise.repository import Repository
from helpers import FakeFetcher

SAMPLE = (
    Path(__file__).parent / "samples" / "ticker-alaska-jun2027-balcony.html"
).read_text()
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
ALASKA = Search("alaska-june", region=9)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Repository]:
    opened = Repository(tmp_path / "cruise.db")
    yield opened
    opened.close()


def _look(tmp_path: Path, repo: Repository, searches, pages):
    fetcher = FakeFetcher(pages)
    said: list[str] = []
    result = run_look(
        tmp_path, repo, searches, fetcher, now=NOW, member_zip="98101", say=said.append
    )
    return fetcher, result, said


def test_look_fetches_each_search_and_returns_matches_cheapest_first(tmp_path, repo):
    url = f"{SITE}/ticker.cfm?r=9"
    fetcher, result, _ = _look(tmp_path, repo, [ALASKA], {url: Page(url, 200, SAMPLE)})
    assert fetcher.requested == [url]
    prices = [m.price for m in result["alaska-june"]]
    assert prices == [1383, 1699, 2199, 2219, 2999, 5900, 7599]
    assert result["alaska-june"][0].per_night == pytest.approx(1383 / 7)


def test_every_row_becomes_an_observation_with_the_member_zip(tmp_path, repo):
    url = f"{SITE}/ticker.cfm?r=9"
    _, result, _ = _look(tmp_path, repo, [ALASKA], {url: Page(url, 200, SAMPLE)})
    [obs] = repo.observations(result["alaska-june"][0].sailing_id)
    assert (obs.cabin_class, obs.rate_type, obs.member_zip, obs.price) == (
        "inside",
        "standard",
        "98101",
        1383,
    )


def test_every_fetched_page_is_archived_and_indexed_by_run(tmp_path, repo):
    url = f"{SITE}/ticker.cfm?r=9"
    _look(tmp_path, repo, [ALASKA], {url: Page(url, 200, SAMPLE)})
    [record] = repo.pages()
    assert (record.search_name, record.url) == ("alaska-june", url)
    assert read_page(tmp_path, record.path) == SAMPLE


def test_a_second_look_adds_observations_to_the_same_sailings(tmp_path, repo):
    url = f"{SITE}/ticker.cfm?r=9"
    pages = {url: Page(url, 200, SAMPLE)}
    for _ in range(2):
        run_look(
            tmp_path,
            repo,
            [ALASKA],
            FakeFetcher(pages),
            now=NOW,
            member_zip=None,
            say=print,
        )
    result = repo.matches(2, "alaska-june")
    assert len(result) == 7
    assert len(repo.observations(result[0].sailing_id)) == 2


def test_a_login_redirect_stops_the_look(tmp_path, repo):
    url = f"{SITE}/ticker.cfm?r=9"
    pages = {url: Page(f"{SITE}/login.cfm", 200, "log in")}
    with pytest.raises(LoggedOutError):
        _look(tmp_path, repo, [ALASKA], pages)


def test_a_search_over_the_cap_is_split_and_every_piece_archived(tmp_path, repo):
    over = f"{SITE}/ticker.cfm?sm=20276&tm=20277&r=9"
    june = f"{SITE}/ticker.cfm?sm=20276&tm=20276&r=9"
    july = f"{SITE}/ticker.cfm?sm=20277&tm=20277&r=9"
    pages = {
        over: Page(over, 200, "Your search produced 1,500 departures, too many"),
        june: Page(june, 200, SAMPLE),
        july: Page(july, 200, SAMPLE),  # overlap: the same seven Sailings again
    }
    search = Search(
        "alaska", from_date=date(2027, 6, 1), to_date=date(2027, 7, 1), region=9
    )
    fetcher, result, _ = _look(tmp_path, repo, [search], pages)
    assert fetcher.requested == [over, june, july]
    assert len(result["alaska"]) == 7
    assert [p.url for p in repo.pages()] == [over, june, july]
    [obs] = repo.observations(result["alaska"][0].sailing_id)
    assert obs.price == 1383
    run_reparse(tmp_path, repo, say=lambda _: None)  # overlap stays de-duplicated
    assert len(repo.observations(result["alaska"][0].sailing_id)) == 1


def _row_html(deal, ship, status, our="$1,000", port_end=8):
    return f"""<tr><td class="fd"><a href="/fastdeal.cfm?deal={deal}">#{deal}</a></td>
    <td class="n">7</td><td class="dt">Jun 2, 2027</td>
    <td class="d"><a href="/cruiseports/viewport.cfm?port=8">Seward</a></td>
    <td class="e"><a href="/cruiseports/viewport.cfm?port={port_end}">End</a></td>
    <td class="ls"><a href="/x.cfm">Line</a> / <a href="/ship.cfm?shipid={ship}">S{ship}</a></td>
    <td class="r">5</td><td class="br">$3,000</td><td class="our">{our}</td>
    <td class="p">50%</td><td class="st">{status}</td></tr>"""


def _page(*rows):
    return '<table class="ticker deals">' + "".join(rows) + "</table>"


def test_sold_out_rows_are_stored_but_left_out_of_results(tmp_path, repo):
    url = f"{SITE}/ticker.cfm"
    html = _page(_row_html(1, 10, ""), _row_html(2, 11, "Sold Out"))
    _, result, _ = _look(tmp_path, repo, [Search("a")], {url: Page(url, 200, html)})
    assert [m.ship_name for m in result["a"]] == ["S10"]
    _, again, _ = _look(
        tmp_path,
        repo,
        [Search("b", include_sold_out=True)],
        {url: Page(url, 200, html)},
    )
    assert len(again["b"]) == 2


def test_post_parse_filters_apply_and_resident_rows_get_their_own_rate_type(
    tmp_path, repo
):
    url = f"{SITE}/ticker.cfm"
    html = _page(
        _row_html(1, 10, "Resident Rate!", our="$900"),
        _row_html(2, 11, "", our="$2,000"),
    )
    _, result, _ = _look(
        tmp_path, repo, [Search("a", max_price=1000)], {url: Page(url, 200, html)}
    )
    [match] = result["a"]
    [obs] = repo.observations(match.sailing_id)
    assert obs.rate_type == "resident"
    # the filtered-out row was still recorded
    other = _look(tmp_path, repo, [Search("b")], {url: Page(url, 200, html)})[1]["b"]
    assert [repo.observations(m.sailing_id)[-1].rate_type for m in other] == [
        "resident",
        "standard",
    ]


def test_several_cabin_classes_give_one_fetch_and_one_series_each(tmp_path, repo):
    search = Search("a", cabins=("inside", "balcony"))
    urls = {
        f"{SITE}/ticker.cfm": _page(_row_html(1, 10, "", our="$800")),
        f"{SITE}/ticker.cfm?rm=2": _page(_row_html(1, 10, "", our="$1,200")),
    }
    fetcher, result, _ = _look(
        tmp_path, repo, [search], {u: Page(u, 200, h) for u, h in urls.items()}
    )
    assert fetcher.requested == list(urls)
    assert [(m.cabin_class, m.price) for m in result["a"]] == [
        ("inside", 800),
        ("balcony", 1200),
    ]
    assert len(repo.pages()) == 2
