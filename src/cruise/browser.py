"""The Playwright adapters: log in to the site with or without a visible window.

Not unit-tested (they need a browser and the live site); everything above them takes
the `LoginBrowser` protocol.
"""

from collections.abc import Callable

from playwright.sync_api import BrowserContext, Error, Page, sync_playwright

from cruise.http import CHROME_UA, SITE
from cruise.login import LoginError

LOGIN_URL = f"{SITE}/login.cfm"
_FORM_TIMEOUT_MS = 15_000
_SIGNED_IN_TIMEOUT_MS = 30_000
_EMAIL_FIELD = 'input[name="LogEmail"]'
_REJECTED_TITLE = "Request Rejected"  # the bot check's refusal page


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

        Raises:
            LoginError: The browser could not start, or the login did not finish.
        """
        email = self._email()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=False)
                try:
                    context = browser.new_context()
                    page = context.new_page()
                    if email:
                        _sign_in(page, email)
                    else:
                        page.goto(LOGIN_URL)
                        input("Log in in the browser window, then press Enter here... ")
                    return _jar(context)
                finally:
                    browser.close()
        except Error as error:
            raise LoginError(_reason(error)) from error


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
            LoginError: No member email is set, or anything stopped the login; the
                caller falls back to a window, so no failure may escape as another type.
        """
        email = self._email()
        if not email:
            raise LoginError("no member_email in config.toml")
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="chromium", headless=True)
                try:
                    context = browser.new_context(user_agent=CHROME_UA)
                    _sign_in(context.new_page(), email)
                    return _jar(context)
                finally:
                    browser.close()
        except LoginError:
            raise
        except Exception as error:
            message = _reason(error) if isinstance(error, Error) else repr(error)
            raise LoginError(message) from error


def _sign_in(page: Page, email: str) -> None:  # pragma: no cover - live site
    """Submit the email on the login page and wait until the site moves past it.

    `run_login` and the re-login then prove the cookies with a plain fetch.

    Raises:
        LoginError: The site sent no login form, or no site page after submitting.
    """
    page.goto(LOGIN_URL)
    try:
        page.wait_for_selector(_EMAIL_FIELD, timeout=_FORM_TIMEOUT_MS)
    except Error as error:
        raise LoginError("the site refused the browser (no login form)") from error
    page.fill(_EMAIL_FIELD, email)
    page.locator(_EMAIL_FIELD).press("Enter")
    try:
        page.wait_for_url(
            lambda url: "login.cfm" not in url, timeout=_SIGNED_IN_TIMEOUT_MS
        )
        page.wait_for_load_state("networkidle")
    except Error as error:
        raise LoginError("the login did not finish within 30 s") from error
    if page.title() == _REJECTED_TITLE:
        raise LoginError("the site refused the login")


def _jar(context: BrowserContext) -> dict[str, str]:  # pragma: no cover
    return {c["name"]: c["value"] for c in context.cookies()}


def _reason(error: Error) -> str:  # pragma: no cover
    return error.message.splitlines()[0]
