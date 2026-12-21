import httpx

from cruise.nominatim import USER_AGENT, NominatimGeocoder


def test_it_asks_for_a_settlement_and_returns_its_coordinates():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json=[{"lat": "60.1", "lon": "-149.4", "display_name": "Seward"}]
        )

    geo = NominatimGeocoder(httpx.MockTransport(handler), sleep=lambda _: None)
    place = geo.geocode("Seward, AK")
    assert (place.lat, place.lon, place.label) == (60.1, -149.4, "Seward")
    params = seen[0].url.params
    assert params["q"] == "Seward, AK"
    assert params["featuretype"] == "settlement"
    assert params["limit"] == "1"
    assert seen[0].headers["User-Agent"] == USER_AGENT


def test_no_result_is_none():
    geo = NominatimGeocoder(
        httpx.MockTransport(lambda r: httpx.Response(200, json=[])),
        sleep=lambda _: None,
    )
    assert geo.geocode("Atlantis") is None


def test_requests_are_a_second_apart():
    clock = [0.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        clock[0] += seconds

    geo = NominatimGeocoder(
        httpx.MockTransport(lambda r: httpx.Response(200, json=[])),
        monotonic=lambda: clock[0],
        sleep=sleep,
    )
    geo.geocode("a")
    clock[0] += 0.25
    geo.geocode("b")
    assert slept == [0.75]


def test_it_asks_for_the_address_in_english_and_returns_the_country():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json=[
                {
                    "lat": "-33.9",
                    "lon": "151.2",
                    "display_name": "Sydney",
                    "address": {"country": "Australia", "country_code": "au"},
                }
            ],
        )

    geo = NominatimGeocoder(httpx.MockTransport(handler), sleep=lambda _: None)
    place = geo.geocode("Sydney, Australia")
    assert place.country == "Australia"
    assert seen[0].url.params["addressdetails"] == "1"
    assert seen[0].url.params["accept-language"] == "en"


def test_a_result_without_an_address_has_no_country():
    geo = NominatimGeocoder(
        httpx.MockTransport(
            lambda r: httpx.Response(
                200, json=[{"lat": "1", "lon": "2", "display_name": "x"}]
            )
        ),
        sleep=lambda _: None,
    )
    assert geo.geocode("x").country is None


def test_it_returns_the_state_or_region_the_address_gives():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "lat": "14.6",
                    "lon": "-61.1",
                    "display_name": "Fort-de-France",
                    "address": {"country": "France", "state": "Martinique"},
                }
            ],
        )

    geo = NominatimGeocoder(httpx.MockTransport(handler), sleep=lambda _: None)
    place = geo.geocode("Fort-de-France")
    assert (place.country, place.region) == ("France", "Martinique")


def test_no_state_in_the_address_is_no_region():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "lat": "1",
                    "lon": "2",
                    "display_name": "X",
                    "address": {"country": "Monaco"},
                }
            ],
        )

    geo = NominatimGeocoder(httpx.MockTransport(handler), sleep=lambda _: None)
    assert geo.geocode("X").region is None
