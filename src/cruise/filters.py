"""Post-parse Search filters and rate-type detection. Pure."""

from cruise.detail import RESIDENT, STANDARD
from cruise.ports import Ports, merge_aliases
from cruise.queries import Search
from cruise.ticker import TickerRow, is_resident, parse_status


def rate_type(row: TickerRow) -> str:
    """The row's rate type: resident when tagged "Resident Rate", else standard."""
    return RESIDENT if is_resident(row.status) else STANDARD


def keeps(search: Search, row: TickerRow, ports: Ports | None = None) -> bool:
    """Whether a parsed row passes the Search's post-parse filters (AND across them).

    Args:
        search: The Search.
        row: A parsed ticker row.
        ports: The Ports, to merge Port Aliases before comparing port ids; none merges.

    Returns:
        True when the row belongs in the Search's results. Sold Out rows fail unless the
        Search asks for them.
    """
    tags = parse_status(row.status)
    start = merge_aliases(ports, row.start_port_id)
    end = merge_aliases(ports, row.end_port_id)
    one = search.sailing
    checks = (
        one is None
        or (
            (row.ship_id, row.start_date, row.nights)
            == (one.ship, one.date, one.nights)
            and start == merge_aliases(ports, one.port)
        ),
        "sold-out" not in tags or search.include_sold_out,
        not search.one_way or start != end,
        not search.start_ports
        or start in {merge_aliases(ports, p) for p in search.start_ports},
        not search.end_ports
        or end in {merge_aliases(ports, p) for p in search.end_ports},
        search.min_nights is None or row.nights >= search.min_nights,
        search.max_nights is None or row.nights <= search.max_nights,
        not search.status or bool(tags.intersection(search.status)),
    )
    return all(checks) and _priced_ok(search, row)


def _priced_ok(search: Search, row: TickerRow) -> bool:
    price = row.price
    if search.max_price is not None and (price is None or price > search.max_price):
        return False
    if search.max_per_night is not None and (
        price is None or price / row.nights > search.max_per_night
    ):
        return False
    return search.min_discount is None or (
        row.discount_pct is not None and row.discount_pct >= search.min_discount
    )
