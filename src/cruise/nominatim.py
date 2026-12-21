"""Geocoding through OpenStreetMap Nominatim: settlements only, one request a second."""

import time
from collections.abc import Callable

import httpx

from cruise.ports import Place

URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "cruise-personal-researcher/0.1 (personal use)"


class NominatimGeocoder:
    """A `Geocoder` over the public Nominatim API, paced to its usage policy."""

    def __init__(
        self,
        transport: httpx.BaseTransport | None = None,
        interval: float = 1.0,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Set up the client.

        Args:
            transport: Swapped for a mock in tests.
            interval: Minimum seconds between requests.
            monotonic: A monotonic clock; tests inject a fake.
            sleep: Waits; tests inject a fake.
        """
        self._client = httpx.Client(
            transport=transport, headers={"User-Agent": USER_AGENT}, timeout=30
        )
        self._interval = interval
        self._monotonic = monotonic
        self._sleep = sleep
        self._last: float | None = None

    def geocode(self, query: str) -> Place | None:
        """The first settlement Nominatim finds for `query`, or None."""
        if self._last is not None:
            wait = self._interval - (self._monotonic() - self._last)
            if wait > 0:
                self._sleep(wait)
        self._last = self._monotonic()
        response = self._client.get(
            URL,
            params={
                "q": query,
                "format": "jsonv2",
                "limit": "1",
                "featuretype": "settlement",
                "addressdetails": "1",
                "accept-language": "en",
            },
        )
        response.raise_for_status()
        results = response.json()
        if not results:
            return None
        top = results[0]
        address = top.get("address") or {}
        country = address.get("country")
        region = address.get("state") or address.get("region")
        return Place(
            float(top["lat"]),
            float(top["lon"]),
            str(top["display_name"]),
            str(country) if country else None,
            str(region) if region else None,
        )
