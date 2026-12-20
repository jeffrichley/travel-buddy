"""Ride out a slow or flaky site: retry network errors and server errors."""

import time
from collections.abc import Callable, Sequence

import httpx

from cruise.http import Fetcher, Page
from cruise.pacing import Meter

_SERVER_ERROR = 500


class RetryingFetcher:
    """A `Fetcher` that retries timeouts, dropped connections and 5xx answers.

    One slow answer used to end a long `journey find` (seen 2026-12-18, page 340).
    """

    def __init__(
        self,
        inner: Fetcher,
        backoff: Sequence[float] = (5.0, 15.0, 45.0),
        sleep: Callable[[float], None] = time.sleep,
        meter: Meter | None = None,
    ) -> None:
        """Wrap `inner`.

        Args:
            inner: The fetcher that does the work.
            backoff: Seconds to wait before each retry; its length is the retry count.
            sleep: Waits; tests inject a fake.
            meter: Told of each request after the first, so the page cap counts them.
        """
        self._inner = inner
        self._backoff = tuple(backoff)
        self._sleep = sleep
        self._meter = meter or Meter()

    def fetch(self, url: str) -> Page:
        """Fetch `url`, retrying transient failures; the last one is raised or returned."""
        for wait in self._backoff:
            try:
                page = self._inner.fetch(url)
            except httpx.TransportError:
                self._retry(wait)
                continue
            if page.status < _SERVER_ERROR:
                return page
            self._retry(wait)
        return self._inner.fetch(url)

    def _retry(self, wait: float) -> None:
        self._sleep(wait)
        self._meter.extra += 1
