"""The Playwright adapters: log in to the site with or without a visible window.

Not unit-tested (they need a browser and the live site); everything above them takes
the `LoginBrowser` protocol.
"""

from collections.abc import Callable

from playwright.sync_api import Browser, Error, Playwright, sync_playwright

from cruise.http import CHROME_UA, SITE
from cruise.login import LoginError

LOGIN_URL = f"{SITE}/login.cfm"
_SIGNED_IN_TIMEOUT_MS = 30_000
_EMAIL_FIELD = 'input[name="LogEmail"]'


class PlaywrightBrowser:  # pragma: no cover - needs a display and a browser
    """Opens a Chromium window on the login page and returns the session cookies.

    The member login is an email only: with `member_email` in `config.toml` the
    browser fills it in and submits; without it you log in and press Enter.
    """

    def __init__(self, email: Callable[[], str | None] = lambda: None) -> None:
        """Build the adapter.

        Args:
            email: Reads the member email at login time (None: log in by hand).
        """
        self._email = email

    def login(self) -> dict[str, str]:
        """Log in, then read the cookies.

        Returns:
            Cookie name to value, every cookie the browser holds; the saver keeps the six.
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=False)
            email = self._email()
            if email:
                return _sign_in(browser, email)
            page = browser.new_context().new_page()
            page.goto(LOGIN_URL)
            input("Log in in the browser window, then press Enter here... ")
            jar = {c["name"]: c["value"] for c in page.context.cookies()}
            browser.close()
        return jar


class HeadlessBrowser:  # pragma: no cover - needs a browser and the live site
    """Logs in with no window, as the visible browser does, or raises `LoginError`.

    The site's bot check refuses a browser that calls itself HeadlessChrome, so the
    session presents the same Chrome User-Agent as the plain-HTTP fetcher.
    """

    def __init__(self, email: Callable[[], str | None]) -> None:
        """Build the adapter.

        Args:
            email: Reads the member email at login time.
        """
        self._email = email

    def login(self) -> dict[str, str]:
        """Log in, then read the cookies.

        Returns:
            Cookie name to value, every cookie the browser holds.

        Raises:
            LoginError: No member email is set, or the login did not finish.
        """
        email = self._email()
        if not email:
            raise LoginError("no member_email in config.toml")
        with sync_playwright() as playwright:
            return _sign_in(_headless(playwright), email, user_agent=CHROME_UA)


def _headless(playwright: Playwright) -> Browser:  # pragma: no cover
    try:
        return playwright.chromium.launch(channel="chromium", headless=True)
    except Error as error:
        raise LoginError(
            f"no headless browser: {error.message.splitlines()[0]}"
        ) from error


def _sign_in(  # pragma: no cover - needs a browser and the live site
    browser: Browser, email: str, user_agent: str | None = None
) -> dict[str, str]:
    """Submit the email on the login page and return the cookies once signed in."""
    context = browser.new_context(user_agent=user_agent)
    page = context.new_page()
    try:
        page.goto(LOGIN_URL)
        if page.locator(_EMAIL_FIELD).count() == 0:
            raise LoginError("the site refused the browser")
        page.fill(_EMAIL_FIELD, email)
        page.locator(_EMAIL_FIELD).press("Enter")
        page.wait_for_url(
            lambda url: "login.cfm" not in url, timeout=_SIGNED_IN_TIMEOUT_MS
        )
        page.wait_for_load_state("networkidle")
    except Error as error:
        raise LoginError(error.message.splitlines()[0]) from error
    finally:
        jar = {c["name"]: c["value"] for c in context.cookies()}
        browser.close()
    return jar
