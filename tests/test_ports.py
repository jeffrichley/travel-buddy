from pathlib import Path

import pytest

from cruise.ports import (
    Place,
    Port,
    Ports,
    PortsError,
    add_new_ports,
    load_ports,
    merge_aliases,
    port_name,
    read_ports,
    review_lines,
)

REPO = Path(__file__).parent.parent

FILE = """\
# hand notes survive
[ports.1]
name = "Bali, Indonesia"
lat = -8.2
lon = 115.1
source = "nominatim: Bali, Indonesia"
checked = false
alias_of = 2

[ports.2]
name = "Benoa, Bali"
lat = -8.7
lon = 115.2
source = "hand"
checked = true

[ports.3]
name = "Nowhere"
source = "none"
checked = true
"""


class FakeGeocoder:
    def __init__(self, places: dict[str, Place]) -> None:
        self.places = places
        self.asked: list[str] = []

    def geocode(self, query: str) -> Place | None:
        self.asked.append(query)
        return self.places.get(query)


def _ports(tmp_path: Path, text: str = FILE):
    path = tmp_path / "ports.toml"
    path.write_text(text)
    return path, load_ports(path)


def test_the_real_file_loads_with_the_seeded_ports_and_5_aliases():
    ports = load_ports(REPO / "ports.toml")
    assert len(ports.all()) >= 285  # seeded with 285; `look` and crawls add more
    assert sum(1 for p in ports.all() if p.alias_of is not None) == 5


def test_an_alias_resolves_to_its_dock_port_everywhere(tmp_path):
    _, ports = _ports(tmp_path)
    assert ports.resolve(1) == 2
    assert ports.resolve(2) == 2
    assert ports.resolve(99) == 99
    assert ports.get(1).name == "Benoa, Bali"


def test_review_lists_unchecked_and_missing_coordinate_ports_not_aliases(tmp_path):
    _, ports = _ports(tmp_path)
    assert [p.id for p in ports.needs_review()] == [3]
    path, ports = _ports(tmp_path, FILE.replace("checked = true", "checked = false"))
    assert [p.id for p in ports.needs_review()] == [2, 3]


def test_a_dangling_alias_is_an_error_naming_it(tmp_path):
    path = tmp_path / "ports.toml"
    path.write_text(FILE.replace("alias_of = 2", "alias_of = 77"))
    with pytest.raises(PortsError, match=r"ports\.1.*77"):
        load_ports(path)


def test_an_alias_of_an_alias_is_an_error(tmp_path):
    path = tmp_path / "ports.toml"
    path.write_text(
        FILE.replace(
            "checked = true\n\n[ports.3]", "checked = true\nalias_of = 1\n\n[ports.3]"
        )
    )
    with pytest.raises(PortsError, match="alias"):
        load_ports(path)


def test_a_missing_name_or_half_a_coordinate_is_an_error(tmp_path):
    path = tmp_path / "ports.toml"
    path.write_text('[ports.5]\nlat = 1.0\nsource = "x"\nchecked = false\n')
    with pytest.raises(PortsError, match=r"ports\.5"):
        load_ports(path)


def test_a_missing_file_is_empty(tmp_path):
    assert load_ports(tmp_path / "none.toml").all() == []


def test_new_ids_are_geocoded_dock_name_first_and_appended_unchecked(tmp_path):
    path, ports = _ports(tmp_path)
    geo = FakeGeocoder({"Seward, AK": Place(60.1, -149.4, "Seward")})
    added = add_new_ports(path, ports, {1: "x", 8: "Anchorage (Seward), AK"}, geo)
    assert [p.id for p in added] == [8]
    assert geo.asked == ["Seward, AK"]
    again = load_ports(path)
    port = again.get(8)
    assert (port.lat, port.lon, port.checked) == (60.1, -149.4, False)
    assert port.source == "nominatim: Seward, AK"
    assert path.read_text().startswith("# hand notes survive")
    assert 8 in [p.id for p in again.needs_review()]


def test_geocoding_falls_back_to_the_raw_name_then_to_no_coordinates(tmp_path):
    path, ports = _ports(tmp_path)
    geo = FakeGeocoder({"Anchorage (Seward), AK": Place(61.0, -150.0, "Anchorage")})
    add_new_ports(path, ports, {8: "Anchorage (Seward), AK", 9: "Atlantis"}, geo)
    assert geo.asked == [
        "Seward, AK",
        "Anchorage (Seward), AK",
        "Atlantis",
    ]
    again = load_ports(path)
    assert again.get(8).lat == 61.0
    assert again.get(9).lat is None
    assert [p.id for p in again.needs_review()] == [3, 8, 9]


def test_a_geocoded_country_is_written_and_a_missing_one_is_listed_to_check(tmp_path):
    path, ports = _ports(tmp_path)
    geo = FakeGeocoder(
        {
            "Sydney, Australia": Place(-33.9, 151.2, "Sydney", "Australia"),
            "Atlantis": Place(1.0, 2.0, "Atlantis"),
        }
    )
    add_new_ports(path, ports, {8: "Sydney, Australia", 9: "Atlantis"}, geo)
    again = load_ports(path)
    assert again.get(8).country == "Australia"
    assert again.get(9).country is None
    assert 9 in [p.id for p in again.missing_country()]
    assert "  9 Atlantis (unchecked, no country)" in review_lines(again)


def test_a_place_with_no_country_takes_the_one_its_name_states(tmp_path):
    path, ports = _ports(tmp_path)
    geo = FakeGeocoder(
        {
            "Staffa, Scotland (Expedition Cruising)": Place(56.4, -6.3, "Staffa"),
            "Lautoka, Fiji": Place(-17.6, 177.4, "Lautoka"),
            "Dock, Nowhere": Place(1.0, 2.0, "Dock"),
        }
    )
    names = {
        8: "Staffa, Scotland (Expedition Cruising)",
        9: "Lautoka, Fiji",
        10: "Dock, Nowhere",
    }
    added = add_new_ports(path, ports, names, geo)
    # "Fiji" is not yet a country in the file, so only the alias resolves ...
    assert [p.country for p in added] == ["United Kingdom", None, None]
    assert load_ports(path).get(8).country == "United Kingdom"


def test_a_country_found_earlier_in_the_run_counts_as_known(tmp_path):
    path, ports = _ports(tmp_path)
    geo = FakeGeocoder(
        {
            "Suva, Fiji": Place(-18.1, 178.4, "Suva", "Fiji"),
            "Lautoka, Fiji": Place(-17.6, 177.4, "Lautoka"),
        }
    )
    added = add_new_ports(path, ports, {8: "Suva, Fiji", 9: "Lautoka, Fiji"}, geo)
    assert [p.country for p in added] == ["Fiji", "Fiji"]


def test_the_geocoders_country_wins_over_the_name(tmp_path):
    path, ports = _ports(tmp_path)
    geo = FakeGeocoder({"Lima, Peru": Place(-12.0, -77.0, "Lima", "Chile")})
    added = add_new_ports(path, ports, {8: "Lima, Peru"}, geo)
    assert added[0].country == "Chile"


def test_a_port_in_a_territory_stores_the_territory_the_geocoder_names(tmp_path):
    path, ports = _ports(tmp_path)
    geo = FakeGeocoder(
        {
            "Fort-de-France": Place(
                14.6, -61.1, "Fort-de-France", "France", "Martinique"
            ),
            "Lahaina": Place(20.9, -156.7, "Lahaina", "United States", "Hawaii"),
            "Nice": Place(43.7, 7.3, "Nice", "France", "Provence-Alpes-Cote d'Azur"),
        }
    )
    added = add_new_ports(
        path, ports, {8: "Fort-de-France", 9: "Lahaina", 10: "Nice"}, geo
    )
    assert [p.country for p in added] == ["Martinique", "Hawaii", "France"]
    assert [p.country for p in load_ports(path).all() if p.id >= 8] == [
        "Martinique",
        "Hawaii",
        "France",
    ]


def test_a_port_in_a_territory_stores_the_territory_its_name_gives(tmp_path):
    path, ports = _ports(tmp_path)
    geo = FakeGeocoder(
        {"Hilo, Hawaii, HI": Place(19.7, -155.1, "Hilo", "United States")}
    )
    added = add_new_ports(path, ports, {8: "Hilo, Hawaii, HI"}, geo)
    assert added[0].country == "Hawaii"


def test_a_country_comes_from_the_name_even_when_the_geocoder_finds_nothing(tmp_path):
    path, ports = _ports(tmp_path)
    added = add_new_ports(
        path, ports, {8: "Brodick, Scotland (Expedition Cruising)"}, FakeGeocoder({})
    )
    assert added[0].country == "United Kingdom"
    assert load_ports(path).get(8).lat is None


def test_known_ids_and_aliases_are_never_geocoded(tmp_path):
    path, ports = _ports(tmp_path)
    geo = FakeGeocoder({})
    assert add_new_ports(path, ports, {1: "a", 2: "b", 3: "c"}, geo) == []
    assert geo.asked == []


REACH = """\
[ports.10]
name = "Southampton"
lat = 50.90
lon = -1.40
source = "hand"
checked = true

[ports.11]
name = "Le Havre"
lat = 49.49
lon = 0.11
source = "hand"
checked = true

[ports.12]
name = "Barcelona"
lat = 41.38
lon = 2.17
source = "hand"
checked = true

[ports.13]
name = "Le Havre (alias)"
source = "hand"
checked = true
alias_of = 11

[ports.14]
name = "Nowhere"
source = "none"
checked = true
"""


def test_reach_lists_ports_within_great_circle_km_nearest_first(tmp_path):
    _, ports = _ports(tmp_path, REACH)
    near = ports.within_reach(10, 200)
    assert [(p, round(km)) for p, km in near] == [(10, 0), (11, 190)]
    assert [p for p, _ in ports.within_reach(10, 2000)] == [10, 11, 12]


def test_reach_zero_unlisted_and_coordless_ports_chain_only_on_themselves(tmp_path):
    _, ports = _ports(tmp_path, REACH)
    assert ports.within_reach(10, 0) == [(10, 0.0)]
    assert ports.within_reach(14, 5000) == [(14, 0.0)]
    assert ports.within_reach(99, 5000) == [(99, 0.0)]


def test_reach_resolves_aliases(tmp_path):
    _, ports = _ports(tmp_path, REACH)
    assert [p for p, _ in ports.within_reach(13, 200)] == [11, 10]


def test_read_ports_gives_the_file_or_its_problem(tmp_path):
    assert read_ports(None) == (None, None)
    ports, problem = read_ports(tmp_path / "missing.toml")
    assert problem is None
    assert ports is not None
    assert ports.all() == []
    bad = tmp_path / "ports.toml"
    bad.write_text("[ports.1]\n")
    assert read_ports(bad)[0] is None
    assert (read_ports(bad)[1] or "").startswith("ports.toml:")


def test_port_name_and_merge_aliases_work_without_ports():
    assert (merge_aliases(None, 7), port_name(None, 7)) == (7, "7")
    ports = Ports(
        [
            Port(8, "Seward", None, None, "x", True),
            Port(9, "S", None, None, "x", True, alias_of=8),
        ]
    )
    assert (merge_aliases(ports, 9), port_name(ports, 9)) == (8, "Seward")


COUNTRIES = """\
[ports.1]
name = "Sydney, Australia"
country = "Australia"
[ports.2]
name = "Perth (Fremantle), Australia"
country = "Australia"
[ports.3]
name = "Auckland, New Zealand"
country = "New Zealand"
[ports.4]
name = "Fremantle"
alias_of = 2
[ports.5]
name = "Somewhere"
"""


def test_a_country_is_read_matched_without_case_and_aliases_inherit_it(tmp_path):
    _, ports = _ports(tmp_path, COUNTRIES)
    assert ports.get(4).country == "Australia"
    assert ports.in_country("australia") == [1, 2]
    assert ports.in_country(" New Zealand ") == [3]
    assert ports.in_country("Peru") == []
    assert ports.countries() == ["Australia", "New Zealand"]
    assert [p.id for p in ports.missing_country()] == [5]


def test_a_blank_country_is_an_error(tmp_path):
    path = tmp_path / "ports.toml"
    path.write_text('[ports.5]\nname = "x"\ncountry = ""\n')
    with pytest.raises(PortsError, match=r"ports\.5: country"):
        load_ports(path)


def test_every_seeded_port_has_a_country_and_aliases_have_none_of_their_own():
    ports = load_ports(REPO / "ports.toml")
    assert ports.missing_country() == []
    assert ports.in_country("Australia")
    assert set(ports.in_country("Australia")).isdisjoint(
        ports.in_country("New Zealand")
    )
