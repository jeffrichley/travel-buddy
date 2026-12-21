"""Terminal output: rich renderables built from store results. No I/O here."""

from datetime import date

from rich.console import Console, ConsoleOptions, RenderResult
from rich.table import Table
from rich.text import Text

from cruise.deals import tell_apart
from cruise.detail import Package
from cruise.journey import Departure, Journey
from cruise.repository import Firing, Match
from cruise.watches import condition_label


def sailings_table(title: str, matches: list[Match]) -> Table:
    """A table of a Search's Sailings, in the order given (cheapest first).

    Args:
        title: The Search name.
        matches: The Sailings to show.

    Returns:
        A rich table: date, nights, line / ship, route, class, price, per night, status.
    """
    table = Table(title=f"{title}: {len(matches)} Sailings", title_justify="left")
    table.add_column("Date", no_wrap=True)
    table.add_column("Nts", justify="right")
    table.add_column("Line / ship")
    table.add_column("From -> to")
    table.add_column("Class")
    table.add_column("Price", justify="right")
    table.add_column("Per night", justify="right")
    table.add_column("Status")
    # The route is shown, so only deals with the same ends too need their #.
    marks = tell_apart(
        [
            (
                (m.start_date, m.nights, m.ship_name, m.start_port_name, m.cabin_class),
                m.end_port_name,
                m.fastdeal or 0,
            )
            for m in matches
        ],
        shows_end=True,
    )
    for m, mark in zip(matches, marks, strict=True):
        table.add_row(
            f"{m.start_date:%b} {m.start_date.day}, {m.start_date.year}",
            str(m.nights),
            f"{m.line} / {m.ship_name}",
            f"{m.start_port_name} -> {m.end_port_name}{mark}",
            m.cabin_class,
            f"${m.price:,}",
            f"${m.per_night:,.0f}",
            " ".join(t for t in (m.status_tags, _cruisetour(m.package)) if t),
        )
    return table


RESIDENCY_NOTE = "may need residency proof"


def _cruisetour(package: Package | None) -> str:
    return package.label if package is not None else ""


def _marks(firings: list[Firing]) -> list[str]:
    """What tells two Firings of look-alike deals apart (end Port, then FastDeal #)."""
    return tell_apart(
        [
            (
                (
                    f.watch,
                    f.condition,
                    f.ship_name,
                    f.start_date,
                    f.nights,
                    f.cabin_class,
                ),
                f.end_port_name,
                f.fastdeal,
            )
            for f in firings
        ]
    )


def _residency(f: Firing) -> str:
    return f" ({RESIDENCY_NOTE})" if f.resident else ""


def earlier_note(f: Firing) -> str:
    """What follows a drop that only returns to an earlier price, else ""."""
    if f.earlier is None:
        return ""
    day = f"{f.earlier.day:%b} {f.earlier.day.day}"
    return f" (was ${f.earlier.price:,} on {day})"


_NOTICE_LINES = 3


def fired_notice(firings: list[Firing]) -> tuple[str, str]:
    """The title and text of the notification for a run's Firings.

    One line per Sailing and price, however many conditions it met; the rest are counted.
    """
    lines = list(
        dict.fromkeys(
            f"{f.ship_name} {f.start_date:%b} {f.start_date.day}, {f.start_date.year},"
            f" {f.cabin_class}: ${f.price:,}{_residency(f)}" + earlier_note(f)
            for f in firings
        )
    )
    more = len(lines) - _NOTICE_LINES
    noun = "alert" if len(lines) == 1 else "alerts"
    return (
        f"Cruise: {len(lines)} new price {noun}",
        "\n".join(
            [*lines[:_NOTICE_LINES], *([f"and {more} more"] if more > 0 else [])]
        ),
    )


def _fired_cells(f: Firing, mark: str = "") -> list[str]:
    price = f"${f.price:,}" + (" (again)" if f.again else "")
    when = f"{f.start_date:%b} {f.start_date.day}, {f.start_date.year}"
    return [
        f.watch,
        f"{f.ship_name} · {when} · {f.nights}n · {f.cabin_class}{_residency(f)}{mark}"
        + (f" [{_cruisetour(f.package)}]" if _cruisetour(f.package) else ""),
        condition_label(f.condition) + earlier_note(f),
        price,
        f"${f.per_night:,.0f}",
    ]


def fired_table(firings: list[Firing]) -> Table:
    """The Fired table: Watch, Sailing, condition, price, per night; "again" tagged.

    Args:
        firings: This run's Firings.

    Returns:
        A rich table.
    """
    table = Table(title=f"Fired this run: {len(firings)}", title_justify="left")
    table.add_column("Watch")
    table.add_column("Sailing")
    table.add_column("Condition")
    table.add_column("Price", justify="right")
    table.add_column("Per night", justify="right")
    for f, mark in zip(firings, _marks(firings), strict=True):
        table.add_row(*_fired_cells(f, mark))
    return table


def still_firing_lines(still: list[Firing]) -> list[str]:
    """One quiet line per series whose condition still holds."""
    return [
        "Still firing: " + " | ".join([*_fired_cells(f, mark)[:3], f"${f.price:,}"])
        for f, mark in zip(still, _marks(still), strict=True)
    ]


def _day(value: date) -> str:
    return f"{value:%b} {value.day}, {value.year}"


def _leg_notes(leg: Departure) -> list[str]:
    """What a Sailing line leaves out: a Resident Rate and its standard price, a Cruisetour."""
    notes: list[str] = []
    if leg.resident:
        standard = f", standard ${leg.standard_price:,}" if leg.standard_price else ""
        notes.append(f"resident rate{standard}; {RESIDENCY_NOTE}")
    if leg.package is not None and leg.package.is_cruisetour:
        notes.append(f"[{leg.package.label}]")
    if leg.met:
        notes.append(f"must-visit met at port of call: {'; '.join(leg.met)}")
    return notes


def _pack(items: list[str], sep: str, first: str, rest: str, width: int) -> list[Text]:
    """Lines of whole items: a line breaks only between items, never inside one.

    A single item wider than a line is left whole (the console folds it as a last resort).
    """
    lines: list[str] = []
    current = first
    fresh = True
    for item in items:
        joined = item if fresh else sep + item
        if not fresh and len(current) + len(joined) > width:
            lines.append(current.rstrip())
            current, fresh = rest + item, False
            continue
        current += joined
        fresh = False
    lines.append(current.rstrip())
    return [Text(line) for line in lines]


def _transfer_lines(km: float, left: str, reached: str, width: int) -> list[Text]:
    """A Transfer's own line: its km and the two Ports."""
    cells = [f"Transfer {km:.0f} km", f"{left} > {reached}"]
    return _pack(cells, "  ", "  ", "      ", width)


def _split(journey: Journey) -> str:
    """The Sailings and ashore parts of a total, when days ashore cost anything."""
    if not journey.ashore_cost:
        return ""
    return f" (${journey.sailings_cost:,} sailings + ${journey.ashore_cost:,} ashore)"


class JourneysView:
    """Ranked Journeys as text blocks that fit the terminal.

    Per Journey: a summary line (rank, total, per night, nights, days ashore, dates,
    Transfer km), then one indented line per Sailing (date, its Ports, nights, price,
    line / ship), with Resident Rate and Cruisetour notes beneath. A Transfer has its own
    line where it happens. Lines break only between values, so no value wraps into slivers.
    """

    def __init__(self, title: str, journeys: list[Journey]) -> None:
        """Hold what to render: the title and the ranked Journeys."""
        self.title = title
        self.journeys = journeys

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        """Render at the console's width."""
        width = options.max_width
        yield Text(f"{self.title}: {len(self.journeys)} Journeys")
        for rank, journey in enumerate(self.journeys, start=1):
            yield Text("")
            head = [
                f"#{rank}",
                f"${journey.cost:,} total" + _split(journey),
                f"${journey.cost_per_night:,.0f}/night",
                f"{journey.nights} nts",
                "ashore " + (", ".join(str(d) for d in journey.days_ashore) or "-"),
                f"{_day(journey.first_departure)} -> {_day(journey.arrival)}",
            ]
            if journey.transfer_km:
                head.append(f"Transfer {journey.transfer_km:.0f} km")
            yield from _pack(head, "  ", "", "    ", width)
            for leg in journey.legs:
                if leg.transfer_km:
                    yield from _transfer_lines(
                        leg.transfer_km, leg.transfer_from, leg.start_port_name, width
                    )
                cells = [
                    _day(leg.depart),
                    f"{leg.start_port_name} > {leg.end_port_name}",
                    f"{leg.nights} nts",
                    f"${leg.price:,} {leg.cabin}".rstrip(),
                    f"{leg.line} / {leg.ship_name}",
                ]
                yield from _pack(cells, "  ", "  ", "      ", width)
                notes = _leg_notes(leg)
                if notes:
                    yield from _pack(notes, "  ", "      ", "      ", width)
            if journey.end_transfer_km:
                yield from _transfer_lines(
                    journey.end_transfer_km,
                    journey.legs[-1].end_port_name,
                    journey.end_name,
                    width,
                )


def journeys_view(title: str, journeys: list[Journey]) -> JourneysView:
    """Ranked Journeys, in the order given, laid out for a narrow terminal.

    Args:
        title: What was searched.
        journeys: The Journeys to show, best first.

    Returns:
        A rich renderable (see `JourneysView`).
    """
    return JourneysView(title, journeys)
