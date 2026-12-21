"""`catalog itineraries`: which Sailings it fetches, and what it keeps."""

from dataclasses import replace
from datetime import timedelta

from cruise.cli import app
from cruise.http import Page
from cruise.journey_verify import itinerary_url
from cruise.ports import Place
from cruise.repository import Repository
from helpers import (
    JUN,
    NOW,
    call,
    itinerary_tab,
    itinerary_world,
    row_html,
    seed_catalog,
    stored_itineraries,
)

ITINERARIES = ["catalog", "itineraries"]
SIBLINGS = (itinerary_url(20), itinerary_url(21))


def test_fetches_only_the_missing_itineraries_of_long_upcoming_sailings(cli, tmp_path):
    deps, fetcher = itinerary_world(tmp_path)
    result = cli.invoke(app, ITINERARIES, obj=deps)
    assert result.exit_code == 0, result.output
    assert sorted(fetcher.requested) == [itinerary_url(10), itinerary_url(13)]
    assert stored_itineraries(tmp_path, 10, 11, 12, 13) == {
        10: True,
        11: False,
        12: True,
        13: True,
    }
    cli.invoke(app, ITINERARIES, obj=deps)
    assert len(fetcher.requested) == 2  # kept: never fetched twice


def test_says_how_many_pages_it_will_fetch(cli, tmp_path):
    deps, _ = itinerary_world(tmp_path)
    result = cli.invoke(app, [*ITINERARIES, "--max-pages", "1"], obj=deps)
    assert "fetching 1 page." in result.output


def test_a_longer_threshold_leaves_the_shorter_ones(cli, tmp_path):
    deps, fetcher = itinerary_world(tmp_path)
    cli.invoke(app, [*ITINERARIES, "--min-nights", "40"], obj=deps)
    assert fetcher.requested == [itinerary_url(10)]


def test_a_stopped_run_keeps_what_it_got_says_so_and_the_next_call_carries_on(
    cli, tmp_path
):
    deps, fetcher = itinerary_world(tmp_path)
    stopped = cli.invoke(app, [*ITINERARIES, "--max-pages", "1"], obj=deps)
    assert stopped.exit_code == 1
    assert "Stored 1 itinerary." in stopped.output
    assert len(fetcher.requested) == 1
    cli.invoke(app, ITINERARIES, obj=deps)
    assert sorted(fetcher.requested) == [itinerary_url(10), itinerary_url(13)]


def test_a_page_with_no_stops_is_kept_empty_and_not_asked_for_again(cli, tmp_path):
    deps, fetcher = itinerary_world(tmp_path)
    fetcher.pages[itinerary_url(10)] = Page(itinerary_url(10), 200, "<html></html>")
    cli.invoke(app, ITINERARIES, obj=deps)
    assert stored_itineraries(tmp_path, 10) == {10: True}
    cli.invoke(app, ITINERARIES, obj=deps)
    assert fetcher.requested.count(itinerary_url(10)) == 1


def test_one_deal_a_route_is_fetched(cli, tmp_path):
    deps, fetcher = itinerary_world(tmp_path)
    # Deals 20 and 21 differ only in price: the same ship, date, ports and nights.
    seed_catalog(
        tmp_path,
        row_html(20, JUN, 33, 1, 3, 3300, ship=7),
        row_html(21, JUN, 33, 1, 3, 3400, ship=7),
    )
    for deal in (20, 21):
        fetcher.pages[itinerary_url(deal)] = Page(
            itinerary_url(deal), 200, itinerary_tab(call(500, "Mumbai, India"))
        )
    result = cli.invoke(app, ITINERARIES, obj=deps)
    assert result.exit_code == 0, result.output
    assert [u for u in fetcher.requested if u in SIBLINGS] == [itinerary_url(20)]
    assert "fetching 3 pages." in result.output  # 10, 13 and one of 20 / 21


def test_a_route_whose_sibling_has_an_itinerary_is_not_fetched(cli, tmp_path):
    deps, fetcher = itinerary_world(tmp_path)
    seed_catalog(
        tmp_path,
        row_html(20, JUN, 33, 1, 3, 3300, ship=7),
        row_html(21, JUN, 33, 1, 3, 3400, ship=7),
    )
    repo = Repository(tmp_path / "cruise.db")
    sailing = repo.sailing_for_fastdeal(21)
    assert sailing is not None
    repo.save_itinerary(sailing, [call(500, "Mumbai, India")])
    repo.close()
    cli.invoke(app, ITINERARIES, obj=deps)
    assert not [u for u in fetcher.requested if u in SIBLINGS]


def test_an_old_store_still_finds_its_sailings(cli, tmp_path):
    deps, fetcher = itinerary_world(tmp_path)
    later = replace(deps, clock=lambda: NOW + timedelta(days=90))  # runs are old now
    cli.invoke(app, ITINERARIES, obj=later)
    assert sorted(fetcher.requested) == [itinerary_url(10), itinerary_url(13)]


def test_new_ports_of_call_are_added_to_ports_toml_even_when_stopped(cli, tmp_path):
    deps, _ = itinerary_world(tmp_path)
    cli.invoke(app, [*ITINERARIES, "--max-pages", "1"], obj=deps)
    text = (tmp_path / "ports.toml").read_text()
    assert "[ports.500]" in text
    assert 'country = "India"' in text


class NoCountryGeocoder:
    """Finds every name, but never says which country."""

    def geocode(self, query: str) -> Place:
        return Place(1.0, 2.0, query)


def test_new_ports_left_with_no_country_are_listed_at_the_end(cli, tmp_path):
    deps, _ = itinerary_world(tmp_path)
    deps = replace(deps, geocoder=NoCountryGeocoder())
    result = cli.invoke(app, ITINERARIES, obj=deps)
    line = next(x for x in result.output.splitlines() if "no country:" in x)
    assert "500 Mumbai, India" in line
    assert result.output.rstrip().endswith(line)  # the last thing said
