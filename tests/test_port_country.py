"""`country_from_name`: a port's country from its name, checked on the real file."""

from pathlib import Path

import pytest

from cruise.port_country import country_from_name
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


# Stored countries the name disagrees with, by port name: (stored, from the name).
# Most were geocoded before this rule: Nominatim names the sovereign (France) where the
# hand-filled ports of #7 name the territory. Either reads as a country: `country:France`
# finds the first, `country:French Polynesia` the second. Unifying them is a data
# decision for ports.toml, not for the parser, which falls back only when the geocoder
# is silent.
SOVEREIGN_STORED = {
    "Martinique": ("France", "Martinique"),
    "Hilo, Hawaii, HI": ("United States", "Hawaii"),
    "Kona, Hawaii, HI": ("United States", "Hawaii"),
    "Devil's Island, French Guiana": ("France", "French Guiana"),
    "Hatiheu, Marquesas Islands, French Polynesia": ("France", "French Polynesia"),
    "Omoa, Marquesas Islands, French Polynesia": ("France", "French Polynesia"),
    "La Possession, Reunion Island": ("France", "Reunion"),
    "Pagan, N. Marianas Islands": ("United States", "Northern Mariana Islands"),
    "Hanavave, French Polynesia": ("France", "French Polynesia"),
    "Îles du Salut, French Guiana": ("France", "French Guiana"),
    "Tahuata, Marquesas Islands, French Polynesia": ("France", "French Polynesia"),
    "Tahanea, French Polynesia": ("France", "French Polynesia"),
}
# The geocoder got this one wrong (Pitcairn is not in Bangladesh); the name is right.
GEOCODER_WRONG = {
    "Pitcairn Island, UK Territory (Technical Stop)": ("Bangladesh", "United Kingdom"),
}


def test_every_stored_country_that_its_name_states_agrees_with_the_name(ports):
    """Ports whose name yields a country store that one, bar the listed exceptions."""
    known = ports.countries()
    disagree = {
        p.name: (p.country, derived)
        for p in ports.all()
        if p.alias_of is None
        and (derived := country_from_name(p.name, known)) is not None
        and derived != p.country
    }
    assert disagree == SOVEREIGN_STORED | GEOCODER_WRONG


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
