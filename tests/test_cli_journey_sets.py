"""Countries and lists of Ports as a Journey's start and end."""

import json
from datetime import UTC, datetime
from pathlib import Path

from cruise.cli import Deps, app
from cruise.cookies import COOKIE_NAMES
from cruise.repository import Repository
from cruise.saved_journeys import load_journeys
from helpers import JUN, FakeBrowser, NoTickerFetcher, seed_catalog
from helpers import row_html as row

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)

PORTS = """
[ports.1]
name = "Baltimore, MD"
country = "United States"
lat = 39.27
lon = -76.58
source = "hand"
checked = true

[ports.2]
name = "Miami, FL"
country = "United States"
lat = 25.76
lon = -80.19
source = "hand"
checked = true

[ports.4]
name = "Sydney, Australia"
country = "Australia"
lat = -33.87
lon = 151.21
source = "hand"
checked = true

[ports.5]
name = "Perth (Fremantle), Australia"
country = "Australia"
lat = -32.05
lon = 115.74
source = "hand"
checked = true

[ports.6]
name = "Auckland, New Zealand"
country = "New Zealand"
lat = -36.85
lon = 174.76
source = "hand"
checked = true

[ports.8]
name = "Fremantle"
alias_of = 5
"""


def _world(home: Path):
    (home / "cookies.json").write_text(json.dumps({n: "v" for n in COOKIE_NAMES}))
    (home / "ports.toml").write_text(PORTS)
    seed_catalog(
        home,
        # Baltimore: to Sydney $700, to Auckland $500 (cheaper per night).
        row(1, JUN, 7, 1, 4, 700),
        row(2, JUN, 7, 1, 6, 500),
        # Miami: to Perth's alias dock $900.
        row(3, JUN, 7, 2, 8, 900),
    )
    fetcher = NoTickerFetcher({})
    fetcher.blank = True
    deps = Deps(
        home,
        FakeBrowser({}),
        lambda jar: fetcher,
        clock=lambda: NOW,
        ports_path=home / "ports.toml",
    )
    return deps, fetcher


def _find(start: str, *more: str) -> list[str]:
    return [
        *("journey", "find", start, "--from", "2027-06-01", "--to", "2027-06-01"),
        *("--max-days", "7", *more),
    ]


def test_end_country_ends_only_at_ports_of_that_country(cli, tmp_path):
    deps, _ = _world(tmp_path)
    result = cli.invoke(app, _find("Baltimore", "--end", "country:Australia"), obj=deps)
    assert result.exit_code == 0, result.output
    assert "$700" in result.output
    assert "$500" not in result.output  # Auckland is in New Zealand
    assert "Baltimore, MD to country:Australia" in result.output


def test_country_matching_ignores_case(cli, tmp_path):
    deps, _ = _world(tmp_path)
    result = cli.invoke(app, _find("Baltimore", "--end", "COUNTRY:australia"), obj=deps)
    assert "$700" in result.output


def test_end_reach_applies_around_each_port_of_the_country(cli, tmp_path):
    deps, _ = _world(tmp_path)
    args = _find("Baltimore", "--end", "country:Australia", "--end-reach", "2500")
    result = cli.invoke(app, args, obj=deps)
    assert result.exit_code == 0, result.output
    assert "$500" in result.output  # Auckland is 2,160 km from Sydney
    assert "$700" in result.output
    assert "km" in result.output


def test_a_comma_list_of_ports_is_an_end(cli, tmp_path):
    deps, _ = _world(tmp_path)
    args = _find("Baltimore", "--end", "Sydney, Australia,Auckland")
    result = cli.invoke(app, args, obj=deps)
    assert result.exit_code == 0, result.output
    assert "$700" in result.output
    assert "$500" in result.output


def test_a_start_list_reads_each_start_ports_departures(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    result = cli.invoke(app, _find("Baltimore, MD,Miami", "--end", "Perth"), obj=deps)
    assert result.exit_code == 0, result.output
    assert "$900" in result.output  # Miami to Perth's alias dock
    assert "$700" not in result.output
    assert fetcher.requested == []


def test_a_start_country_searches_every_port_of_the_country(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    result = cli.invoke(app, _find("country:United States"), obj=deps)
    assert result.exit_code == 0, result.output
    for expected in ("$500", "$700", "$900"):
        assert expected in result.output
    assert fetcher.requested == []
    assert "country:United States to anywhere" in result.output


def test_same_with_a_start_list_ends_each_where_it_started(cli, tmp_path):
    deps, _ = _world(tmp_path)
    result = cli.invoke(app, _find("Baltimore,Miami", "--end", "same"), obj=deps)
    assert result.exit_code == 0, result.output
    assert "No Journeys" in result.output


def test_unknown_country_and_unknown_list_member_are_errors(cli, tmp_path):
    deps, fetcher = _world(tmp_path)
    bad_country = cli.invoke(app, _find("Baltimore", "--end", "country:Peru"), obj=deps)
    assert bad_country.exit_code == 1
    assert "Peru" in bad_country.output
    bad_member = cli.invoke(app, _find("Baltimore,Atlantis"), obj=deps)
    assert bad_member.exit_code == 1
    assert "Atlantis" in bad_member.output
    assert fetcher.requested == []


def test_saved_forms_round_trip_through_save_look_and_check(cli, tmp_path):
    deps, _ = _world(tmp_path)
    args = _find("Baltimore, MD,Miami, FL", "--end", "country:Australia")
    args += ["--save", "down-under"]
    assert cli.invoke(app, args, obj=deps).exit_code == 0
    (saved,) = load_journeys(tmp_path / "queries.toml")
    assert saved.start == "Baltimore, MD,Miami, FL"
    assert saved.end == "country:Australia"
    assert cli.invoke(app, ["check"], obj=deps).exit_code == 0
    looked = cli.invoke(app, ["look", "down-under"], obj=deps)
    assert looked.exit_code == 0, looked.output
    assert "Journey down-under" in looked.output
    repo = Repository(tmp_path / "cruise.db")
    try:
        stored = repo.latest_journeys("down-under")
    finally:
        repo.close()
    assert stored is not None
    assert [j.cost for j in stored.journeys] == [
        700,
        900,
    ]  # Baltimore to Sydney, Miami to Perth


def test_check_flags_an_unknown_country_or_port_in_a_saved_journey(cli, tmp_path):
    deps, _ = _world(tmp_path)
    (tmp_path / "queries.toml").write_text(
        '[journey.a]\nstart = "country:Peru"\nfrom = "2027-06-01"\nto = "2027-06-02"\n'
        '[journey.b]\nstart = "Baltimore"\nend = "Sydney,Atlantis"\n'
        'from = "2027-06-01"\nto = "2027-06-02"\n'
    )
    result = cli.invoke(app, ["check"], obj=deps)
    assert result.exit_code == 1
    assert "journey.a" in result.output
    assert "Peru" in result.output
    assert "journey.b" in result.output
    assert "Atlantis" in result.output


def test_check_lists_ports_without_a_country_but_still_passes(cli, tmp_path):
    deps, _ = _world(tmp_path)
    (tmp_path / "ports.toml").write_text(PORTS + '\n[ports.9]\nname = "Nowhere"\n')
    result = cli.invoke(app, ["check"], obj=deps)
    assert result.exit_code == 0, result.output
    assert "1 Ports have no country" in result.output
    assert "9 Nowhere" in result.output


def test_check_with_every_country_says_nothing_about_countries(cli, tmp_path):
    deps, _ = _world(tmp_path)
    result = cli.invoke(app, ["check"], obj=deps)
    assert result.exit_code == 0, result.output
    assert "no country" not in result.output
