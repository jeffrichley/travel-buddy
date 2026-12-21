"""A port's country, read from its own name, for when the geocoder finds none.

Site names carry it: "Lautoka, Fiji", "Brodick, Scotland (Expedition Cruising)". The
parts after the commas are tried from the last backwards against the countries
`ports.toml` already uses, plus `ALIASES` for the places a name gives instead of a
country. `ports.toml` stores a territory that is its own destination as its own country
(Faroe Islands, not Denmark), so a territory beats its parent when a name holds both.
"""

import re
from collections.abc import Iterable

# A name part (lowercase, brackets and compass words already dropped) to its country.
ALIASES = {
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

# Countries that a name may also give as the sovereign of a territory: the territory wins.
PARENTS = frozenset(
    {"Denmark", "United Kingdom", "New Zealand", "United States", "France", "Spain"}
)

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
