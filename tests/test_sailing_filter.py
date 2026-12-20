"""The one-Sailing filter: `sailing = {ship, date, port, nights}` on a Search or Watch."""

import json
import textwrap
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from cruise.cli import Deps, app
from cruise.cookies import COOKIE_NAMES
from cruise.http import SITE, Page
from cruise.look import run_look
from cruise.queries import QueryError, load_searches, ticker_url
from cruise.repository import Repository
from cruise.watches import evaluate_watches, load_watches
from helpers import FakeBrowser, FakeFetcher

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
URL = f"{SITE}/ticker.cfm?sm=20276&tm=20276&sd=2&td=2&s=932"
ENTRY = (
    '[search.one]\nsailing = {ship = 932, date = "2027-06-02", port = 8, nights = 7}\n'
)


def _row(
    deal: int,
    ship: int,
    nights: int,
    day: int = 2,
    port: int = 8,
    end: int = 8,
    our: int = 1000,
) -> str:
    return f"""<tr><td class="fd"><a href="/fastdeal.cfm?deal={deal}">#{deal}</a></td>
    <td class="n">{nights}</td><td class="dt">Jun {day}, 2027</td>
    <td class="d"><a href="/cruiseports/viewport.cfm?port={port}">P{port}</a></td>
    <td class="e"><a href="/cruiseports/viewport.cfm?port={end}">End{end}</a></td>
    <td class="ls"><a href="/x.cfm">Line</a> / <a href="/ship.cfm?shipid={ship}">S{ship}</a></td>
    <td class="r">5</td><td class="br">$3,000</td><td class="our">${our:,}</td>
    <td class="p">50%</td><td class="st"></td></tr>"""


# the wanted Sailing plus: another length, another port, another day, another ship
PAGE = (
    '<table class="ticker deals">'
    + "".join(
        [
            _row(1, 932, 7),
            _row(2, 932, 10),
            _row(3, 932, 7, port=9),
            _row(4, 932, 7, day=3),
            _row(5, 111, 7),
        ]
    )
    + "</table>"
)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Repository]:
    opened = Repository(tmp_path / "cruise.db")
    yield opened
    opened.close()


def _search(tmp_path: Path, text: str = ENTRY):
    path = tmp_path / "queries.toml"
    path.write_text(text)
    return load_searches(path)[0]


def test_the_filter_is_read_into_the_search(tmp_path):
    sailing = _search(tmp_path).sailing
    assert sailing is not None
    assert (sailing.ship, sailing.date, sailing.port, sailing.nights) == (
        932,
        date(2027, 6, 2),
        8,
        7,
    )


def test_the_fetch_names_the_ship_and_the_start_month_and_day(tmp_path):
    assert ticker_url(_search(tmp_path)) == URL


@pytest.mark.parametrize(
    "value",
    [
        '{ship = 932, date = "2027-06-02", port = 8}',
        '{ship = 932, date = "2027-06-02", port = 8, nights = 7, extra = 1}',
        '{ship = "x", date = "2027-06-02", port = 8, nights = 7}',
        '{ship = 932, date = "2027-06", port = 8, nights = 7}',
        '{ship = 932, date = "2027-02-30", port = 8, nights = 7}',
        '{ship = 932, date = "2027-06-02", port = 8, nights = 0}',
        '"932"',
    ],
)
def test_a_malformed_filter_is_rejected_naming_the_search(tmp_path, value):
    with pytest.raises(QueryError, match=r"search\.one: sailing"):
        _search(tmp_path, f"[search.one]\nsailing = {value}\n")


def test_only_the_named_sailing_matches_among_look_alikes(tmp_path, repo):
    fetcher = FakeFetcher({URL: Page(URL, 200, PAGE)})
    result = run_look(
        tmp_path,
        repo,
        [_search(tmp_path)],
        fetcher,
        now=NOW,
        member_zip=None,
        say=lambda _: None,
    )
    assert fetcher.requested == [URL]
    [match] = result["one"]
    assert (match.nights, match.start_port_name, match.ship_name) == (7, "P8", "S932")


def test_a_watch_with_the_filter_fires_on_its_conditions(tmp_path, repo):
    path = tmp_path / "queries.toml"
    path.write_text(
        '[watch.w]\nsailing = {ship = 932, date = "2027-06-02", port = 8, nights = 7}\n'
        "[watch.w.conditions]\nprice_at_most = 1500\n"
    )
    (watch,) = load_watches(path)
    fetcher = FakeFetcher({URL: Page(URL, 200, PAGE)})
    run_look(
        tmp_path,
        repo,
        [watch.search],
        fetcher,
        now=NOW,
        member_zip=None,
        say=lambda _: None,
    )
    evaluate_watches(repo, 1, [watch])
    [firing] = repo.firings(run_id=1, watch="w")
    assert firing.price == 1000


def test_check_rejects_a_malformed_filter_and_show_prints_it(cli, tmp_path):
    (tmp_path / "cookies.json").write_text(json.dumps({n: "v" for n in COOKIE_NAMES}))
    (tmp_path / "queries.toml").write_text(
        textwrap.dedent(ENTRY) + "[search.bad]\nsailing = {ship = 1}\n"
    )
    deps = Deps(
        tmp_path, FakeBrowser({}), lambda _c: FakeFetcher({}), clock=lambda: NOW
    )
    checked = cli.invoke(app, ["check"], obj=deps)
    assert checked.exit_code != 0
    assert "search.bad: sailing" in checked.output
    shown = cli.invoke(app, ["search", "show", "one"], obj=deps)
    assert 'date = "2027-06-02"' in shown.output
    listed = cli.invoke(app, ["search", "list"], obj=deps)
    assert "ship=932" in listed.output
    assert "2027-06-02" in listed.output


def test_a_one_sailing_watch_covers_every_deal_that_matches_each_on_its_own(
    tmp_path, repo
):
    path = tmp_path / "queries.toml"
    path.write_text(
        '[watch.w]\nsailing = {ship = 932, date = "2027-06-02", port = 8, nights = 7}\n'
        "[watch.w.conditions]\nprice_at_most = 1500\nnew_sailing = true\n"
    )
    (watch,) = load_watches(path)

    def page(vancouver: int, seward: int) -> dict[str, Page]:
        rows = _row(1, 932, 7, end=253, our=vancouver) + _row(
            6, 932, 7, end=77, our=seward
        )
        return {URL: Page(URL, 200, f'<table class="ticker deals">{rows}</table>')}

    for day, (vancouver, seward) in enumerate(
        [(2000, 2000), (1400, 2000), (1400, 1300)]
    ):
        run_look(
            tmp_path,
            repo,
            [watch.search],
            FakeFetcher(page(vancouver, seward)),
            now=NOW + timedelta(days=day),
            member_zip=None,
            say=lambda _: None,
        )
        evaluate_watches(repo, repo.runs()[-1][0], [watch])
    found = [(f.fastdeal, f.end_port_name, f.price) for f in repo.firings(watch="w")]
    assert found == [(1, "End253", 1400), (6, "End77", 1300)]
