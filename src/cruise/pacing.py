"""Politeness: space fetches out, pause now and then, and stop at a page cap."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from cruise.config import Politeness
from cruise.http import Fetcher, Page


@dataclass
class PaceState:
    """When the last fetch started and how many there were.

    One of these lives for a whole run, so a fetcher rebuilt mid-run (a new login)
    keeps the interval and the pause count going.
    """

    last: float | None = None
    count: int = 0


@dataclass
class Meter:
    """Requests sent beyond the one a caller asked for: retries and the post-login retry."""

    extra: int = 0


class PacedFetcher:
    """A `Fetcher` that spaces its calls out and pauses now and then."""

    def __init__(
        self,
        inner: Fetcher,
        gentle: Politeness | None = None,
        state: PaceState | None = None,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Wrap `inner`.

        Args:
            inner: The fetcher that does the work.
            gentle: The pacing settings (interval, pause every N fetches, pause length).
            state: Where the pace so far is kept; share one across rebuilt fetchers.
            monotonic: A monotonic clock; tests inject a fake.
            sleep: Waits; tests inject a fake.
        """
        self._inner = inner
        self._gentle = gentle or Politeness()
        self._state = state or PaceState()
        self._monotonic = monotonic
        self._sleep = sleep

    def fetch(self, url: str) -> Page:
        """Wait out the interval if needed, then fetch `url`."""
        gentle, state = self._gentle, self._state
        if state.count and state.count % gentle.pause_every == 0:
            self._sleep(gentle.pause_seconds)
        elif state.last is not None:
            wait = gentle.interval - (self._monotonic() - state.last)
            if wait > 0:
                self._sleep(wait)
        state.last = self._monotonic()
        state.count += 1
        return self._inner.fetch(url)


class StopFetching(Exception):  # noqa: N818  (a stop, not a failure)
    """The run must end now; what was fetched so far is kept."""


class CappedFetcher:
    """A `Fetcher` that refuses to fetch past `max_pages` requests.

    It counts requests sent to the site: every call it passes on (one that raises counts
    too), plus the retries the `Meter` saw.
    """

    def __init__(
        self, inner: Fetcher, max_pages: int, meter: Meter | None = None
    ) -> None:
        """Wrap `inner`.

        Args:
            inner: The fetcher that does the work.
            max_pages: Requests allowed before the run stops.
            meter: Counts the retries made below `inner`; None when there are none.
        """
        self._inner = inner
        self._max_pages = max_pages
        self._meter = meter or Meter()
        self._base = self._meter.extra
        self._calls = 0

    @property
    def count(self) -> int:
        """Requests sent so far, retries included."""
        return self._calls + self._meter.extra - self._base

    def fetch(self, url: str) -> Page:
        """Fetch `url`, or stop the run when the cap is already used up.

        Raises:
            StopFetching: `max_pages` requests were already sent.
        """
        if self.count >= self._max_pages:
            raise StopFetching(f"page cap {self._max_pages} reached")
        self._calls += 1
        return self._inner.fetch(url)
