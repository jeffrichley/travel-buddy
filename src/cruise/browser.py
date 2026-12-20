"""The Playwright adapter: a real browser window that logs in to the site.

Not unit-tested (it needs a display and a browser); everything above it takes the
`LoginBrowser` protocol.
"""

from collections.abc import Callable

from playwright.sync_api import sync_playwright

from cruise.http import SITE

LOGIN_URL = f"{SITE}/login.cfm"
_SIGNED_IN_TIMEOUT_MS = 30_000


class PlaywrightBrowser:  # pragma: no cover - needs a display and a browser
    """Opens Chromium on the login page and returns the session cookies.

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
            context = browser.new_context()
            page = context.new_page()
            page.goto(LOGIN_URL)
            email = self._email()
            if email:
                page.fill('input[name="LogEmail"]', email)
                page.locator('input[name="LogEmail"]').press("Enter")
                page.wait_for_url(
                    lambda url: "login.cfm" not in url, timeout=_SIGNED_IN_TIMEOUT_MS
                )
                page.wait_for_load_state("networkidle")
            else:
                input("Log in in the browser window, then press Enter here... ")
            jar = {c["name"]: c["value"] for c in context.cookies()}
            browser.close()
        return jar
