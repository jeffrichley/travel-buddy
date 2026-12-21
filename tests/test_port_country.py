"""`country_from_name`: a port's country from its name, checked on the real file."""

from pathlib import Path

import pytest

from cruise.port_country import TERRITORIES, country_from_name, place_country
from cruise.ports import load_ports

REPO = Path(__file__).parent.parent

# (name, country) of the 112 ports #7 filled by hand after the geocoder found none.
FILLED_BY_HAND = [
    ("Bora Bora, Society Islands", "French Polynesia"),
    ("Easter Island, Chilean dependency", "Chile"),
    ("Gibraltar, UK Territory", "Gibraltar"),
    ("Huahine, Society Islands", "French Polynesia"),
    ("Moorea, Society Islands", "French Polynesia"),
    ("Philippines (Kalanggaman Private Island)", "Philippines"),
    ("Ceuta, Spanish Territory", "Spain"),
    ("Torshavn, Faroe Islands, Denmark", "Faroe Islands"),
    ("King's Wharf, Bermuda", "Bermuda"),
    ("Raiatea, Society Islands", "French Polynesia"),
    ("Fakarava, Tuamotu Islands", "French Polynesia"),
    ("Staffa, Scotland (Expedition Cruising)", "United Kingdom"),
    ("St. Helena, UK Territory", "Saint Helena"),
    ("Mayotte, Comoro Islands", "Mayotte"),
    ("Pointe des Galets, Reunion Island", "Reunion"),
    ("Nevis, British West Indies", "Saint Kitts and Nevis"),
    ("Kao-hsiung, Taiwan", "Taiwan"),
    ("Cape Horn (Scenic Cruising)", "Chile"),
    ("Aitutaki Atoll, Cook Islands", "Cook Islands"),
    ("Niue Island, Niue, New Zealand", "Niue"),
    ("Palmerston Atoll, Cook Islands", "Cook Islands"),
    ("Saipan, N. Marianas Islands, U.S. Territory", "Northern Mariana Islands"),
    ("Rangiroa, Society Islands", "French Polynesia"),
    ("Ha'apai Group, Tonga", "Tonga"),
    ("Kadavu Group, Fiji", "Fiji"),
    ("Kapingamarangi Atoll, Pohnpei", "Federated States of Micronesia"),
    ("South Georgia Island (Expedition Cruising)", "South Georgia"),
    ("Antarctic Peninsula (Expedition Cruising)", "Antarctica"),
    ("Szcsecin, Poland", "Poland"),
    ("Ronne, Bornholm Island, Denmark", "Denmark"),
    ("Svalbard Archipelago, Norway (Expedition Cruising)", "Norway"),
    ("Lundy, England (Expedition Cruising)", "United Kingdom"),
    ("Commonwealth Bay, Antarctica (Expedition Cruising)", "Antarctica"),
    ("Ghizo Island, Solomons", "Solomon Islands"),
    ("Jayapura, Papua Province, Indonesia", "Indonesia"),
    ("Kennedy Island, Solomons", "Solomon Islands"),
    ("Santa Ana Island, Solomons", "Solomon Islands"),
    ("South Shetland Islands (Expedition Cruising)", "Antarctica"),
    ("Lofoten Islands, Norway", "Norway"),
    ("PIO X Glacier, Chile (Expedition Cruising)", "Chile"),
    ("Brodick, Scotland (Expedition Cruising)", "United Kingdom"),
    ("Tasiilaq, Greenland (Expedition Cruising)", "Greenland"),
    ("Qikiqtarjuaq, Nunavut, Canada (Expedition Cruising)", "Canada"),
    ("Champagne Bay, Vanuatu", "Vanuatu"),
    ("Klaksvik, Faroe Islands, Denmark", "Faroe Islands"),
    ("St. Vincent, Cape Verde Islands", "Cape Verde"),
    ("Marovo Lagoon, Vangunu Islands, Solomon Islands", "Solomon Islands"),
    ("Chilean Fjords At Sea", "Chile"),
    ("Kimberley Coast, Australia (Whirlpool Passage)", "Australia"),
    ("Lamalera Village, Lomblen Island, Indonesia", "Indonesia"),
    ("Isabella Bay, Nunavut, Canada (Expedition Cruising)", "Canada"),
    ("Levuka, Ovalau, Fiji", "Fiji"),
    ("Kalabahi (Takpala), Indonesia", "Indonesia"),
    ("Kepez (Troy & Gallipoli), Turkey", "Turkey"),
    ("Alcudia, Majorca, Spain", "Spain"),
    ("Garibaldi Fjord, Chile", "Chile"),
    ("Ocean Cay Marine Reserve, Bahamas", "Bahamas"),
    ("Cambridge Bay, Nunavut, Canada (Expedition Cruising)", "Canada"),
    ("Hvalsey, Greenland (Expedition Cruising)", "Greenland"),
    ("Northeast Greenland National Park, Greenland (Expedition Cruising)", "Greenland"),
    ("Evighedsfjord, Greenland (Expedition Cruising)", "Greenland"),
    ("Scoresbysund Fjord System (Expedition Cruising)", "Greenland"),
    ("Qassiarsuk, Greenland (Expedition Cruising)", "Greenland"),
    ("Lady Franklin Island, Nunavut, Canada (Expedition Cruising)", "Canada"),
    ("Lower Savage Islands, Nunavut, Canada (Expedition Cruising)", "Canada"),
    ("Monumental Island, Nunavut, Canada (Expedition Cruising)", "Canada"),
    ("Nightingale Island, St. Helena, UK Territory", "Saint Helena"),
    ("Torngat Mountains National Park, NL, Canada (Expedition Cruising)", "Canada"),
    ("Resolution Island, Nunavut, Canada (Expedition Cruising)", "Canada"),
    ("Disko Bay, Ilulissat, Greenland", "Greenland"),
    ("Baffin Island, Nunavut, Canada (Expedition Cruising)", "Canada"),
    ("Saglek Fjord, NL, Canada (Expedition Cruising)", "Canada"),
    ("Nachvak Fjord, Canada (Expedition Cruising)", "Canada"),
    ("Tristan da Cunha, St. Helena, UK Territory", "Saint Helena"),
    ("Pangnirtung, Nunavut, Canada (Expedition Cruising)", "Canada"),
    ("Eastern Greenland (Expedition Cruising)", "Greenland"),
    ("Ittoqqortoormiit (Constable Point), Greenland", "Greenland"),
    ("Skomer Island, United Kingdom (Expedition Cruising)", "United Kingdom"),
    ("Kilronan, Aaron Islands, Ireland", "Ireland"),
    ("Ellesmere Island, Canada (Expedition Cruising)", "Canada"),
    ("San Luis, Capul Island, Philippines", "Philippines"),
    ("Prince Christian Sound, Greenland (Expedition Cruising)", "Greenland"),
    ("Dynjandi, Iceland (Expedition Cruising)", "Iceland"),
    ("Melilla, Spanish Territory", "Spain"),
    ("Copinsay Island, Scotland (Expedition Cruising)", "United Kingdom"),
    ("Kerama-Shoto Islands, Japan", "Japan"),
    ("Fury and Hecla Strait (Expedition Cruising)", "Canada"),
    ("Canada High Arctic (Northwest Passage) (Expedition Cruising)", "Canada"),
    ("Southern Greenland (Expedition Cruising)", "Greenland"),
    ("Rathlin Island, Northern Ireland (Expedition Cruising)", "United Kingdom"),
    ("Motu Mahaea, Taha'a, Society Islands", "French Polynesia"),
    ("Falkland Islands (Expedition Cruising)", "Falkland Islands"),
    ("Juan Fernandez, Chile (Expedition Cruising)", "Chile"),
    ("Faroe Islands, Denmark (Expedition Cruising)", "Faroe Islands"),
    ("Anaa, Tuamotu Islands, French Polynesia", "French Polynesia"),
    ("Runavik, Faroe Islands, Denmark", "Faroe Islands"),
    ("Kekerton Island, Nunavut, Canada", "Canada"),
    ("Kokas, West Papua Province, Indonesia", "Indonesia"),
    ("Manokwari, West Papua Province, Indonesia", "Indonesia"),
    ("Northwest Greenland (Expedition Cruising)", "Greenland"),
    ("Shetland Islands, Scotland (Expedition Cruising)", "United Kingdom"),
    ("Cenderawasih Bay, Indonesia (Expedition Cruising)", "Indonesia"),
    ("Indian Harbour, NL, Canada (Expedition Cruising)", "Canada"),
    ("Umiivik Bay, Greenland (Expedition Cruising)", "Greenland"),
    ("Kangikitsok, Greenland (Expedition Cruising)", "Greenland"),
    ("Koh Naka Noi, Thailand", "Thailand"),
    ("Erik Harbour, Nunavut, Canada (Expedition Cruising)", "Canada"),
    ("Diana Island, Nunavut, Canada (Expedition Cruising)", "Canada"),
    ("Dymond Islands, Nunavut, Canada (Expedition Cruising)", "Canada"),
    ("Isle Royale, French Guiana", "French Guiana"),
    ("Cap Wolstenholme, Nunavut, Canada", "Canada"),
    ("Reine, Lofoten Islands, Norway", "Norway"),
]


@pytest.fixture(scope="module")
def ports():
    return load_ports(REPO / "ports.toml")


@pytest.mark.parametrize(("name", "country"), FILLED_BY_HAND)
def test_the_name_alone_gives_the_country_a_person_chose(ports, name, country):
    assert country_from_name(name, ports.countries()) == country


# Ports whose stored country the name disagrees with, by port name: (stored, from the
# name). Real oddities only, each with its reason; a sovereign stored for a territory is
# never one (fix the data). None today.
ODDITIES: dict[str, tuple[str, str]] = {}


def test_every_stored_country_that_its_name_states_agrees_with_the_name(ports):
    """Ports whose name yields a country store that one, bar the documented oddities."""
    known = ports.countries()
    disagree = {
        p.name: (p.country, derived)
        for p in ports.all()
        if p.alias_of is None
        and (derived := country_from_name(p.name, known)) is not None
        and derived != p.country
    }
    assert disagree == ODDITIES


def test_no_port_stores_a_sovereign_for_a_place_in_one_of_its_territories(ports):
    """The rule of #14, over the whole file: the place people name, not the ruler."""
    known = ports.countries()
    wrong = {
        p.name: (p.country, place)
        for p in ports.all()
        if p.alias_of is None
        and p.country in TERRITORIES
        and (place := place_country(p.country, None, p.name, known)) != p.country
    }
    assert wrong == {}


def test_territories_are_countries_of_their_own_never_the_sovereigns_in_the_file(
    ports,
):
    stored = set(ports.countries())
    overlap = {t for ts in TERRITORIES.values() for t in ts} & set(TERRITORIES)
    assert overlap == set()
    for sovereign, territories in TERRITORIES.items():
        for territory in territories:
            assert territory != sovereign
            if territory in stored:
                assert ports.in_country(territory)
    assert {"Hawaii", "French Polynesia", "Martinique", "Pitcairn Islands"} <= stored


def test_country_hawaii_is_every_hawaii_port(ports):
    assert ports.in_country("Hawaii") == [291, 295, 336, 337, 730]
    assert ports.in_country("hawaii") == ports.in_country("Hawaii")


def test_country_france_leaves_out_the_overseas_places(ports):
    france = set(ports.in_country("France"))
    overseas = {
        pid
        for territory in TERRITORIES["France"]
        for pid in ports.in_country(territory)
    }
    assert france and overseas
    assert france.isdisjoint(overseas)
    assert {139, 339, 467, 541, 1187} <= overseas
    assert 235 not in france  # St. Vincent was geocoded into the Pyrenees


def test_an_overseas_port_is_stored_as_its_own_place(ports):
    own = {
        139: "Martinique",
        339: "French Guiana",
        460: "French Polynesia",
        541: "New Caledonia",
        637: "American Samoa",
        921: "Pitcairn Islands",
        2252: "Jersey",
        2309: "Norfolk Island",
        32: "Bonaire",
    }
    assert {pid: ports.get(pid).country for pid in own} == own


def test_a_name_with_no_country_in_it_gives_none():
    assert country_from_name("Atlantis", ["Fiji"]) is None
    assert country_from_name("Seattle, WA", ["Fiji"]) is None


def test_only_known_countries_and_aliases_are_matched():
    assert country_from_name("Lautoka, Fiji", ["Fiji"]) == "Fiji"
    assert country_from_name("Lautoka, Fiji", ["Tonga"]) is None
    assert country_from_name("Staffa, Scotland", []) == "United Kingdom"


def test_a_territory_beats_its_parent_wherever_they_sit_in_the_name():
    known = ["Denmark", "Faroe Islands"]
    assert (
        country_from_name("Torshavn, Faroe Islands, Denmark", known) == "Faroe Islands"
    )
    assert (
        country_from_name("Torshavn, Denmark, Faroe Islands", known) == "Faroe Islands"
    )


KNOWN = [
    "France",
    "French Polynesia",
    "Hawaii",
    "Martinique",
    "United States",
    "Denmark",
    "Greenland",
]


@pytest.mark.parametrize(
    ("country", "region", "name", "expected"),
    [
        ("France", "Martinique", "Fort-de-France", "Martinique"),
        ("France", "La Réunion", "Saint-Denis", "Reunion"),
        ("France", "Polynésie française", "Papeete", "French Polynesia"),
        ("France", "Nouvelle-Calédonie", "Noumea", "New Caledonia"),
        ("United States", "Hawaii", "Lahaina", "Hawaii"),
        ("United States", "Puerto Rico", "Ponce", "Puerto Rico"),
        ("Denmark", "Capital Region", "Copenhagen, Denmark", "Denmark"),
        ("United States", "Hawaii", "Hilo, Hawaii, HI", "Hawaii"),
        ("United States", "Alaska", "Juneau, AK", "United States"),
        ("France", "Corsica", "Ajaccio, Corsica, France", "France"),
        ("France", None, "Hanavave, French Polynesia", "French Polynesia"),
        ("United States", None, "Kona, Hawaii, HI", "Hawaii"),
        ("Netherlands", None, "Kralendijk, Bonaire", "Bonaire"),
        ("Fiji", "Western", "Lautoka, Fiji", "Fiji"),
        (None, None, "Hilo, Hawaii, HI", "Hawaii"),
        (None, None, "Atlantis", None),
    ],
)
def test_a_port_in_a_territory_is_stored_as_the_territory(
    country, region, name, expected
):
    assert place_country(country, region, name, [*KNOWN, "Bonaire"]) == expected


def test_a_name_that_gives_another_country_does_not_override_the_geocoder():
    assert place_country("France", None, "Bern, Switzerland", ["Switzerland"]) == (
        "France"
    )


def test_every_alias_that_names_a_territory_is_one_the_table_knows():
    from cruise.port_country import ALIASES

    owned = {t for ts in TERRITORIES.values() for t in ts}
    # An alias is a country or a territory; a territory must be in TERRITORIES.
    for value in ALIASES.values():
        if value in {"Hawaii", "Jersey", "Pitcairn Islands", "French Polynesia"}:
            assert value in owned
