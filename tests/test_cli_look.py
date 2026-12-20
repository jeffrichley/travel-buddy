import json
import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import httpx

from cruise.cli import Deps, app
from cruise.cookies import COOKIE_NAMES
from cruise.http import SITE, Fetcher, Page
from cruise.notify import NotifyError
from cruise.ports import Place
from helpers import FakeBrowser, FakeFetcher, page_html, row_html

SAMPLE = (
    Path(__file__).parent / "samples" / "ticker-alaska-jun2027-balcony.html"
).read_text()
URL = f"{SITE}/ticker.cfm?sm=20276&tm=20276&r=9"
QUERIES = '[search.alaska-june]\nfrom = "2027-06"\nto = "2027-06"\nregion = 9\n'


def _setup(home: Path, pages: dict[str, Page], cookies: bool = True):
    if cookies:
        (home / "cookies.json").write_text(json.dumps({n: "v" for n in COOKIE_NAMES}))
    fetcher = FakeFetcher(pages)
    seen: list[dict[str, str]] = []

    def make_fetcher(jar: dict[str, str]) -> Fetcher:
        seen.append(jar)
        return fetcher

    deps = Deps(
        home,
        FakeBrowser({}),
        make_fetcher,
        clock=lambda: datetime(2026, 12, 18, 9, 0, tzinfo=UTC),
    )
    return deps, fetcher, seen


def test_look_prints_the_searchs_sailings_cheapest_first(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, fetcher, seen = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    result = cli.invoke(app, ["look"], obj=deps)
    assert result.exit_code == 0, result.output
    assert fetcher.requested == [URL]
    assert seen[0]["CFID"] == "v"
    assert result.output.index("$1,383") < result.output.index("$7,599")
    assert "Carnival Legend" in result.output
    assert (tmp_path / "cruise.db").exists()


def test_look_without_cookies_says_to_log_in(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, fetcher, _ = _setup(tmp_path, {}, cookies=False)
    result = cli.invoke(app, ["look"], obj=deps)
    assert result.exit_code == 1
    assert "cruise login" in result.output
    assert fetcher.requested == []


def test_look_without_searches_exits_cleanly(cli, tmp_path):
    deps, fetcher, _ = _setup(tmp_path, {})
    result = cli.invoke(app, ["look"], obj=deps)
    assert result.exit_code == 0
    assert "queries.toml" in result.output
    assert fetcher.requested == []


def test_look_with_names_runs_only_those(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES + "[search.other]\n")
    deps, fetcher, _ = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    result = cli.invoke(app, ["look", "alaska-june"], obj=deps)
    assert result.exit_code == 0
    assert fetcher.requested == [URL]


def test_look_with_an_unknown_name_fails(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, fetcher, _ = _setup(tmp_path, {})
    result = cli.invoke(app, ["look", "nope"], obj=deps)
    assert result.exit_code == 1
    assert "nope" in result.output
    assert fetcher.requested == []


def test_look_reports_a_logged_out_session(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, _, _ = _setup(tmp_path, {URL: Page(f"{SITE}/login.cfm", 200, "x")})
    deps = Deps(
        tmp_path,
        FakeBrowser({n: "fresh" for n in COOKIE_NAMES}),
        deps.make_fetcher,
        clock=deps.clock,
    )
    result = cli.invoke(app, ["look"], obj=deps)
    assert result.exit_code == 1
    assert "Still logged out" in result.output


def test_look_reports_a_bad_queries_file(cli, tmp_path):
    (tmp_path / "queries.toml").write_text("[search.a]\nbogus = 1\n")
    deps, _, _ = _setup(tmp_path, {})
    result = cli.invoke(app, ["look"], obj=deps)
    assert result.exit_code == 1
    assert "search.a" in result.output


def _opened_deps(deps: Deps, opened: list[Path]) -> Deps:
    return replace(deps, open_report=opened.append)


def test_look_rebuilds_and_opens_the_report(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, _, _ = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    opened: list[Path] = []
    result = cli.invoke(app, ["look"], obj=_opened_deps(deps, opened))
    assert result.exit_code == 0, result.output
    assert opened == [tmp_path / "report.html"]
    assert 'id="search-alaska-june"' in (tmp_path / "report.html").read_text()


def test_look_no_open_builds_but_does_not_open(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, _, _ = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    opened: list[Path] = []
    result = cli.invoke(app, ["look", "--no-open"], obj=_opened_deps(deps, opened))
    assert result.exit_code == 0, result.output
    assert opened == []
    assert (tmp_path / "report.html").exists()


def test_report_builds_from_the_store_without_fetching(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, fetcher, _ = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    opened: list[Path] = []
    deps = _opened_deps(deps, opened)
    cli.invoke(app, ["look", "--no-open"], obj=deps)
    (tmp_path / "report.html").unlink()
    fetcher.requested.clear()
    result = cli.invoke(app, ["report"], obj=deps)
    assert result.exit_code == 0, result.output
    assert fetcher.requested == []
    assert opened == []
    assert "$1,383" in (tmp_path / "report.html").read_text()
    assert "Report:" in result.output


def test_report_open_opens_it(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, _, _ = _setup(tmp_path, {})
    opened: list[Path] = []
    result = cli.invoke(app, ["report", "--open"], obj=_opened_deps(deps, opened))
    assert result.exit_code == 0, result.output
    assert opened == [tmp_path / "report.html"]


def test_check_reports_every_bad_entry_and_exits_nonzero(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(
        '[search.ok]\n[search.bad]\nbogus = 1\n[search.worse]\ncabin = "x"\n'
    )
    deps, _, _ = _setup(tmp_path, {})
    result = cli.invoke(app, ["check"], obj=deps)
    assert result.exit_code == 1
    assert "search.bad: unknown field bogus" in result.output
    assert "search.worse:" in result.output


def test_check_passes_a_good_file(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, _, _ = _setup(tmp_path, {})
    result = cli.invoke(app, ["check"], obj=deps)
    assert result.exit_code == 0, result.output


class _Geo:
    def __init__(self):
        self.asked = []

    def geocode(self, query):
        self.asked.append(query)
        return Place(1.0, 2.0, query, "Nowhere")


def test_look_geocodes_new_ports_into_the_file_and_lists_them_to_check(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, _, _ = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    ports_file = tmp_path / "ports.toml"
    ports_file.write_text("")
    geo = _Geo()
    deps = replace(deps, ports_path=ports_file, geocoder=geo)
    result = cli.invoke(app, ["look"], obj=deps)
    assert result.exit_code == 0, result.output
    assert geo.asked
    # The terminal gets the count only; each Port is listed at the top of the report.
    assert "Ports to check in ports.toml" in result.output
    assert "(unchecked)" not in result.output
    assert "[ports." in ports_file.read_text()
    again = cli.invoke(app, ["look"], obj=deps)
    assert again.exit_code == 0
    assert len(geo.asked) == len(set(geo.asked))


def test_look_with_every_port_checked_prints_no_ports_section(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, _, _ = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    ports_file = tmp_path / "ports.toml"
    ports_file.write_text("")
    first = cli.invoke(
        app, ["look"], obj=replace(deps, ports_path=ports_file, geocoder=_Geo())
    )
    assert first.exit_code == 0
    ports_file.write_text(
        ports_file.read_text().replace("checked = false", "checked = true")
    )
    result = cli.invoke(app, ["look"], obj=replace(deps, ports_path=ports_file))
    assert "Ports to check" not in result.output


def test_look_survives_a_broken_ports_file(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, _, _ = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    ports_file = tmp_path / "ports.toml"
    ports_file.write_text('[ports.1]\nname = "x"\nalias_of = 9\n')
    result = cli.invoke(app, ["look"], obj=replace(deps, ports_path=ports_file))
    assert result.exit_code == 0
    assert "ports.toml:" in result.output


def test_a_geocoder_outage_does_not_fail_look(cli, tmp_path):
    class Down:
        def geocode(self, query):
            raise httpx.ConnectError("offline")

    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, _, _ = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    ports_file = tmp_path / "ports.toml"
    deps = replace(deps, ports_path=ports_file, geocoder=Down())
    result = cli.invoke(app, ["look"], obj=deps)
    assert result.exit_code == 0
    assert "Geocoding stopped" in result.output


def test_reparse_command_rebuilds_without_fetching(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, fetcher, _ = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    assert cli.invoke(app, ["look"], obj=deps).exit_code == 0
    result = cli.invoke(app, ["reparse"], obj=deps)
    assert result.exit_code == 0, result.output
    assert "1 page" in result.output
    assert fetcher.requested == [URL]


def test_a_sold_out_sailing_a_watch_knew_is_not_new_again_even_after_reparse(
    cli, tmp_path
):
    (tmp_path / "queries.toml").write_text(
        '[watch.w]\nfrom = "2027-06"\nto = "2027-06"\nregion = 9\n'
        "[watch.w.conditions]\nnew_sailing = true\nsold_out_to_available = true\n"
    )
    html = page_html(
        row_html(1, date(2027, 6, 4), 7, 8, 8, 900),
        row_html(2, date(2027, 6, 5), 7, 8, 8, 800, "Sold Out"),
    )
    deps, _, _ = _setup(tmp_path, {URL: Page(URL, 200, html)})
    for command in ("look", "look", "reparse", "look"):
        result = cli.invoke(app, [command], obj=deps)
        assert result.exit_code == 0, result.output
        assert "new Sailing" not in result.output, command


def test_reparse_keeps_the_sold_out_hits_of_a_watch(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(
        '[watch.w]\nfrom = "2027-06"\nto = "2027-06"\nregion = 9\n'
        "[watch.w.conditions]\nsold_out_to_available = true\n"
    )
    html = page_html(row_html(2, date(2027, 6, 5), 7, 8, 8, 800, "Sold Out"))
    deps, _, _ = _setup(tmp_path, {URL: Page(URL, 200, html)})

    def hits() -> list[tuple[object, ...]]:
        db = sqlite3.connect(tmp_path / "cruise.db")
        try:
            return db.execute(
                "SELECT search_name, sold_out FROM search_hits"
            ).fetchall()
        finally:
            db.close()

    assert cli.invoke(app, ["look"], obj=deps).exit_code == 0
    assert hits() == [("w", 1)]
    assert cli.invoke(app, ["reparse"], obj=deps).exit_code == 0
    assert hits() == [("w", 1)]


def test_reparse_refuses_a_broken_queries_file_and_leaves_the_store(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, _, _ = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    assert cli.invoke(app, ["look"], obj=deps).exit_code == 0
    before = (tmp_path / "cruise.db").read_bytes()
    (tmp_path / "queries.toml").write_text("[search.alaska-june]\nregion = 'x'\n")
    result = cli.invoke(app, ["reparse"], obj=deps)
    assert result.exit_code == 1
    assert "queries.toml:" in result.output
    assert (tmp_path / "cruise.db").read_bytes() == before


def test_look_logs_in_again_mid_run_and_keeps_the_pages_it_had(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(
        QUERIES + '[search.alaska-july]\nfrom = "2027-07"\nto = "2027-07"\nregion = 9\n'
    )
    url2 = f"{SITE}/ticker.cfm?sm=20277&tm=20277&r=9"
    deps, _, _ = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    after = FakeFetcher({url2: Page(url2, 200, SAMPLE)})
    browser = FakeBrowser({n: "fresh" for n in COOKIE_NAMES})
    first = FakeFetcher(
        {URL: Page(URL, 200, SAMPLE), url2: Page(f"{SITE}/login.cfm", 200, "login")}
    )
    deps = Deps(
        tmp_path,
        browser,
        lambda jar: after if jar["CFID"] == "fresh" else first,
        clock=deps.clock,
    )
    result = cli.invoke(app, ["look"], obj=deps)
    assert result.exit_code == 0, result.output
    assert browser.opened == 1
    assert first.requested == [URL, url2]
    assert after.requested == [url2]
    assert result.output.count("Carnival Legend") >= 2
    assert json.loads((tmp_path / "cookies.json").read_text())["CFID"] == "fresh"


def test_report_lists_unchecked_ports_at_the_top(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    ports = tmp_path / "ports.toml"
    ports.write_text('[ports.8]\nname = "Seward, AK"\n')
    deps, _, _ = _setup(tmp_path, {})
    result = cli.invoke(app, ["report"], obj=replace(deps, ports_path=ports))
    assert result.exit_code == 0, result.output
    assert "Seward, AK" in (tmp_path / "report.html").read_text()


def test_check_validates_ports_toml_too(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    ports_file = tmp_path / "ports.toml"
    ports_file.write_text('[ports.1]\nname = "x"\nalias_of = 9\n')
    deps, _, _ = _setup(tmp_path, {})
    result = cli.invoke(app, ["check"], obj=replace(deps, ports_path=ports_file))
    assert result.exit_code == 1
    assert "ports.toml:" in result.output
    ports_file.write_text("")
    ok = cli.invoke(app, ["check"], obj=replace(deps, ports_path=ports_file))
    assert ok.exit_code == 0, ok.output


WATCH = (
    '[watch.cheap]\nfrom = "2027-06"\nto = "2027-06"\nregion = 9\n'
    "[watch.cheap.conditions]\nprice_at_most = 1400\n"
)


def test_look_prints_the_fired_table_then_lists_still_firing_quietly(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(WATCH)
    deps, _, _ = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    first = cli.invoke(app, ["look", "--no-open"], obj=deps)
    assert first.exit_code == 0, first.output
    assert "Fired this run: 1" in first.output
    assert "price ≤ $1,400" in first.output
    assert "$1,383" in first.output
    assert "Still firing" not in first.output
    second = cli.invoke(app, ["look", "--no-open"], obj=deps)
    assert "Fired this run: 0" in second.output
    assert "Still firing:" in second.output


def test_look_by_watch_name_and_check_validates_watches(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(WATCH + "[watch.bad]\n")
    deps, _, _ = _setup(tmp_path, {URL: Page(URL, 200, SAMPLE)})
    result = cli.invoke(app, ["check"], obj=deps)
    assert result.exit_code == 1
    assert "watch.bad: needs a conditions table" in result.output
    (tmp_path / "queries.toml").write_text(WATCH)
    assert cli.invoke(app, ["check"], obj=deps).exit_code == 0
    assert cli.invoke(app, ["look", "cheap", "--no-open"], obj=deps).exit_code == 0


def test_look_stops_cleanly_when_the_site_stops_answering(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(QUERIES)
    deps, _, _ = _setup(
        tmp_path, {}
    )  # the fake raises KeyError: swap in a refusing one

    class Refusing:
        def fetch(self, url: str) -> Page:
            raise httpx.ConnectError("reset")

    deps = replace(deps, make_fetcher=lambda _: Refusing())
    result = cli.invoke(app, ["look"], obj=deps)
    assert result.exit_code == 1
    assert (
        "site stopped answering after 1 pages; what was fetched is kept"
        in result.output
    )
    assert "Traceback" not in result.output


def test_check_rejects_bad_politeness_settings(cli, tmp_path):
    (tmp_path / "config.toml").write_text("fetch_interval_seconds = 0\n")
    deps, _, _ = _setup(tmp_path, {})
    result = cli.invoke(app, ["check"], obj=deps)
    assert result.exit_code == 1
    assert "fetch_interval_seconds must be a positive number" in result.output


_NOTIFY_WATCH = (
    '[watch.w]\nfrom = "2027-06"\nto = "2027-06"\nregion = 9\n'
    "[watch.w.conditions]\nprice_at_most = 1400\n"
)


def _look_notifying(cli, home: Path, *args: str, fails: bool = False):
    (home / "queries.toml").write_text(_NOTIFY_WATCH)
    deps, _, _ = _setup(home, {URL: Page(URL, 200, SAMPLE)})
    shown: list[tuple[str, Path]] = []

    def show(title: str, _text: str, opens: Path) -> None:
        if fails:
            raise NotifyError("no notifier")
        shown.append((title, opens))

    look = ["look", "--no-open", *args]
    return cli.invoke(app, look, obj=replace(deps, notify=show)), shown


def test_look_notify_tells_once_when_a_watch_fires_then_stays_quiet(cli, tmp_path):
    result, shown = _look_notifying(cli, tmp_path, "--notify")
    assert result.exit_code == 0, result.output
    ((title, opens),) = shown
    assert "new price alert" in title
    assert opens == tmp_path / "report.html"
    _, again = _look_notifying(cli, tmp_path, "--notify")  # still firing is not new
    assert again == []


def test_look_without_notify_never_notifies(cli, tmp_path):
    _, shown = _look_notifying(cli, tmp_path)
    assert shown == []


def test_a_failed_notification_is_reported_after_the_report_is_built(cli, tmp_path):
    result, _ = _look_notifying(cli, tmp_path, "--notify", fails=True)
    assert result.exit_code == 1
    assert "no notifier" in result.output
    assert (tmp_path / "report.html").exists()
