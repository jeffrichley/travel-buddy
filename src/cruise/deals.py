"""Telling apart listed deals that would otherwise look the same.

A FastDeal # is a Sailing, and one ship, date, start Port and length can be sold as
several: they differ in end Port, package or price. Where a list would show two of them
alike, add the end Port, and the FastDeal # when the ends match too.
"""

from collections import Counter
from collections.abc import Hashable, Sequence


def tell_apart(
    deals: Sequence[tuple[Hashable, str, int]], *, shows_end: bool = False
) -> list[str]:
    """The text to add after each listed deal so no two look the same.

    Args:
        deals: Per listed deal: what the list shows of it (anything hashable, without
            the end Port), its end Port name, and its FastDeal #.
        shows_end: Whether the list already shows the end Port, so only the #
            can add anything.

    Returns:
        One suffix per deal, "" where the deal is already told apart.
    """
    seen = Counter(shown for shown, _, _ in deals)
    ending = Counter((shown, end) for shown, end, _ in deals)
    out: list[str] = []
    for shown, end, deal in deals:
        if seen[shown] == 1:
            out.append("")
        elif ending[(shown, end)] == 1:
            out.append("" if shows_end else f" · ends {end}")
        else:
            out.append(("" if shows_end else f" · ends {end}") + f" · #{deal}")
    return out
