"""`journey find --visit` counts a port of call of a Sailing with a stored itinerary."""

from cruise.cli import app
from cruise.http import Page
from cruise.journey_verify import itinerary_url
from helpers import JUN, call, itinerary_tab, itinerary_world, row_html, seed_catalog

ITINERARIES = ["catalog", "itineraries"]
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
INDIA = [*FIND, "--visit", "country:India"]


def _with_india(home) -> None:
    with (home / "ports.toml").open("a") as ports:
        ports.write(
            '\n[ports.500]\nname = "Mumbai"\ncountry = "India"\nsource = "hand"\n'
            "checked = true\n"
        )


def test_visit_a_country_finds_a_journey_whose_only_contact_is_a_port_of_call(
    cli, tmp_path
):
    deps, _ = itinerary_world(tmp_path)
    _with_india(tmp_path)
    assert "No Journeys" in cli.invoke(app, INDIA, obj=deps).output
    cli.invoke(app, ITINERARIES, obj=deps)
    found = cli.invoke(app, INDIA, obj=deps)
    assert found.exit_code == 0, found.output
    assert "$4,000 total" in found.output
    assert "must-visit met at port of call: Mumbai, India" in found.output


def test_two_entries_met_by_one_call_name_it_once(cli, tmp_path):
    deps, _ = itinerary_world(tmp_path)
    _with_india(tmp_path)
    cli.invoke(app, ITINERARIES, obj=deps)
    result = cli.invoke(app, [*INDIA, "--visit", "500"], obj=deps)
    notes = [x for x in result.output.splitlines() if "must-visit met" in x]
    assert notes
    assert all(x.count("Mumbai, India") == 1 for x in notes)


def test_a_sibling_deals_itinerary_serves_the_cheapest_deal_of_the_route(cli, tmp_path):
    deps, fetcher = itinerary_world(tmp_path)
    _with_india(tmp_path)
    cli.invoke(app, ITINERARIES, obj=deps)
    # A cheaper deal 15 of deal 10's route (same ship, date, ports, nights), no tab of its own.
    seed_catalog(tmp_path, row_html(15, JUN, 40, 1, 3, 3900, ship=10))
    result = cli.invoke(app, INDIA, obj=deps)
    assert "$3,900 total" in result.output
    assert "Mumbai, India" in result.output
    assert itinerary_url(15) not in fetcher.requested


def test_without_a_visit_nothing_changes_and_no_stop_is_named(cli, tmp_path):
    deps, _ = itinerary_world(tmp_path)
    plain = cli.invoke(app, FIND, obj=deps)
    cli.invoke(app, ITINERARIES, obj=deps)
    after = cli.invoke(app, FIND, obj=deps)
    assert after.output == plain.output


def test_an_entry_met_at_a_start_or_end_port_names_no_stop(cli, tmp_path):
    deps, _ = itinerary_world(tmp_path)
    cli.invoke(app, ITINERARIES, obj=deps)
    result = cli.invoke(app, [*FIND, "--visit", "3"], obj=deps)
    assert "$4,000 total" in result.output
    assert "port of call" not in result.output


def test_a_port_of_call_counts_as_its_merged_port_and_scenic_cruising_does_not(
    cli, tmp_path
):
    deps, fetcher = itinerary_world(tmp_path)
    # Port 22 is an alias of Port 2; "(Cruising)" is a view, not a call.
    tab = itinerary_tab(
        call(22, "Juneau (alias), AK"), call(999, "Glacier Bay (Cruising)")
    )
    fetcher.pages[itinerary_url(10)] = Page(itinerary_url(10), 200, tab)
    cli.invoke(app, ITINERARIES, obj=deps)
    by_alias = cli.invoke(app, [*FIND, "--visit", "2"], obj=deps)
    assert "$4,000 total" in by_alias.output
    assert "Juneau (alias), AK" in by_alias.output
    scenic = cli.invoke(app, [*FIND, "--visit", "999"], obj=deps)
    assert "No Journeys" in scenic.output
