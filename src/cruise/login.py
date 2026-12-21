"""`cruise login`: earn the session cookies in a browser, then prove them over HTTP."""

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from cruise.config import member_zip
from cruise.cookies import load_cookies, save_cookies
from cruise.http import SITE, Fetcher, Page
from cruise.store import config_path, cookies_path

TICKER_URL = f"{SITE}/ticker.cfm"
_CHALLENGE_MARKERS = ("/TSPD/", "TSPD_101")
_SITE_PAGE = "by VacationsToGo.com. All rights reserved."


def is_challenge(page: Page) -> bool:
    """Whether the page is the F5 JS challenge rather than site content.

    Every live page carries the TSPD script, so the marker alone proves nothing: a real
    site page (even an empty "no departures" ticker, which has no table) starts with the
    site's copyright comment. The real challenge (seen 2026-12-18) is a bare
    no-cache page of TSPD script without it.
    """
    return (
        any(m in page.text for m in _CHALLENGE_MARKERS) and _SITE_PAGE not in page.text
    )


class LoginBrowser(Protocol):
    """Opens a browser, lets the user log in, and returns the cookies it earned."""

    def login(self) -> dict[str, str]:
        """Block until the user has logged in; return cookie name to value."""
        ...


class LoginError(Exception):
    """A login without a window did not finish; the message says why."""


class HeadlessThenWindow:
    """Logs in without a window, and opens one only if that fails."""

    def __init__(
        self, quiet: LoginBrowser, shown: LoginBrowser, say: Callable[[str], None]
    ) -> None:
        """Build it.

        Args:
            quiet: Logs in with no window; raises `LoginError` when it can't.
            shown: Logs in in a visible window.
            say: Prints a line to the user.
        """
        self._quiet = quiet
        self._shown = shown
        self._say = say

    def login(self) -> dict[str, str]:
        """Log in quietly, or in a window if that fails.

        Returns:
            Cookie name to value.
        """
        try:
            return self._quiet.login()
        except LoginError as error:
            self._say(f"Can't log in without a window ({error}); opening one.")
            return self._shown.login()


def is_logged_in(page: Page) -> bool:
    """Whether a ticker fetch returned a real site page, not the login page or challenge.

    The bare ticker shows the search form (no deal table) even when logged in.
    """
    return "login.cfm" not in page.url and not is_challenge(page)


def run_login(
    store: Path,
    browser: LoginBrowser,
    make_fetcher: Callable[[dict[str, str]], Fetcher],
    say: Callable[[str], None],
) -> bool:
    """Log in through the browser, save the cookies, and prove them.

    Args:
        store: The store directory.
        browser: Opens the login window.
        make_fetcher: Builds the plain-HTTP fetcher from the cookies.
        say: Prints a line to the user.

    Returns:
        True when the saved cookies fetch a logged-in ticker page; False, saving
        nothing, when the login itself failed.
    """
    path = cookies_path(store)
    try:
        jar = browser.login()
    except LoginError as error:
        say(f"Login failed: {error}")
        return False
    save_cookies(path, jar)
    saved = load_cookies(path) or {}
    proved = is_logged_in(make_fetcher(saved).fetch(TICKER_URL))
    if proved:
        say("Logged in: cookies saved and a plain fetch of the ticker works.")
    else:
        say("Cookies saved, but a plain fetch of the ticker got the login page.")
    if member_zip(config_path(store)) is None:
        say(f"Reminder: set member_zip in {store / 'config.toml'}.")
    return proved
