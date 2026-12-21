"""Re-login mid-run: when the session dies, log in again and retry the same fetch."""

from collections.abc import Callable
from pathlib import Path

from cruise.cookies import load_cookies, save_cookies
from cruise.http import Fetcher, Page
from cruise.login import LoginBrowser, LoginError, is_challenge
from cruise.look import LoggedOutError
from cruise.pacing import Meter
from cruise.store import cookies_path


def needs_login(page: Page) -> bool:
    """Whether the page means the session is dead: login redirect or JS challenge."""
    return "login.cfm" in page.url or is_challenge(page)


class ReloginFetcher:
    """A `Fetcher` that re-logs-in through the browser when the session dies.

    On a login redirect or JS challenge it opens the browser, saves the new cookies,
    rebuilds the inner fetcher and retries the same URL once. Callers see only the
    good page, so a run in progress keeps what it already fetched.
    """

    def __init__(  # noqa: PLR0913, PLR0917  (each is a separate seam)
        self,
        inner: Fetcher,
        store: Path,
        browser: LoginBrowser,
        make_fetcher: Callable[[dict[str, str]], Fetcher],
        say: Callable[[str], None],
        meter: Meter | None = None,
    ) -> None:
        """Wrap `inner`.

        Args:
            inner: The fetcher for the current session.
            store: The store directory (new cookies are saved there).
            browser: Opens the login window.
            make_fetcher: Builds a fetcher from fresh cookies.
            say: Prints a line to the user.
            meter: Told of the retry after a login, so the page cap counts it.
        """
        self._inner = inner
        self._store = store
        self._browser = browser
        self._make_fetcher = make_fetcher
        self._say = say
        self._meter = meter or Meter()

    def fetch(self, url: str) -> Page:
        """Fetch `url`, logging in again first if the session is dead.

        Args:
            url: Absolute URL.

        Returns:
            The page, from the new session if a login was needed.

        Raises:
            LoggedOutError: The login failed, or the page is still a login or challenge
                page after logging in.
        """
        page = self._inner.fetch(url)
        if not needs_login(page):
            return page
        self._say("Session expired: logging in again ...")
        path = cookies_path(self._store)
        try:
            jar = self._browser.login()
        except LoginError as error:
            raise LoggedOutError(f"Could not log in again: {error}") from error
        save_cookies(path, jar)
        self._inner = self._make_fetcher(load_cookies(path) or {})
        self._meter.extra += 1
        page = self._inner.fetch(url)
        if needs_login(page):
            raise LoggedOutError("Still logged out after logging in again.")
        self._say("Logged in again; resuming.")
        return page
