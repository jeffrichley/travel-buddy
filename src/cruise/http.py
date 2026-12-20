"""Plain HTTP: the fetcher seam and its httpx implementation.

Everything that reads the site takes a `Fetcher`, so tests hand it a fake.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

import httpx

CHROME_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
SITE = "https://www.vacationstogo.com"


@dataclass(frozen=True)
class Page:
    """One fetched page.

    Attributes:
        url: The final URL, after redirects (a `login.cfm` here means logged out).
        status: The HTTP status of the final response.
        text: The response body.
    """

    url: str
    status: int
    text: str


class Fetcher(Protocol):
    """Fetches a page by URL."""

    def fetch(self, url: str) -> Page:
        """Fetch `url`, following redirects."""
        ...


class HttpxFetcher:
    """A `Fetcher` over httpx with a Chrome User-Agent and the session cookies."""

    def __init__(
        self,
        cookies: Mapping[str, str],
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Build the client.

        Args:
            cookies: Session cookies to send.
            transport: An httpx transport; tests pass a mock.
        """
        self._client = httpx.Client(
            headers={"User-Agent": CHROME_UA},
            cookies=dict(cookies),
            follow_redirects=True,
            timeout=30.0,
            transport=transport,
        )

    def fetch(self, url: str) -> Page:
        """Fetch `url`, following redirects.

        Args:
            url: Absolute URL.

        Returns:
            The final page.
        """
        response = self._client.get(url)
        return Page(
            url=str(response.url), status=response.status_code, text=response.text
        )
