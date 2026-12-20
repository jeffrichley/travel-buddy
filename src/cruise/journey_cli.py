"""`cruise journey ...` commands. Mounted on the main app in `cli.py`."""

from datetime import date
from typing import TYPE_CHECKING, Annotated

import typer
from rich.console import Console

from cruise.journey import (
    DEFAULT_MIN_CONNECT,
    DEFAULT_RANK,
    objective_named,
)
from cruise.journey_find import (
    DEFAULT_END_REACH,
    DEFAULT_REACH,
    DEFAULT_START_REACH,
    DEFAULT_TOP,
    DEFAULT_VERIFY_AGE,
    MAX_VERIFY_AGE,
    catalog_notice,
)
from cruise.journey_verify import summary, verify_until_settled
from cruise.output import journeys_view
from cruise.ports import Ports, read_ports
from cruise.queries import QueryError
from cruise.repository import CHEAPEST
from cruise.saved_journeys import (
    InputError,
    SavedJourney,
    append_entry,
    check_cabin,
    describe_ports,
    resolve_ports,
    searcher,
    to_specs,
)
from cruise.session import Login, open_session
from cruise.store import queries_path
from cruise.tomlvals import parse_day

if TYPE_CHECKING:
    from cruise.cli import Deps

journey_app = typer.Typer(
    help="Find Journeys: chains of Sailings.", no_args_is_help=True
)


def _date(text: str, option: str) -> date:
    try:
        return parse_day(text)
    except ValueError as err:
        raise InputError(f"{option} must be YYYY-MM-DD, not {text!r}") from err


def _title(saved: SavedJourney, ports: Ports | None) -> str:
    start = describe_ports(
        saved.start, resolve_ports(str(saved.start), ports, "start"), ports
    )
    if saved.end is None or saved.end == "same":
        return f"{start} to {'anywhere' if saved.end is None else start}"
    end = resolve_ports(str(saved.end), ports, "end")
    return f"{start} to {describe_ports(saved.end, end, ports)}"


def _typed(text: str) -> int | str:
    """A Port as the user typed it: an id as a number, a name as text."""
    return int(text) if text.isdigit() else text


@journey_app.command("find")
def find(  # noqa: PLR0913, PLR0917  (one option per input and filter)
    ctx: typer.Context,
    start: Annotated[
        str,
        typer.Argument(
            help="Start: a Port (id or name), a comma list of Ports or country:NAME."
        ),
    ],
    from_: Annotated[
        str, typer.Option("--from", help="Earliest first departure, YYYY-MM-DD.")
    ],
    to: Annotated[
        str, typer.Option("--to", help="Latest first departure, YYYY-MM-DD.")
    ],
    end: Annotated[
        str | None,
        typer.Option(help="End: as the start, or 'same'; default anywhere."),
    ] = None,
    latest_arrival: Annotated[
        str | None, typer.Option(help="Last Sailing ends by this date.")
    ] = None,
    max_days: Annotated[
        int | None, typer.Option(help="Most days, first departure to last arrival.")
    ] = None,
    min_days: Annotated[int, typer.Option(help="Fewest total days.")] = 0,
    min_sailings: Annotated[int, typer.Option(help="Fewest Sailings.")] = 1,
    max_sailings: Annotated[int | None, typer.Option(help="Most Sailings.")] = None,
    budget: Annotated[
        int | None, typer.Option(help="Most total price per person.")
    ] = None,
    min_ashore: Annotated[int, typer.Option(help="Fewest days ashore.")] = 0,
    max_ashore: Annotated[int, typer.Option(help="Most days ashore.")] = 7,
    min_connect: Annotated[
        int,
        typer.Option(
            min=0,
            help="Fewest days before a change of ship or Port (a Transfer); staying "
            "on the same ship from the same Port is exempt; 0 allows same-day changes.",
        ),
    ] = DEFAULT_MIN_CONNECT,
    ashore_cost: Annotated[
        int,
        typer.Option(
            min=0,
            help="Dollars per person per day ashore between Sailings, added to the "
            "total (rankings and --budget use it).",
        ),
    ] = 0,
    no_filler: Annotated[
        bool,
        typer.Option(
            "--no-filler",
            help="Drop round trips that end at or near their start Port, unless one "
            "is the whole Journey.",
        ),
    ] = False,
    no_revisit: Annotated[
        bool, typer.Option("--no-revisit", help="Never revisit a Port.")
    ] = False,
    top: Annotated[int, typer.Option(help="How many Journeys to show.")] = DEFAULT_TOP,
    verify: Annotated[
        bool,
        typer.Option(
            "--verify",
            help="Refetch the detail pages of Sailings in the top list whose data is "
            "old (--verify-age), then search again on the new prices and verify what "
            "is newly in the top, until it settles. A Sailing outside the top whose "
            "price has since fallen is only seen by the next `catalog refresh`.",
        ),
    ] = False,
    verify_age: Annotated[
        int,
        typer.Option(
            min=0,
            max=MAX_VERIFY_AGE,
            help="With --verify, fetch a Sailing only when its newest stored price, "
            "from any run, is at least this many days old (local calendar days; "
            "0 fetches every Sailing once; at most 2, as the search reads nothing older).",
        ),
    ] = DEFAULT_VERIFY_AGE,
    reach: Annotated[
        float,
        typer.Option(help="Transfer reach in km between mid-Journey Ports."),
    ] = DEFAULT_REACH,
    start_reach: Annotated[
        float,
        typer.Option(help="km from the start Port the first Sailing may leave."),
    ] = DEFAULT_START_REACH,
    end_reach: Annotated[
        float,
        typer.Option(help="km from the end Port the last Sailing may end."),
    ] = DEFAULT_END_REACH,
    visit: Annotated[
        list[str] | None,
        typer.Option(
            "--visit",
            help="A Port to touch (repeatable, at most 8): an id or name, a comma "
            "list meaning any one of them, or country:NAME. A Port counts when a "
            "Sailing starts or ends there; ports of call do not count.",
        ),
    ] = None,
    rank: Annotated[
        str,
        typer.Option(
            help="What is best: cost-per-night, cheapest, fastest (fewest total days), "
            "earliest (earliest arrival) or longest (most nights)."
        ),
    ] = DEFAULT_RANK,
    cabin: Annotated[
        str,
        typer.Option(
            help="What Sailings are priced at: cheapest (the site's cheapest class, "
            "which can be above inside; each Sailing says which), inside (a real inside "
            "cabin), oceanview, balcony or suite. A class leaves out Sailings with no "
            "available price in it, and reads the prices `catalog refresh --cabin` "
            "stored."
        ),
    ] = CHEAPEST,
    save: Annotated[
        str | None,
        typer.Option("--save", help="Save this search to queries.toml as NAME."),
    ] = None,
) -> None:
    """Find the best Journeys from a start Port, by cost per night unless --rank."""
    deps: Deps = ctx.obj
    console = Console()
    ports, problem = read_ports(deps.ports_path)
    if problem is not None:  # unlike `look`, a Journey needs Ports to resolve names
        console.print(problem, markup=False)
        raise typer.Exit(1)
    try:
        saved = SavedJourney(
            save or "",
            _typed(start),
            _date(from_, "--from"),
            _date(to, "--to"),
            end=None if end is None else _typed(end),
            latest_arrival=_date(latest_arrival, "--latest-arrival")
            if latest_arrival
            else None,
            max_days=max_days,
            min_days=min_days,
            min_sailings=min_sailings,
            max_sailings=max_sailings,
            budget=budget,
            min_ashore=min_ashore,
            max_ashore=max_ashore,
            min_connect=min_connect,
            ashore_cost=ashore_cost,
            no_filler=no_filler,
            verify_age=verify_age,
            revisit=not no_revisit,
            reach=reach,
            start_reach=start_reach,
            end_reach=end_reach,
            visit=tuple(_typed(v) for v in visit or ()),
            rank=rank,
            cabin=cabin,
            top=top,
        )
        objective_named(saved.rank)  # a bad rank is an input error here
        check_cabin(cabin)
        specs = to_specs(saved, ports)
        title = _title(saved, ports)
        if save is not None:
            append_entry(queries_path(deps.store), saved)
            console.print(f"Saved as journey.{save} in queries.toml.", markup=False)
    except (InputError, QueryError, ValueError) as err:
        console.print(str(err), markup=False)
        raise typer.Exit(1) from err
    mode = Login.WHEN_NEEDED if verify else Login.NEVER
    with open_session(deps, console, login=mode) as session:
        notice = catalog_notice(session.repo, deps.clock(), saved.cabin, specs)
        if notice:
            session.say(notice)
        said = [False]

        def once(line: str) -> None:  # "Finding Journeys ..." once, not on each round
            if not said[0]:
                said[0] = True
                session.say(line)

        search = searcher(
            session.repo, saved, specs, ports=ports, now=deps.clock, say=once
        )

        if verify:
            checked = verify_until_settled(
                deps.store,
                session.repo,
                session.fetcher,
                search,
                now=deps.clock(),
                member_zip=session.member_zip,
                say=session.say,
                verify_age=verify_age,
                cabin=saved.cabin,
            )
            found = checked.journeys
            for line in summary(checked):
                session.say(line)
        else:
            found = search()
    if not found:
        console.print("No Journeys found.")
        return
    console.print(journeys_view(title, found))
