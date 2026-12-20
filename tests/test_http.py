import httpx

from cruise.http import CHROME_UA, HttpxFetcher


def _fetcher(handler: httpx.MockTransport, cookies: dict[str, str]) -> HttpxFetcher:
    return HttpxFetcher(cookies, transport=handler)


def test_requests_carry_a_chrome_user_agent_and_the_cookies() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text="hi")

    page = _fetcher(httpx.MockTransport(handler), {"CFID": "1", "VTG": "x"}).fetch(
        "https://example.test/a"
    )
    assert page.text == "hi"
    assert seen[0].headers["user-agent"] == CHROME_UA
    assert "Chrome/" in CHROME_UA
    assert "CFID=1" in seen[0].headers["cookie"]
    assert "VTG=x" in seen[0].headers["cookie"]


def test_the_page_reports_its_final_url_after_a_redirect() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ticker.cfm":
            return httpx.Response(302, headers={"location": "/login.cfm"})
        return httpx.Response(200, text="login form")

    page = _fetcher(httpx.MockTransport(handler), {}).fetch(
        "https://example.test/ticker.cfm"
    )
    assert page.status == 200
    assert page.url.endswith("/login.cfm")
