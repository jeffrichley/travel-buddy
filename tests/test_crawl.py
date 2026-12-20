import calendar
from dataclasses import dataclass
from datetime import date
from urllib.parse import parse_qsl, urlparse

from cruise.crawl import crawl, split
from cruise.http import SITE, Page

TODAY = date(2026, 12, 18)
_ROW = """<tr><td class="fd"><a href="/fastdeal.cfm?deal={n}">#{n}</a></td>
<td class="n">{nights}</td><td class="dt">{when}</td>
<td class="d"><a href="/cruiseports/viewport.cfm?port=1">A</a></td>
<td class="e"><a href="/cruiseports/viewport.cfm?port=1">A</a></td>
<td class="ls"><a href="/l.cfm">L</a> / <a href="/ship.cfm?shipid={n}">S{n}</a></td>
<td class="r">4</td><td class="br">$2,000</td><td class="our">$1,000</td>
<td class="p">50%</td><td class="st"></td></tr>"""


@dataclass(frozen=True)
class Cruise:
    n: int
    when: date
    regions: tuple[int, ...] = (9,)
    nights: int = 7
    line: int = 8


def _bucket(nights: int) -> int:
    return 1 if nights <= 6 else 2 if nights == 7 else 3 if nights <= 13 else 4


class FakeSite:
    """A ticker with a display cap: over it, only the true count comes back."""

    def __init__(self, cruises: list[Cruise], cap: int = 1000) -> None:
        self.cruises = cruises
        self.cap = cap
        self.requested: list[dict[str, str]] = []

    def _month(self, value: str) -> tuple[int, int]:
        return int(value[:4]), int(value[4:])

    def _matches(self, c: Cruise, q: dict[str, str]) -> bool:
        here = (c.when.year, c.when.month)
        if "sm" in q and here < self._month(q["sm"]):
            return False
        if "tm" in q and here > self._month(q["tm"]):
            return False
        if (
            "sm" in q
            and here == self._month(q["sm"])
            and c.when.day < int(q.get("sd", 1))
        ):
            return False
        if (
            "tm" in q
            and here == self._month(q["tm"])
            and c.when.day > int(q.get("td", 31))
        ):
            return False
        return (
            q.get("r") in (None, "0")
            or int(q["r"]) in c.regions
            or (q["r"] == "13" and {42, 43, 44} & set(c.regions))
        ) and (
            ("n" not in q or _bucket(c.nights) == int(q["n"]))
            and ("l" not in q or c.line == int(q["l"]))
        )

    def fetch(self, url: str) -> Page:
        q = dict(parse_qsl(urlparse(url).query))
        self.requested.append(q)
        found = [c for c in self.cruises if self._matches(c, q)]
        # `r=0`-style searches repeat a Sailing once per region heading
        count = sum(len(c.regions) if q.get("r") in (None, "0") else 1 for c in found)
        if count > self.cap:
            body = f"Your search produced {count:,} departures, which are too many"
        else:
            rows = "".join(
                _ROW.format(n=c.n, nights=c.nights, when=c.when.strftime("%b %d, %Y"))
                for c in found
            )
            body = f'<table class="ticker deals">{rows}</table>'
        return Page(url, 200, body)


def _run(site: FakeSite, params: dict[str, str] | None = None):
    said: list[str] = []
    pages = list(
        crawl(
            {k: [v] for k, v in (params or {}).items()},
            site,
            today=TODAY,
            say=said.append,
        )
    )
    found = [row.fastdeal for page in pages for row in page.rows]
    return pages, found, said


def _month_cruises(first: int, count: int, year: int, month: int) -> list[Cruise]:
    days = calendar.monthrange(year, month)[1]
    return [Cruise(first + i, date(year, month, 1 + i % days)) for i in range(count)]


def test_a_query_that_fits_is_fetched_once_as_given():
    site = FakeSite(_month_cruises(1, 5, 2027, 6))
    pages, found, _ = _run(site, {"r": "9"})
    assert site.requested == [{"r": "9"}]
    assert sorted(found) == [1, 2, 3, 4, 5]
    assert pages[0].url == f"{SITE}/ticker.cfm?r=9"


def test_over_the_cap_splits_by_month_until_every_piece_fits():
    cruises = _month_cruises(1, 9, 2027, 6) + _month_cruises(100, 9, 2027, 7)
    site = FakeSite(cruises, cap=10)
    _, found, _ = _run(site, {"sm": "20276", "tm": "20277", "r": "9"})
    assert sorted(found) == sorted(c.n for c in cruises)
    assert {(q["sm"], q["tm"]) for q in site.requested[1:]} == {
        ("20276", "20276"),
        ("20277", "20277"),
    }


def test_a_month_over_the_cap_splits_into_day_windows():
    cruises = _month_cruises(1, 40, 2027, 6)
    site = FakeSite(cruises, cap=10)
    _, found, _ = _run(site, {"sm": "20276", "tm": "20276", "r": "9"})
    assert sorted(found) == sorted(c.n for c in cruises)
    assert all("sd" in q and "td" in q for q in site.requested[1:])


def test_a_day_over_the_cap_splits_by_nights_then_by_line():
    day = date(2027, 6, 5)
    cruises = [Cruise(i, day, nights=7, line=(8, 11, 12)[i % 3]) for i in range(1, 13)]
    cruises += [Cruise(100 + i, day, nights=3) for i in range(5)]
    site = FakeSite(cruises, cap=5)
    _, found, said = _run(
        site, {"sm": "20276", "tm": "20276", "sd": "5", "td": "5", "r": "9"}
    )
    assert sorted(found) == sorted(c.n for c in cruises)
    assert {q["n"] for q in site.requested if "n" in q} == {"1", "2", "3", "4"}
    assert any("l" in q for q in site.requested)
    assert not any("cannot" in line for line in said)


def test_no_region_walks_the_regions_and_dedupes_overlap():
    both = [Cruise(i, date(2027, 6, 1 + i), regions=(9, 31)) for i in range(1, 6)]
    site = FakeSite(both, cap=6)  # 10 repeats over the cap, 5 real Sailings
    pages, found, _ = _run(site, {"sm": "20276", "tm": "20276"})
    assert sorted(found) == [1, 2, 3, 4, 5]
    assert len(found) == len(set(found))
    assert {q["r"] for q in site.requested if "r" in q} >= {"9", "31"}
    assert sum(len(p.rows) for p in pages) == 5


def test_a_parent_region_is_walked_by_its_children():
    c = [Cruise(i, date(2027, 6, 1 + i), regions=(42,)) for i in range(1, 4)]
    site = FakeSite(c + [Cruise(9, date(2027, 6, 9), regions=(43,))], cap=2)
    _, found, _ = _run(site, {"sm": "20276", "tm": "20276", "r": "13"})
    assert {q["r"] for q in site.requested[1:]} == {"42", "43", "44"}
    assert sorted(found) == [1, 2, 3, 9]


def test_open_ended_windows_run_from_this_month_to_the_end_of_the_calendar():
    cruises = _month_cruises(1, 6, 2027, 6) + _month_cruises(50, 6, 2029, 3)
    site = FakeSite(cruises, cap=8)
    _, found, _ = _run(site, {"r": "9"})
    assert sorted(found) == sorted(c.n for c in cruises)
    assert site.requested[1]["sm"] == "202612"


def test_a_piece_that_cannot_be_split_is_reported_and_skipped():
    day = date(2027, 6, 5)
    site = FakeSite([Cruise(i, day) for i in range(1, 8)], cap=3)
    pages, found, said = _run(
        site,
        {
            "sm": "20276",
            "tm": "20276",
            "sd": "5",
            "td": "5",
            "r": "9",
            "n": "2",
            "l": "8",
        },
    )
    assert found == []
    assert any("cannot" in line for line in said)
    assert len(pages) == 1  # the over-cap page is still handed back, to be archived


def test_a_login_page_is_handed_back_without_splitting():
    class LoggedOut:
        def fetch(self, url: str) -> Page:
            return Page(f"{SITE}/login.cfm", 200, "log in")

    pages = list(crawl({}, LoggedOut(), today=TODAY, say=lambda _: None))
    assert len(pages) == 1
    assert pages[0].rows == []


def test_a_multi_region_query_splits_across_every_listed_region():
    pieces = split({"r": ["13", "9"]}, date(2026, 12, 18))
    assert pieces is not None
    assert [p["r"] for p in pieces] == [["42"], ["43"], ["44"], ["9"]]
    pieces = split({"r": ["9", "31"]}, date(2026, 12, 18))
    assert pieces is not None
    assert [p["r"] for p in pieces] == [["9"], ["31"]]


def test_a_single_leaf_region_is_not_split_by_region_again():
    pieces = split({"r": ["9"]}, date(2026, 12, 18))
    assert pieces is not None
    assert all(p["r"] == ["9"] for p in pieces)


def test_dedup_is_on_the_fastdeal_number():
    day = date(2027, 6, 5)
    twin = Cruise(1, day, nights=19), Cruise(2, day, nights=19)
    _, found, _ = _run(FakeSite(list(twin), cap=50), {"sm": "20276", "tm": "20276"})
    assert found == [1, 2]  # same ship, date and length, two deals: both kept
    overlap = [Cruise(3, day, regions=(9, 31)), Cruise(4, date(2027, 6, 6))]
    _, found, _ = _run(FakeSite(overlap, cap=1), {"sm": "20276", "tm": "20276"})
    assert sorted(found) == [3, 4]  # #3 met again in another region piece: once


def test_a_page_the_site_cannot_split_further_is_marked_truncated():
    day = date(2027, 6, 5)
    site = FakeSite([Cruise(1, day), Cruise(2, day)], cap=1)
    pages, _, said = _run(site, {"sm": "20276", "tm": "20276", "r": "9"})
    assert any(p.truncated for p in pages)
    assert any("cannot be split" in line for line in said)
    pages, _, _ = _run(FakeSite([Cruise(1, day)]), {"r": "9"})
    assert not any(p.truncated for p in pages)
