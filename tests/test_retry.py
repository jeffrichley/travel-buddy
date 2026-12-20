import httpx
import pytest

from cruise.http import Page
from cruise.pacing import Meter
from cruise.retry import RetryingFetcher

URL = "https://example.test/ticker.cfm"
GOOD = Page(URL, 200, "ok")


class Flaky:
    """Fails with each queued error or page in turn, then answers GOOD."""

    def __init__(self, *failures: Exception | Page) -> None:
        self.failures = list(failures)
        self.calls = 0

    def fetch(self, url: str) -> Page:
        self.calls += 1
        if self.failures:
            failure = self.failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return failure
        return GOOD


def _retrying(inner: Flaky, waits: list[float]) -> RetryingFetcher:
    return RetryingFetcher(inner, backoff=(5.0, 15.0), sleep=waits.append)


def test_a_timeout_is_retried_after_a_backoff():
    waits: list[float] = []
    inner = Flaky(httpx.ReadTimeout("slow"))
    assert _retrying(inner, waits).fetch(URL) == GOOD
    assert inner.calls == 2
    assert waits == [5.0]


def test_a_server_error_is_retried():
    waits: list[float] = []
    inner = Flaky(Page(URL, 503, "busy"), Page(URL, 502, "bad gateway"))
    assert _retrying(inner, waits).fetch(URL) == GOOD
    assert waits == [5.0, 15.0]


def test_gives_up_after_the_last_backoff():
    waits: list[float] = []
    inner = Flaky(*(httpx.ConnectError("down") for _ in range(3)))
    with pytest.raises(httpx.ConnectError):
        _retrying(inner, waits).fetch(URL)
    assert inner.calls == 3


def test_a_good_page_is_not_retried():
    waits: list[float] = []
    inner = Flaky()
    assert _retrying(inner, waits).fetch(URL) == GOOD
    assert inner.calls == 1
    assert waits == []


def test_each_retry_is_reported_to_the_meter():
    meter = Meter()
    inner = Flaky(httpx.ReadTimeout("slow"), Page(URL, 503, "busy"))
    RetryingFetcher(inner, backoff=(1.0, 1.0), sleep=lambda _: None, meter=meter).fetch(
        URL
    )
    assert inner.calls == 3
    assert meter.extra == 2
