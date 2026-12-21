"""`catalog itineraries` and `journey find --visit` counting ports of call."""

from dataclasses import replace
from pathlib import Path

from cruise.cli import Deps, app
from cruise.http import Page
from cruise.journey_verify import itinerary_url
from cruise.ports import Place
from cruise.repository import Repository
from helpers import (
    JUN,
    NoTickerFetcher,
    seed_catalog,
)
from helpers import journey_world as _world
from helpers import row_html as row

FIND = [
    "journey",
    "find",
    "1",
    "--end",
    "3",
    "--from",
    "2027-06-01",
    "--to",
    "2027-06-10",
]


def _itinerary(*stops: tuple[int, str]) -> str:
    """An itinerary tab with a row per (port id, text); an id of 0 is a day at sea."""
    body = ""
    for port, text in stops:
        link = (
            f'<a href="/cruiseports/viewport.cfm?port={port}">{text}</a>'
            if port
            else text
        )
        body += (
            f'<tr class="tr_content"><td nowrap>Mon, Jun 7</td><td>{link}</td>'
            "<td>8:00am</td><td>6:00pm</td></tr>"
        )
    return (
        "<table><thead><tr><td>Date</td><td>Port</td><td>Arrive</td><td>Depart</td>"
        f"</tr></thead><tbody>{body}</tbody></table>"
    )


class _Geo:
    def geocode(self, query: str) -> Place:
        return Place(19.0, 72.8, query, "India")


def _fetch_world(home: Path) -> tuple[Deps, NoTickerFetcher]:
    """A catalog with long and short Sailings, and itinerary tabs for the long ones."""
    deps, fetcher = _world(home)
    seed_catalog(
        home,
        row(10, JUN, 40, 1, 3, 4000),  # long, none stored
        row(11, JUN, 7, 1, 3, 700),  # short
        row(12, JUN, 35, 1, 3, 3500),  # long, stored below
        row(13, JUN, 31, 1, 3, 3100),  # long, none stored
    )
    repo = Repository(home / "cruise.db")
    sailing = repo.sailing_for_fastdeal(12)
    assert sailing is not None
    repo.save_itinerary(sailing, parse([(0, "At Sea")]))
    repo.close()
    tab = _itinerary((1, "Seattle, WA"), (500, "Mumbai, India"), (3, "Vancouver, BC"))
    for deal in (10, 13):
        url = itinerary_url(deal)
        fetcher.pages[url] = Page(url, 200, tab)
    ports = home / "ports.toml"
    return replace(deps, ports_path=ports, geocoder=_Geo()), fetcher


def parse(stops: list[tuple[int, str]]):  # noqa: ANN201
    from cruise.detail import parse_itinerary

    return parse_itinerary(_itinerary(*stops))


def test_fetches_only_the_missing_itineraries_of_long_upcoming_sailings(cli, tmp_path):
    deps, fetcher = _fetch_world(tmp_path)
    result = cli.invoke(app, ["catalog", "itineraries"], obj=deps)
    assert result.exit_code == 0, result.output
    assert "2 Sailings of 30+ nights have no itinerary; fetching 2 pages." in (
        result.output
    )
    assert sorted(fetcher.requested) == [itinerary_url(10), itinerary_url(13)]
    assert "Stored 2 itineraries." in result.output
    again = cli.invoke(app, ["catalog", "itineraries"], obj=deps)
    assert "0 Sailings" in again.output
    assert len(fetcher.requested) == 2  # kept: never fetched twice


def test_a_longer_threshold_leaves_the_shorter_ones(cli, tmp_path):
    deps, fetcher = _fetch_world(tmp_path)
    result = cli.invoke(app, ["catalog", "itineraries", "--min-nights", "40"], obj=deps)
    assert "1 Sailings of 40+ nights" in result.output
    assert fetcher.requested == [itinerary_url(10)]


def test_a_stopped_run_keeps_what_it_got_and_the_next_call_carries_on(cli, tmp_path):
    deps, fetcher = _fetch_world(tmp_path)
    stopped = cli.invoke(app, ["catalog", "itineraries", "--max-pages", "1"], obj=deps)
    assert stopped.exit_code == 1
    assert "fetching 1 pages" in stopped.output
    assert len(fetcher.requested) == 1
    rest = cli.invoke(app, ["catalog", "itineraries"], obj=deps)
    assert rest.exit_code == 0, rest.output
    assert "1 Sailings of 30+ nights" in rest.output
    assert sorted(fetcher.requested) == [itinerary_url(10), itinerary_url(13)]


def test_a_page_with_no_stops_is_not_stored_so_the_next_run_retries_it(cli, tmp_path):
    deps, fetcher = _fetch_world(tmp_path)
    fetcher.pages[itinerary_url(10)] = Page(itinerary_url(10), 200, "<html></html>")
    result = cli.invoke(app, ["catalog", "itineraries"], obj=deps)
    assert "Stored 1 itineraries." in result.output
    again = cli.invoke(app, ["catalog", "itineraries"], obj=deps)
    assert "1 Sailings of 30+ nights" in again.output


def test_new_ports_of_call_are_added_to_ports_toml_even_when_stopped(cli, tmp_path):
    deps, _ = _fetch_world(tmp_path)
    cli.invoke(app, ["catalog", "itineraries", "--max-pages", "1"], obj=deps)
    text = (tmp_path / "ports.toml").read_text()
    assert "[ports.500]" in text
    assert 'country = "India"' in text


def test_visit_a_country_finds_a_journey_whose_only_contact_is_a_port_of_call(
    cli, tmp_path
):
    deps, _ = _fetch_world(tmp_path)
    with (tmp_path / "ports.toml").open("a") as ports:
        ports.write(
            '\n[ports.500]\nname = "Mumbai"\ncountry = "India"\nsource = "hand"\n'
            "checked = true\n"
        )
    before = cli.invoke(app, [*FIND, "--visit", "country:India"], obj=deps)
    assert "No Journeys" in before.output
    cli.invoke(app, ["catalog", "itineraries"], obj=deps)
    found = cli.invoke(app, [*FIND, "--visit", "country:India"], obj=deps)
    assert found.exit_code == 0, found.output
    assert "$4,000 total" in found.output
    assert "must-visit met at port of call: Mumbai, India" in found.output


def test_without_a_visit_nothing_changes_and_no_stop_is_named(cli, tmp_path):
    deps, _ = _fetch_world(tmp_path)
    plain = cli.invoke(app, FIND, obj=deps)
    cli.invoke(app, ["catalog", "itineraries"], obj=deps)
    after = cli.invoke(app, FIND, obj=deps)
    assert after.output == plain.output
    assert "port of call" not in after.output


def test_an_entry_met_at_a_start_or_end_port_names_no_stop(cli, tmp_path):
    deps, _ = _fetch_world(tmp_path)
    cli.invoke(app, ["catalog", "itineraries"], obj=deps)
    result = cli.invoke(app, [*FIND, "--visit", "3"], obj=deps)
    assert "$4,000 total" in result.output
    assert "port of call" not in result.output


def test_a_port_of_call_counts_as_its_merged_port_and_scenic_cruising_does_not(
    cli, tmp_path
):
    deps, fetcher = _fetch_world(tmp_path)
    # Port 22 is an alias of Port 2; "(Cruising)" is a view, not a call.
    tab = _itinerary((22, "Juneau (alias), AK"), (999, "Glacier Bay (Cruising)"))
    fetcher.pages[itinerary_url(10)] = Page(itinerary_url(10), 200, tab)
    cli.invoke(app, ["catalog", "itineraries"], obj=deps)
    by_alias = cli.invoke(app, [*FIND, "--visit", "2"], obj=deps)
    assert "$4,000 total" in by_alias.output
    assert "Juneau (alias), AK" in by_alias.output
    scenic = cli.invoke(app, [*FIND, "--visit", "999"], obj=deps)
    assert "No Journeys" in scenic.output
