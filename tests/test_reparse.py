import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from cruise.archive import save_page
from cruise.catalog import run_catalog
from cruise.detail import parse_detail
from cruise.http import SITE, Page
from cruise.journey_verify import record_main_page
from cruise.look import run_look
from cruise.queries import Search
from cruise.reparse import run_reparse
from cruise.repository import Repository, SearchPrice
from cruise.watches import Condition, Watch, evaluate_watches
from helpers import FakeFetcher, detail_html

SAMPLE = (
    Path(__file__).parent / "samples" / "ticker-alaska-jun2027-balcony.html"
).read_text()
URL = f"{SITE}/ticker.cfm?r=9"
ALASKA = Search("alaska-june", region=9)
DERIVED = ("sailings", "fastdeal_numbers", "observations", "search_hits")


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Repository]:
    opened = Repository(tmp_path / "cruise.db")
    yield opened
    opened.close()


def _snapshot(db: Path, tables: tuple[str, ...]) -> dict[str, list[tuple]]:
    conn = sqlite3.connect(db)
    try:
        return {
            t: conn.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall()
            for t in tables
        }
    finally:
        conn.close()


def _two_runs(tmp_path: Path, repo: Repository) -> None:
    cheaper = SAMPLE.replace("1,383", "1,299")
    for day, html in ((17, SAMPLE), (18, cheaper)):
        run_look(
            tmp_path,
            repo,
            [ALASKA],
            FakeFetcher({URL: Page(URL, 200, html)}),
            now=datetime(2026, 12, day, 9, 0, tzinfo=UTC),
            member_zip="98101",
            say=lambda _: None,
        )


def test_reparse_rebuilds_derived_tables_from_the_kept_pages(tmp_path, repo):
    _two_runs(tmp_path, repo)
    before = _snapshot(tmp_path / "cruise.db", DERIVED)
    assert before["observations"]
    conn = sqlite3.connect(tmp_path / "cruise.db")
    conn.execute("UPDATE observations SET price = 1")
    conn.execute("DELETE FROM search_hits")
    conn.commit()
    conn.close()
    summary = run_reparse(tmp_path, repo, say=lambda _: None)
    assert _snapshot(tmp_path / "cruise.db", DERIVED) == before
    assert summary.pages == 2


def test_reparse_twice_gives_the_same_store(tmp_path, repo):
    _two_runs(tmp_path, repo)
    run_reparse(tmp_path, repo, say=lambda _: None)
    once = _snapshot(tmp_path / "cruise.db", (*DERIVED, "runs", "pages"))
    run_reparse(tmp_path, repo, say=lambda _: None)
    assert _snapshot(tmp_path / "cruise.db", (*DERIVED, "runs", "pages")) == once


def test_reparse_applies_in_run_order_so_first_and_last_run_hold(tmp_path, repo):
    _two_runs(tmp_path, repo)
    run_reparse(tmp_path, repo, say=lambda _: None)
    conn = sqlite3.connect(tmp_path / "cruise.db")
    spans = {r for r in conn.execute("SELECT first_run, last_run FROM sailings")}
    conn.close()
    assert spans == {(1, 2)}


def test_reparse_keeps_each_runs_member_zip(tmp_path, repo):
    _two_runs(tmp_path, repo)
    run_reparse(tmp_path, repo, say=lambda _: None)
    conn = sqlite3.connect(tmp_path / "cruise.db")
    zips = {r[0] for r in conn.execute("SELECT member_zip FROM observations")}
    conn.close()
    assert zips == {"98101"}


UNTOUCHED = ("runs", "pages", "watch_state", "firings")


def test_reparse_leaves_runs_pages_watch_state_and_firings_alone(tmp_path, repo):
    watch = Watch(ALASKA, (Condition("price", "1400"),))
    for day, html in ((17, SAMPLE), (18, SAMPLE.replace("1,383", "1,299"))):
        run_look(
            tmp_path,
            repo,
            [watch.search],
            FakeFetcher({URL: Page(URL, 200, html)}),
            now=datetime(2026, 12, day, 9, 0, tzinfo=UTC),
            member_zip=None,
            say=lambda _: None,
        )
        evaluate_watches(repo, repo.runs()[-1][0], [watch])
    kept = _snapshot(tmp_path / "cruise.db", UNTOUCHED)
    assert kept["firings"]
    assert kept["watch_state"]
    run_reparse(tmp_path, repo, say=lambda _: None)
    assert _snapshot(tmp_path / "cruise.db", UNTOUCHED) == kept
    assert [f.ship_name for f in repo.firings()]  # still joins to rebuilt Sailings


def test_reparse_with_no_pages_is_a_no_op(tmp_path, repo):
    summary = run_reparse(tmp_path, repo, say=lambda _: None)
    assert summary.pages == 0


def test_reparse_reapplies_the_searchs_filters_and_cabin_class(tmp_path, repo):
    search = Search("alaska-june", region=9, max_price=2000, cabins=("balcony",))
    url = f"{SITE}/ticker.cfm?r=9&rm=2"
    run_look(
        tmp_path,
        repo,
        [search],
        FakeFetcher({url: Page(url, 200, SAMPLE)}),
        now=datetime(2026, 12, 17, 9, 0, tzinfo=UTC),
        member_zip=None,
        say=lambda _: None,
    )
    before = [(m.cabin_class, m.price) for m in repo.matches(1, "alaska-june")]
    assert before == [("balcony", 1383), ("balcony", 1699)]
    run_reparse(tmp_path, repo, say=lambda _: None, searches={"alaska-june": search})
    after = [(m.cabin_class, m.price) for m in repo.matches(1, "alaska-june")]
    assert after == before


def _detail_html(price: int, whose: str = "Our") -> str:
    """A detail page in the site's markup: one Balcony price."""
    return (
        '<div class="fastdeal-meta-container-outer balcony">'
        '<div class="fastdeal-meta-container-inner new">'
        f'<span class="price-label">{whose} Balcony</span>'
        f'<span class="price-amount"><a href="/c">${price:,}</a></span>'
        "</div></div>"
    )


def test_reparse_rebuilds_the_prices_a_verify_run_read_from_detail_pages(
    tmp_path, repo
):
    _two_runs(tmp_path, repo)
    deal = repo.latest_fastdeal(1)
    run = repo.start_run(datetime(2026, 12, 19, 9, 0, tzinfo=UTC))
    url = f"{SITE}/fastdeal.cfm?deal={deal}"
    repo.record_page(run, "verify", url, save_page(tmp_path, run, 1, _detail_html(901)))
    record_main_page(
        repo,
        run,
        1,
        parse_detail(_detail_html(901)),
        SearchPrice(1383, False, False),
        "98101",
    )
    singles = f"{url}&disp=107"  # an extra-rate page: its own series
    repo.record_page(
        run,
        "verify",
        singles,
        save_page(tmp_path, run, 2, _detail_html(1500, "Single")),
    )
    repo.record_detail_price(
        run,
        1,
        parse_detail(_detail_html(1500, "Single"), "singles").prices[0],
        member_zip="98101",
    )
    before = _snapshot(tmp_path / "cruise.db", ("observations",))
    run_reparse(tmp_path, repo, say=lambda _: None)
    assert _snapshot(tmp_path / "cruise.db", ("observations",)) == before


def test_reparse_makes_no_search_hits_for_catalog_or_journey_pages(tmp_path, repo):
    run = repo.start_run(datetime(2026, 12, 19, 9, 0, tzinfo=UTC))
    for name in ("catalog", "journey:5"):
        repo.record_page(run, name, URL, save_page(tmp_path, run, 1, SAMPLE))
    run_reparse(tmp_path, repo, say=lambda _: None)
    assert _snapshot(tmp_path / "cruise.db", ("search_hits",))["search_hits"] == []
    assert _snapshot(tmp_path / "cruise.db", ("observations",))["observations"]


def _start_dates(db: Path) -> set[str]:
    conn = sqlite3.connect(db)
    try:
        return {d for (d,) in conn.execute("SELECT start_date FROM sailings")}
    finally:
        conn.close()


def test_dates_without_a_year_take_the_year_of_the_run_that_fetched_them(
    tmp_path, repo
):
    # The live ticker leaves the year off dates in the year the page is served.
    yearless = SAMPLE.replace("Jun 2,<br/>2027&nbsp;", "Jun 2&nbsp;")
    run_look(
        tmp_path,
        repo,
        [ALASKA],
        FakeFetcher({URL: Page(URL, 200, yearless)}),
        now=datetime(2025, 3, 1, 9, 0, tzinfo=UTC),
        member_zip="98101",
        say=lambda _: None,
    )
    assert "2025-06-02" in _start_dates(tmp_path / "cruise.db")
    run_reparse(tmp_path, repo, say=lambda _: None)
    assert "2025-06-02" in _start_dates(tmp_path / "cruise.db")


def test_a_yearless_date_already_past_on_the_fetch_day_is_next_year_after_a_reparse(
    tmp_path, repo
):
    yearless = SAMPLE.replace("Jun 2,<br/>2027&nbsp;", "Jan 3&nbsp;")
    run_look(
        tmp_path,
        repo,
        [ALASKA],
        FakeFetcher({URL: Page(URL, 200, yearless)}),
        now=datetime(2026, 12, 31, 9, 0, tzinfo=UTC),
        member_zip="98101",
        say=lambda _: None,
    )
    assert "2027-01-03" in _start_dates(tmp_path / "cruise.db")
    run_reparse(tmp_path, repo, say=lambda _: None)
    assert "2027-01-03" in _start_dates(tmp_path / "cruise.db")


def test_a_sold_out_found_by_verify_survives_reparse_and_so_does_the_settled_price(
    tmp_path, repo
):
    _two_runs(tmp_path, repo)
    deal = repo.latest_fastdeal(1)
    url = f"{SITE}/fastdeal.cfm?deal={deal}"
    sold = detail_html(_detail_html(901), sold_out=True)
    for at, html in ((19, _detail_html(901)), (20, sold)):
        run = repo.start_run(datetime(2026, 12, at, 9, 0, tzinfo=UTC))
        repo.record_page(run, "verify", url, save_page(tmp_path, run, 1, html))
        record_main_page(
            repo, run, 1, parse_detail(html), repo.search_price(1), "98101"
        )
    assert tuple(repo.search_price(1))[:3] == (901, False, True)
    before = _snapshot(tmp_path / "cruise.db", ("observations",))
    run_reparse(tmp_path, repo, say=lambda _: None)
    assert _snapshot(tmp_path / "cruise.db", ("observations",)) == before
    assert tuple(repo.search_price(1))[:3] == (901, False, True)


def test_reparse_redoes_a_relink_and_clears_the_upgrade_note(tmp_path, repo):
    june = {"region": 9, "start": date(2027, 6, 1), "end": date(2027, 6, 30)}
    url = f"{SITE}/ticker.cfm?sm=20276&tm=20276&r=9"
    renumbered = SAMPLE.replace("28271", "99001")
    for day, html in ((17, SAMPLE), (18, renumbered)):
        run_catalog(
            tmp_path,
            repo,
            FakeFetcher({url: Page(url, 200, html)}),
            now=datetime(2026, 12, day, 9, 0, tzinfo=UTC),
            member_zip=None,
            say=lambda _: None,
            **june,
        )
    before = repo.sailing_for_fastdeal(99001)
    assert before == repo.sailing_for_fastdeal(28271)
    repo._db.execute("INSERT INTO upgrade_notes VALUES ('reparse')")  # noqa: SLF001
    run_reparse(tmp_path, repo, say=lambda _: None)
    after = repo.sailing_for_fastdeal(99001)
    assert after == repo.sailing_for_fastdeal(28271)
    assert [s.fastdeal for s in repo.fastdeal_numbers(after)] == [28271, 99001]
    assert not repo.needs_reparse()


def test_reparse_keeps_every_deal_of_a_ship_date_port_and_length(tmp_path, repo):
    rows = re.findall(r"<tr.*?</tr>", SAMPLE, flags=re.S)
    twin = rows[2].replace("28271", "99002").replace("1,383", "2,500")
    page = SAMPLE.replace(rows[2], rows[2] + twin)
    run_look(
        tmp_path,
        repo,
        [ALASKA],
        FakeFetcher({URL: Page(URL, 200, page)}),
        now=datetime(2026, 12, 17, 9, 0, tzinfo=UTC),
        member_zip=None,
        say=lambda _: None,
    )
    count = repo._db.execute("SELECT COUNT(*) FROM sailings").fetchone()[0]  # noqa: SLF001
    assert count == 8
    run_reparse(tmp_path, repo, say=lambda _: None)
    assert repo._db.execute("SELECT COUNT(*) FROM sailings").fetchone()[0] == 8  # noqa: SLF001


def test_a_search_run_never_relinks_a_renumbered_sailing(tmp_path, repo):
    renumbered = SAMPLE.replace("28271", "99001")
    for day, html in ((17, SAMPLE), (18, renumbered)):
        run_look(
            tmp_path,
            repo,
            [ALASKA],
            FakeFetcher({URL: Page(URL, 200, html)}),
            now=datetime(2026, 12, day, 9, 0, tzinfo=UTC),
            member_zip=None,
            say=lambda _: None,
        )
    assert repo.sailing_for_fastdeal(99001) != repo.sailing_for_fastdeal(28271)
