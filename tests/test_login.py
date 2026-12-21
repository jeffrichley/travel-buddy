import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner

from cruise.cli import Deps, app
from cruise.cookies import COOKIE_NAMES
from cruise.http import SITE, Fetcher, Page
from cruise.login import HeadlessThenWindow, LoginError
from helpers import FakeBrowser, FakeFetcher

TICKER_URL = f"{SITE}/ticker.cfm"
ROWS = '<table class="ticker deals"><tr><td class="fd">1</td></tr></table>'
JAR = {name: f"{name}-value" for name in COOKIE_NAMES}


def _deps(
    home: Path, pages: dict[str, Page], seen: list[dict[str, str]] | None = None
) -> tuple[Deps, FakeBrowser, FakeFetcher]:
    browser = FakeBrowser(JAR | {"_ga": "noise"})
    fetcher = FakeFetcher(pages)

    def make_fetcher(cookies: dict[str, str]) -> Fetcher:
        if seen is not None:
            seen.append(cookies)
        return fetcher

    return Deps(home, browser, make_fetcher), browser, fetcher


@pytest.fixture
def logged_in_pages() -> dict[str, Page]:
    return {TICKER_URL: Page(TICKER_URL, 200, ROWS)}


def test_help_lists_the_login_command(cli: CliRunner) -> None:
    result = cli.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "login" in result.output


def test_login_saves_the_cookies_mode_600_in_the_store_dir(
    cli: CliRunner, tmp_path: Path, logged_in_pages: dict[str, Page]
) -> None:
    deps, browser, _ = _deps(tmp_path, logged_in_pages)
    result = cli.invoke(app, ["login"], obj=deps)
    assert result.exit_code == 0
    assert browser.opened == 1
    saved = tmp_path / "cookies.json"
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    assert set(saved.read_text().split('"')) >= set(COOKIE_NAMES)
    assert "_ga" not in saved.read_text()


def test_login_proves_the_session_with_a_ticker_fetch_using_the_saved_cookies(
    cli: CliRunner, tmp_path: Path, logged_in_pages: dict[str, Page]
) -> None:
    seen: list[dict[str, str]] = []
    deps, _, fetcher = _deps(tmp_path, logged_in_pages, seen)
    result = cli.invoke(app, ["login"], obj=deps)
    assert result.exit_code == 0
    assert fetcher.requested == [TICKER_URL]
    assert seen == [JAR]


def test_login_fails_when_the_ticker_fetch_lands_on_the_login_page(
    cli: CliRunner, tmp_path: Path
) -> None:
    login_url = f"{SITE}/login.cfm"
    pages = {TICKER_URL: Page(login_url, 200, "<form>log in</form>")}
    deps, _, _ = _deps(tmp_path, pages)
    result = cli.invoke(app, ["login"], obj=deps)
    assert result.exit_code == 1


def test_login_counts_the_bare_ticker_search_form_as_logged_in(
    cli: CliRunner, tmp_path: Path
) -> None:
    # The bare ticker shows the search form, no deal table, even when logged in.
    form = (Path(__file__).parent / "samples" / "ticker-no-departures.html").read_text()
    deps, _, _ = _deps(tmp_path, {TICKER_URL: Page(TICKER_URL, 200, form)})
    result = cli.invoke(app, ["login"], obj=deps)
    assert result.exit_code == 0


def test_login_fails_on_the_js_challenge(cli: CliRunner, tmp_path: Path) -> None:
    page = Page(TICKER_URL, 200, '<html><script src="/TSPD/08abc"></script></html>')
    deps, _, _ = _deps(tmp_path, {TICKER_URL: page})
    result = cli.invoke(app, ["login"], obj=deps)
    assert result.exit_code == 1


def test_login_reminds_when_config_has_no_member_zip(
    cli: CliRunner, tmp_path: Path, logged_in_pages: dict[str, Page]
) -> None:
    deps, _, _ = _deps(tmp_path, logged_in_pages)
    result = cli.invoke(app, ["login"], obj=deps)
    assert "member_zip" in result.output


def test_login_is_quiet_about_the_zip_once_config_has_one(
    cli: CliRunner, tmp_path: Path, logged_in_pages: dict[str, Page]
) -> None:
    (tmp_path / "config.toml").write_text('member_zip = "80202"\n')
    deps, _, _ = _deps(tmp_path, logged_in_pages)
    result = cli.invoke(app, ["login"], obj=deps)
    assert result.exit_code == 0
    assert "member_zip" not in result.output


REFUSED = LoginError("the site refused the browser")


def test_headless_login_is_used_when_it_works() -> None:
    quiet, shown, said = FakeBrowser(JAR), FakeBrowser({}), []
    assert HeadlessThenWindow(quiet, shown, said.append).login() == JAR
    assert (quiet.opened, shown.opened, said) == (1, 0, [])


def test_a_refused_headless_login_falls_back_to_the_window_and_says_why() -> None:
    quiet, shown, said = FakeBrowser({}, REFUSED), FakeBrowser(JAR), []
    assert HeadlessThenWindow(quiet, shown, said.append).login() == JAR
    assert (quiet.opened, shown.opened) == (1, 1)
    assert len(said) == 1
    assert str(REFUSED) in said[0]


def test_login_show_opens_the_window(
    cli: CliRunner, tmp_path: Path, logged_in_pages: dict[str, Page]
) -> None:
    quiet, shown = FakeBrowser(JAR), FakeBrowser(JAR)
    deps = Deps(
        tmp_path, quiet, lambda _c: FakeFetcher(logged_in_pages), shown_browser=shown
    )
    assert cli.invoke(app, ["login", "--show"], obj=deps).exit_code == 0
    assert (quiet.opened, shown.opened) == (0, 1)


def test_login_without_show_uses_the_headless_browser(
    cli: CliRunner, tmp_path: Path, logged_in_pages: dict[str, Page]
) -> None:
    quiet, shown = FakeBrowser(JAR), FakeBrowser(JAR)
    deps = Deps(
        tmp_path, quiet, lambda _c: FakeFetcher(logged_in_pages), shown_browser=shown
    )
    assert cli.invoke(app, ["login"], obj=deps).exit_code == 0
    assert (quiet.opened, shown.opened) == (1, 0)


def test_a_failed_login_exits_1_with_the_reason_and_saves_nothing(
    cli: CliRunner, tmp_path: Path, logged_in_pages: dict[str, Page]
) -> None:
    deps = Deps(
        tmp_path, FakeBrowser({}, REFUSED), lambda _c: FakeFetcher(logged_in_pages)
    )
    result = cli.invoke(app, ["login"], obj=deps)
    assert result.exit_code == 1
    assert str(REFUSED) in result.output
    assert not (tmp_path / "cookies.json").exists()
