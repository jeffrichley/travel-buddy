import json

import pytest
import typer
from rich.console import Console

from cruise.cli import Deps, _paced_httpx
from cruise.cookies import COOKIE_NAMES
from cruise.http import SITE, Page
from cruise.pacing import Meter
from cruise.session import open_session
from helpers import FakeBrowser

URL = f"{SITE}/ticker.cfm?r=9"
OK = Page(URL, 200, "<table class='ticker deals'></table>")
LOGIN = Page(f"{SITE}/login.cfm", 200, "<form>Log in</form>")
FRESH = {name: f"new-{name}" for name in COOKIE_NAMES}


class Scripted:
    def __init__(self, *pages: Page) -> None:
        self.queue = list(pages)

    def fetch(self, url: str) -> Page:
        return self.queue.pop(0)


def _deps(tmp_path, *fetchers: Scripted) -> Deps:
    (tmp_path / "cookies.json").write_text(json.dumps({n: "v" for n in COOKIE_NAMES}))
    queue = list(fetchers)
    return Deps(tmp_path, FakeBrowser(FRESH), lambda _: queue.pop(0))


def test_a_page_cap_of_zero_stops_at_once_it_does_not_mean_unset(tmp_path, capsys):
    deps = _deps(tmp_path, Scripted(OK))
    with pytest.raises(typer.Exit), open_session(deps, Console(), max_pages=0) as s:
        s.fetcher.fetch(URL)
    assert "page cap 0 reached after 0 pages" in capsys.readouterr().out


def test_a_login_then_retry_counts_as_two_requests(tmp_path, capsys):
    deps = _deps(tmp_path, Scripted(LOGIN), Scripted(OK))
    with pytest.raises(typer.Exit), open_session(deps, Console(), max_pages=2) as s:
        s.fetcher.fetch(URL)  # the login page, then the retry: two requests
        s.fetcher.fetch(URL)
    assert "page cap 2 reached after 2 pages" in capsys.readouterr().out


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def test_the_factory_keeps_one_pace_across_rebuilt_fetchers(tmp_path, monkeypatch):
    class Plain:
        def __init__(self, cookies: dict[str, str]) -> None:
            pass

        def fetch(self, url: str) -> Page:
            return OK

    monkeypatch.setattr("cruise.cli.HttpxFetcher", Plain)
    (tmp_path / "config.toml").write_text("fetch_interval_seconds = 2\n")
    clock = _Clock()
    make = _paced_httpx(tmp_path, Meter(), monotonic=clock.monotonic, sleep=clock.sleep)
    make({}).fetch(URL)
    make(FRESH).fetch(URL)  # after a login: still paced from the first fetch
    assert clock.slept == [2.0]
