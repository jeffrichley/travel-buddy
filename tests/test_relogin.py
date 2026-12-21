from pathlib import Path

import pytest

from cruise.cookies import COOKIE_NAMES, load_cookies
from cruise.http import SITE, Fetcher, Page
from cruise.login import LoginError
from cruise.look import LoggedOutError
from cruise.pacing import Meter
from cruise.relogin import ReloginFetcher, needs_login
from helpers import FakeBrowser

URL = f"{SITE}/ticker.cfm?r=9"
OK = Page(URL, 200, "<table class='ticker deals'></table>")
LOGIN = Page(f"{SITE}/login.cfm", 200, "<form>Log in</form>")
CHALLENGE = Page(
    URL, 200, '<html><script src="/TSPD/08abc?type=9"></script>Please enable JS</html>'
)
FRESH = {name: f"new-{name}" for name in COOKIE_NAMES}


class Scripted:
    """Answers each fetch from a queue of pages."""

    def __init__(self, *pages: Page) -> None:
        self.queue = list(pages)
        self.requested: list[str] = []

    def fetch(self, url: str) -> Page:
        self.requested.append(url)
        return self.queue.pop(0)


def _relogin(tmp_path: Path, first: Fetcher, after: Fetcher, said: list[str]):
    browser = FakeBrowser(FRESH)
    built: list[dict[str, str]] = []

    def make_fetcher(cookies: dict[str, str]) -> Fetcher:
        built.append(cookies)
        return after

    fetcher = ReloginFetcher(first, tmp_path, browser, make_fetcher, said.append)
    return fetcher, browser, built


@pytest.mark.parametrize("bad", [LOGIN, CHALLENGE], ids=["login", "challenge"])
def test_bad_session_opens_browser_saves_cookies_and_retries_same_url(tmp_path, bad):
    said: list[str] = []
    first, after = Scripted(bad), Scripted(OK)
    fetcher, browser, built = _relogin(tmp_path, first, after, said)
    assert fetcher.fetch(URL) == OK
    assert browser.opened == 1
    assert after.requested == [URL]
    assert load_cookies(tmp_path / "cookies.json") == FRESH
    assert built == [FRESH]
    assert said


def test_later_fetches_use_the_new_session_without_another_login(tmp_path):
    first, after = Scripted(LOGIN), Scripted(OK, OK)
    fetcher, browser, _ = _relogin(tmp_path, first, after, [])
    fetcher.fetch(URL)
    fetcher.fetch(URL)
    assert first.requested == [URL]
    assert after.requested == [URL, URL]
    assert browser.opened == 1


def test_good_page_never_opens_the_browser(tmp_path):
    fetcher, browser, _ = _relogin(tmp_path, Scripted(OK), Scripted(), [])
    assert fetcher.fetch(URL) == OK
    assert browser.opened == 0


def test_still_bad_after_login_gives_up(tmp_path):
    fetcher, browser, _ = _relogin(tmp_path, Scripted(LOGIN), Scripted(LOGIN), [])
    with pytest.raises(LoggedOutError):
        fetcher.fetch(URL)
    assert browser.opened == 1


def test_needs_login_detects_login_and_challenge_only():
    assert needs_login(LOGIN)
    assert needs_login(CHALLENGE)
    assert not needs_login(OK)


def test_empty_ticker_page_is_not_a_challenge():
    # Every live page carries the F5 TSPD script; a "no departures" page has no table.
    sample = Path(__file__).parent / "samples" / "ticker-no-departures.html"
    assert not needs_login(Page(URL, 200, sample.read_text()))


def test_the_retry_after_a_login_is_reported_to_the_meter(tmp_path):
    meter = Meter()
    fetcher = ReloginFetcher(
        Scripted(LOGIN),
        tmp_path,
        FakeBrowser(FRESH),
        lambda _: Scripted(OK),
        lambda _: None,
        meter,
    )
    fetcher.fetch(URL)
    assert meter.extra == 1


def test_a_failed_login_mid_run_ends_the_run_as_logged_out(tmp_path):
    browser = FakeBrowser({}, LoginError("the site refused the browser"))
    fetcher = ReloginFetcher(
        Scripted(LOGIN), tmp_path, browser, lambda _c: Scripted(), lambda _s: None
    )
    with pytest.raises(LoggedOutError, match="the site refused the browser"):
        fetcher.fetch(URL)
    assert not (tmp_path / "cookies.json").exists()
