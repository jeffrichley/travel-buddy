"""A port's country, read from its own name, for when the geocoder finds none.

Site names carry it: "Lautoka, Fiji", "Brodick, Scotland (Expedition Cruising)". The
parts after the commas are tried from the last backwards against the countries
`ports.toml` already uses, plus `ALIASES` for the places a name gives instead of a
country. `ports.toml` stores a territory that is its own destination as its own country
(Faroe Islands, not Denmark), so a territory beats its parent when a name holds both.
"""

import re
import unicodedata
from collections.abc import Iterable

# A name part (lowercase, brackets and compass words already dropped) to its country.
ALIASES = {
    "hi": "Hawaii",
    "pitcairn island": "Pitcairn Islands",
    "st. helier": "Jersey",
    "society islands": "French Polynesia",
    "tuamotu islands": "French Polynesia",
    "marquesas": "French Polynesia",
    "solomons": "Solomon Islands",
    "nunavut": "Canada",
    "nl": "Canada",
    "scotland": "United Kingdom",
    "england": "United Kingdom",
    "wales": "United Kingdom",
    "northern ireland": "United Kingdom",
    "uk territory": "United Kingdom",
    "chilean dependency": "Chile",
    "chilean fjords at sea": "Chile",
    "cape horn": "Chile",
    "spanish territory": "Spain",
    "south shetland islands": "Antarctica",
    "antarctic peninsula": "Antarctica",
    "st. helena": "Saint Helena",
    "reunion island": "Reunion",
    "south georgia island": "South Georgia",
    "cape verde islands": "Cape Verde",
    "nevis": "Saint Kitts and Nevis",
    "pohnpei": "Federated States of Micronesia",
    "papua province": "Indonesia",
    "west papua province": "Indonesia",
    "n. marianas islands": "Northern Mariana Islands",
    "scoresbysund fjord system": "Greenland",
    "fury and hecla strait": "Canada",
    "canada high arctic": "Canada",
}

# Each sovereign to the territories `ports.toml` stores as their own country: the place
# people name, never the ruler (`country:France` leaves out Martinique). Integral regions
# stay with their sovereign: Corsica, the Canaries, the Azores, Madeira, Svalbard.
TERRITORIES = {
    "United States": (
        "Hawaii",
        "Puerto Rico",
        "Guam",
        "US Virgin Islands",
        "American Samoa",
        "Northern Mariana Islands",
    ),
    "France": (
        "French Polynesia",
        "New Caledonia",
        "Martinique",
        "Guadeloupe",
        "French Guiana",
        "Reunion",
        "Mayotte",
        "Saint Barthelemy",
        "Saint Martin",
        "Saint Pierre and Miquelon",
        "Wallis and Futuna",
    ),
    "United Kingdom": (
        "Bermuda",
        "Gibraltar",
        "Cayman Islands",
        "Falkland Islands",
        "Saint Helena",
        "Pitcairn Islands",
        "Jersey",
        "Guernsey",
        "Isle of Man",
        "Anguilla",
        "Montserrat",
        "British Virgin Islands",
        "Turks and Caicos Islands",
    ),
    "Denmark": ("Greenland", "Faroe Islands"),
    "Netherlands": ("Aruba", "Curacao", "Sint Maarten", "Bonaire"),
    "Australia": ("Norfolk Island",),
    "New Zealand": ("Cook Islands", "Niue"),
}

# The sovereigns a name may also give: the territory wins over them.
PARENTS = frozenset(TERRITORIES) | {"Spain"}
_SOVEREIGN_OF = {t: s for s, ts in TERRITORIES.items() for t in ts}

# Other spellings a geocoder uses for those territories (accents already dropped).
_SPELLINGS = {
    "la reunion": "Reunion",
    "guyane": "French Guiana",
    "polynesie francaise": "French Polynesia",
    "nouvelle-caledonie": "New Caledonia",
    "saint-barthelemy": "Saint Barthelemy",
    "saint-martin": "Saint Martin",
    "saint-pierre-et-miquelon": "Saint Pierre and Miquelon",
    "wallis-et-futuna": "Wallis and Futuna",
    "united states virgin islands": "US Virgin Islands",
    "u.s. virgin islands": "US Virgin Islands",
    "bermuda islands": "Bermuda",
}

_BRACKETS = re.compile(r"\([^)]*\)")
_COMPASS = re.compile(
    r"^(?:north|south|east|west|northeast|northwest|southeast|southwest"
    r"|northern|southern|eastern|western)\s+(?=\S)"
)


def country_from_name(name: str, known: Iterable[str]) -> str | None:
    """The country a port's own name gives, or None.

    Args:
        name: The site's port name, e.g. "Staffa, Scotland (Expedition Cruising)".
        known: The country names in use (those already in `ports.toml`).

    Returns:
        A country from `known` or `ALIASES`; None when no part of the name is one.
    """
    countries = {c.casefold(): c for c in known}
    found: list[str] = []
    for part in reversed(_BRACKETS.sub("", name).split(",")):
        text = " ".join(part.split()).casefold()
        for key in (text, _COMPASS.sub("", text)):
            country = ALIASES.get(key) or countries.get(key)
            if country is not None:
                found.append(country)
                break
    for country in found:
        if country not in PARENTS:
            return country
    return found[0] if found else None


def _plain(text: str) -> str:
    """`text` lowercase, accents dropped, spaces single."""
    bare = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return " ".join(bare.split()).casefold()


def place_country(
    country: str | None, region: str | None, name: str, known: Iterable[str]
) -> str | None:
    """The country to store: the territory, not its sovereign, when the port is in one.

    The geocoder's own state or region field names a territory first (Nominatim answers
    country "France", state "Martinique"); failing that the port's name may.

    Args:
        country: What the geocoder gave as the country, if anything.
        region: The geocoder's state or region for the place, if any.
        name: The site's port name.
        known: The country names in use (those already in `ports.toml`).

    Returns:
        The territory when `country` is a sovereign holding one the place is in; else
        `country`, or the name's country when the geocoder gave none.
    """
    if not country:
        return country_from_name(name, known)
    if country not in TERRITORIES:
        return country
    owned = {_plain(t): t for t in TERRITORIES[country]}
    if region:
        key = _plain(region)
        territory = owned.get(key)
        if territory is None and key in _SPELLINGS:
            territory = owned.get(_plain(_SPELLINGS[key]))
        if territory:
            return territory
    named = country_from_name(name, known)
    if named is not None and _SOVEREIGN_OF.get(named) == country:
        return named
    return country
