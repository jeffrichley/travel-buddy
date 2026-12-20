"""The site's region names: parsed from its region `<select>`, with a static copy.

Every ticker page carries the site's `<select name="r">` (`option value="9">Alaska`).
`SITE_REGIONS` is that list as of 2026-12-18; a test parses a saved page and checks the
two agree, so a change on the site shows up as a failing test, not a wrong label.
"""

import re
from html import unescape

_SELECT = re.compile(r'<select[^>]*name="r".*?</select>', re.S)
_OPTION = re.compile(r'<option value="(\d+)"[^>]*>([^<]*)')

SITE_REGIONS: dict[int, str] = {
    16: "Africa",
    9: "Alaska",
    31: "Alaska Cruise & Land Tour",
    36: "Antarctica",
    80: "Arctic",
    17: "Asia",
    49: "Asia Cruise & Land Tour",
    15: "Australia & New Zealand",
    48: "Australia & New Zealand Cruise & Land Tour",
    30: "Bahamas",
    84: "Baltic",
    18: "Bermuda",
    83: "British Isles",
    82: "Canary Islands",
    13: "Caribbean (All)",
    42: "Caribbean (Eastern)",
    43: "Caribbean (Southern)",
    44: "Caribbean (Western)",
    19: "Eastern Canada & New England",
    51: "Eastern Canada & New England Cruise & Land Tour",
    71: "Europe (All)",
    45: "Europe Cruise & Land Tour",
    68: "Galapagos",
    87: "Great Lakes",
    37: "Greek Islands",
    21: "Hawaii",
    88: "Indian Ocean",
    11: "Mediterranean (All)",
    91: "Mediterranean (Eastern)",
    90: "Mediterranean (Western) & Atlantic Islands",
    22: "Mexico & Central America",
    33: "Middle East",
    24: "Northern Europe",
    86: "Northwest Passage",
    81: "Norway",
    39: "Pacific U.S. & Canada",
    27: "Pacific U.S. & Mexico",
    14: "Panama Canal",
    41: "Repositioning",
    25: "South America",
    47: "South America Cruise & Land Tour",
    89: "Southeast Asia Islands",
    50: "Tahiti & South Pacific Islands",
    26: "Transatlantic",
    34: "Transpacific",
    10: "United States (excluding Alaska & Hawaii)",
    35: "World",
}


def parse_region_names(html: str) -> dict[int, str]:
    """The region id -> name pairs in a page's region `<select>` ("All regions" left out).

    Args:
        html: A fetched page.

    Returns:
        The names, empty when the page has no region list.
    """
    select = _SELECT.search(html)
    if select is None:
        return {}
    return {
        int(value): unescape(name).strip()
        for value, name in _OPTION.findall(select.group(0))
        if int(value) != 0
    }


def region_name(region_id: int | None) -> str:
    """A region's name: the site's, else "Region N", else "Unknown region" for None."""
    if region_id is None:
        return "Unknown region"
    return SITE_REGIONS.get(region_id, f"Region {region_id}")
