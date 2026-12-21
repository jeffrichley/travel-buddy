"""The `cruise` command line."""

import os
import re
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any

import httpx
import typer
from rich.console import Console
from typer.core import TyperGroup

from cruise.backup import BackupError, StoreTooNew
from cruise.browser import HeadlessBrowser, PlaywrightBrowser
from cruise.catalog import run_catalog
from cruise.config import member_email, politeness, politeness_problems
from cruise.http import Fetcher, HttpxFetcher
from cruise.itineraries import DEFAULT_MIN_NIGHTS, run_itineraries
from cruise.journey import Journey, JourneySpec
from cruise.journey_cli import journey_app
from cruise.journey_find import catalog_notice
from cruise.journey_look import run_saved_journeys
from cruise.login import HeadlessThenWindow, LoginBrowser, run_login
from cruise.look import run_look
from cruise.nominatim import NominatimGeocoder
from cruise.notify import NotifyError, notify
from cruise.output import (
    fired_notice,
    fired_table,
    journeys_view,
    sailings_table,
    still_firing_lines,
)
from cruise.pacing import Meter, PacedFetcher, PaceState
from cruise.ports import (
    Geocoder,
    Port,
    Ports,
    add_new_ports,
    load_ports,
    read_ports,
    review_lines,
)
from cruise.queries import QueryError, Search, load_searches, problems
from cruise.reparse import run_reparse
from cruise.report import write_report
from cruise.repository import (
    CLASS_CABINS,
    SEARCH_CABIN,
    Firing,
    Match,
    Repository,
)
from cruise.retry import RetryingFetcher
from cruise.saved import paused_names, run_editor
from cruise.saved import problems as journey_problems
from cruise.saved_cli import register, rename
from cruise.saved_journeys import (
    InputError,
    SavedJourney,
    load_journeys,
    to_specs,
    unresolved_ports,
)
from cruise.session import open_session
from cruise.store import config_path, db_path, queries_path, store_dir
from cruise.watches import Watch, evaluate_watches, load_watches, watch_problems

HELP_ASKED = "cruise.help_asked"


class _Group(TyperGroup):
    """Notes in the context when the command line asks for `--help` anywhere."""

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:  # noqa: ANN401  (typer's own Context type is private)
        ctx.meta[HELP_ASKED] = "--help" in args
        return super().parse_args(ctx, args)


app = typer.Typer(
    help="Research cruise deals on vacationstogo.com.",
    no_args_is_help=True,
    cls=_Group,
)


PORTS_FILE = Path(__file__).resolve().parents[2] / "ports.toml"


def _now() -> datetime:
    return datetime.now(UTC)  # noqa: TID251  (the one place the clock is wired in)


def _open_in_browser(path: Path) -> None:
    webbrowser.open(path.as_uri())  # pragma: no cover


@dataclass(frozen=True)
class Deps:
    """What commands reach outside for; tests swap these for fakes.

    Attributes:
        store: The store directory.
        browser: Logs in, without a window when it can.
        make_fetcher: Builds a plain-HTTP fetcher from session cookies.
        clock: The current time, for stamping runs.
        open_report: Shows the report file to the user (default: the web browser).
        notify: Shows a desktop notification: title, text, the file a click opens.
        ports_path: The hand-edited `ports.toml`; None skips the Ports step.
        geocoder: Looks up new port ids; None skips geocoding.
        editor: Opens a file for editing and waits; returns its exit code.
        meter: Counts the retries the fetcher makes, for the page cap.
        shown_browser: Logs in in a visible window, for `login --show`; None uses
            `browser`.
    """

    store: Path
    browser: LoginBrowser
    make_fetcher: Callable[[dict[str, str]], Fetcher]
    clock: Callable[[], datetime] = _now
    open_report: Callable[[Path], None] = _open_in_browser
    notify: Callable[[str, str, Path], None] = notify
    ports_path: Path | None = None
    geocoder: Geocoder | None = None
    editor: Callable[[Path], int] = run_editor
    meter: Meter = field(default_factory=Meter)
    shown_browser: LoginBrowser | None = None


def _paced_httpx(
    store: Path,
    meter: Meter,
    *,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Callable[[dict[str, str]], Fetcher]:
    """A fetcher factory that paces itself as `config.toml` in `store` says.

    Every fetcher it builds shares one pace, so a new login mid-run does not restart
    the interval or the pause count. Retries are paced and counted too.
    """
    state = PaceState()

    def make(cookies: dict[str, str]) -> Fetcher:
        paced = PacedFetcher(
            HttpxFetcher(cookies),
            politeness(config_path(store)),
            state,
            monotonic=monotonic,
            sleep=sleep,
        )
        return RetryingFetcher(paced, meter=meter)

    return make


def _default_deps() -> Deps:
    store = store_dir(os.environ)
    meter = Meter()

    def email() -> str | None:
        return member_email(config_path(store))

    shown = PlaywrightBrowser(email)
    stderr = Console(stderr=True)
    return Deps(
        store,
        HeadlessThenWindow(
            HeadlessBrowser(email), shown, lambda s: stderr.print(s, markup=False)
        ),
        _paced_httpx(store, meter),
        ports_path=PORTS_FILE,
        geocoder=NominatimGeocoder(),
        meter=meter,
        shown_browser=shown,
    )


@app.callback()
def main(ctx: typer.Context) -> None:
    """Research cruise deals on vacationstogo.com."""
    if ctx.obj is None:
        ctx.obj = _default_deps()
    if ctx.invoked_subcommand is None or ctx.meta.get(HELP_ASKED):
        return  # Help never opens the store
    _upgrade_note(ctx.obj, note=ctx.invoked_subcommand != "reparse")


def _upgrade_note(deps: Deps, *, note: bool) -> None:
    """Open the store, backing it up first if it must be upgraded.

    Says so, until `reparse` runs, when an upgrade changed how Sailings are stored. A
    store from a newer cruise, or a backup that fails, ends the command with one line.
    """
    path = db_path(deps.store)
    if not path.exists():
        return
    stderr = Console(stderr=True)
    try:
        repo = Repository(path, say=lambda line: stderr.print(line, markup=False))
    except (StoreTooNew, BackupError) as error:
        stderr.print(str(error), markup=False)
        raise typer.Exit(1) from error
    try:
        due = repo.needs_reparse()
    finally:
        repo.close()
    if due and note:
        Console(stderr=True).print(
            "This store now keeps one Sailing per FastDeal #. Run `cruise reparse` "
            "(no network) to bring back the deals the old key dropped.",
            markup=False,
        )


@app.command()
def login(
    ctx: typer.Context,
    show: Annotated[
        bool, typer.Option("--show", help="Log in in a visible browser window.")
    ] = False,
) -> None:
    """Log in (without a window when member_email is set) and save the cookies."""
    deps: Deps = ctx.obj
    console = Console()
    browser = (deps.shown_browser or deps.browser) if show else deps.browser
    ok = run_login(deps.store, browser, deps.make_fetcher, console.print)
    if not ok:
        raise typer.Exit(1)


def _pick(
    searches: list[Search],
    watches: list[Watch],
    journeys: list[SavedJourney],
    names: list[str] | None,
    console: Console,
) -> tuple[list[Search], list[Watch], list[SavedJourney]]:
    """Narrow to the named Searches, Watches and Journeys (all unpaused when no names)."""
    if not names:  # Paused ones run only when named
        return (
            [s for s in searches if not s.paused],
            [w for w in watches if not w.search.paused],
            [j for j in journeys if not j.paused],
        )
    known = (
        {s.name for s in searches}
        | {w.name for w in watches}
        | {j.name for j in journeys}
    )
    unknown = sorted(set(names) - known)
    if unknown:
        console.print(
            f"No such Search, Watch or Journey: {', '.join(unknown)}", markup=False
        )
        raise typer.Exit(1)
    return (
        [s for s in searches if s.name in names],
        [w for w in watches if w.name in names],
        [j for j in journeys if j.name in names],
    )


def _catalog_notices(
    repo: Repository, now: datetime, journeys: list[SavedJourney], ports: Ports | None
) -> list[str]:
    """One notice per cabin class the Journeys search whose catalog is old."""
    specs: dict[str, list[JourneySpec]] = {}
    for entry in journeys:
        try:
            specs.setdefault(entry.cabin, []).extend(to_specs(entry, ports))
        except InputError:
            continue  # run_saved_journeys says which one does not resolve
    notices = (
        catalog_notice(repo, now, cabin, found) for cabin, found in specs.items()
    )
    return [notice for notice in notices if notice]


def _ports(deps: Deps, console: Console) -> Ports | None:
    """The Ports, warning (and carrying on without them) when the file is bad."""
    ports, problem = read_ports(deps.ports_path)
    if problem is not None:
        console.print(problem, markup=False)
    return ports


_Queries = tuple[list[Search], list[Watch], list[SavedJourney]]
_Outcome = tuple[
    dict[str, list[Match]], dict[str, list[Journey]], list[Firing], list[Firing]
]


def _fetch_all(
    deps: Deps, console: Console, ports: Ports | None, queries: _Queries
) -> _Outcome:
    """Run the Journeys, then the Searches and Watches; what each found."""
    searches, watches, journeys = queries
    results: dict[str, list[Match]] = {}
    shown: dict[str, list[Journey]] = {}
    fired: list[Firing] = []
    still: list[Firing] = []
    with open_session(deps, console) as session:
        repo = session.repo
        if journeys:
            for notice in _catalog_notices(repo, deps.clock(), journeys, ports):
                session.say(notice)
            shown = run_saved_journeys(
                deps.store,
                repo,
                session.fetcher,
                journeys,
                ports=ports,
                now=deps.clock(),
                member_zip=session.member_zip,
                say=session.say,
            )
        if searches or watches:
            run_id = repo.start_run(deps.clock())
            results = run_look(
                deps.store,
                repo,
                [*searches, *(w.search for w in watches)],
                session.fetcher,
                now=deps.clock(),
                member_zip=session.member_zip,
                say=session.say,
                ports=ports,
                run_id=run_id,
            )
            evaluate_watches(repo, run_id, watches)
            fired = repo.firings(run_id=run_id)
            still = repo.still_firing(run_id)
    return results, shown, fired, still


@app.command()
def look(
    ctx: typer.Context,
    names: Annotated[
        list[str] | None, typer.Argument(help="Searches to run; default all.")
    ] = None,
    no_open: Annotated[
        bool, typer.Option("--no-open", help="Build the report but don't open it.")
    ] = False,
    no_journeys: Annotated[
        bool, typer.Option("--no-journeys", help="Skip the saved Journeys.")
    ] = False,
    notify_fired: Annotated[
        bool,
        typer.Option(
            "--notify", help="Show a desktop notification if any Watch Fired this run."
        ),
    ] = False,
) -> None:
    """Fetch the saved queries, print what they found, and rebuild the report."""
    deps: Deps = ctx.obj
    console = Console()
    try:
        searches = load_searches(queries_path(deps.store))
        watches = load_watches(queries_path(deps.store))
        journeys = load_journeys(queries_path(deps.store))
    except QueryError as err:
        console.print(f"queries.toml: {err}", markup=False)
        raise typer.Exit(1) from err
    searches, watches, journeys = _pick(searches, watches, journeys, names, console)
    if no_journeys:
        journeys = []
    if not searches and not watches and not journeys:
        console.print(
            f"Nothing to run: add (or resume) [search.NAME], [watch.NAME] or [journey.NAME] entries in {deps.store / 'queries.toml'}",
            markup=False,
        )
        return
    ports = _ports(deps, console)
    outcome = _fetch_all(deps, console, ports, (searches, watches, journeys))
    results, shown, fired, still = outcome
    if watches:
        console.print(fired_table(fired))
        for line in still_firing_lines(still):
            console.print(line, markup=False)
    for name, matches in results.items():
        if name not in {w.name for w in watches}:
            console.print(sailings_table(name, matches))
    for name, found in shown.items():
        console.print(
            journeys_view(name, found) if found else f"{name}: no Journeys found."
        )
    ports = _geocode_new_ports(deps, console, ports)
    path = _build_report(deps, console, ports, open_it=not no_open)
    if notify_fired and fired:
        _notify_fired(deps, console, fired, path)


def _notify_fired(
    deps: Deps, console: Console, fired: list[Firing], report_path: Path
) -> None:
    """Tell the desktop what Fired; a notification that fails ends with exit code 1."""
    try:
        deps.notify(*fired_notice(fired), report_path)
    except NotifyError as err:
        console.print(f"Could not notify: {err}", markup=False)
        raise typer.Exit(1) from err


def _build_report(
    deps: Deps, console: Console, ports: Ports | None, *, open_it: bool
) -> Path:
    """Rebuild `report.html` from the store for every Search saved right now."""
    try:
        searches = load_searches(queries_path(deps.store))
        watches = load_watches(queries_path(deps.store))
        journeys = load_journeys(queries_path(deps.store))
    except QueryError as err:
        console.print(f"queries.toml: {err}", markup=False)
        raise typer.Exit(1) from err
    repo = Repository(db_path(deps.store))
    try:
        path = write_report(
            deps.store,
            repo,
            searches,
            ports_review=review_lines(ports) if ports is not None else [],
            watches=watches,
            paused_journeys=paused_names(queries_path(deps.store), "journey"),
            journeys=journeys,
        )
    finally:
        repo.close()
    console.print(f"Report: {path}", markup=False)
    if open_it:
        deps.open_report(path)
    return path


@app.command()
def report(
    ctx: typer.Context,
    open_it: Annotated[
        bool, typer.Option("--open", help="Open the report when built.")
    ] = False,
) -> None:
    """Rebuild report.html from the store, without fetching anything."""
    console = Console()
    _build_report(ctx.obj, console, _ports(ctx.obj, console), open_it=open_it)


@app.command()
def reparse(ctx: typer.Context) -> None:
    """Rebuild Sailings and observations from the kept raw pages (no network)."""
    deps: Deps = ctx.obj
    console = Console()
    path = queries_path(deps.store)
    try:  # a page is re-read under the filters that fetched it, a Watch's included
        saved = {s.name: s for s in load_searches(path)}
        saved |= {w.name: w.search for w in load_watches(path)}
    except QueryError as err:
        console.print(f"queries.toml: {err}", markup=False)
        raise typer.Exit(1) from err
    repo = Repository(db_path(deps.store))
    try:
        summary = run_reparse(
            deps.store,
            repo,
            say=lambda line: console.print(line, markup=False),
            searches=saved,
            ports=_ports(deps, console),
        )
    finally:
        repo.close()
    noun = "page" if summary.pages == 1 else "pages"
    console.print(f"Reparsed {summary.pages} {noun}.", markup=False)


def _geocode_new_ports(
    deps: Deps, console: Console, ports: Ports | None
) -> Ports | None:
    """Geocode new port ids into `ports.toml`, then count the Ports to check."""
    if deps.ports_path is None or ports is None:
        return ports
    repo = Repository(db_path(deps.store))
    try:
        seen = repo.ports_seen()
    finally:
        repo.close()
    added: list[Port] = []
    try:
        added = (
            add_new_ports(deps.ports_path, ports, seen, deps.geocoder)
            if deps.geocoder is not None
            else []
        )
        if added:
            ports = load_ports(deps.ports_path)
    except httpx.HTTPError as err:
        console.print(f"Geocoding stopped, never blocking: {err}", markup=False)
    review = review_lines(ports)
    if review:
        # The count only: the report lists each Port at its top.
        console.print(
            f"{review[0].rstrip(':')}, listed at the top of the report.", markup=False
        )
    _say_new_ports_without_country(console, added)  # last, so it is not missed
    return ports


def _say_new_ports_without_country(console: Console, added: list[Port]) -> None:
    """Name the new Ports left with no country, to fix by hand in `ports.toml`."""
    bare = [p for p in added if not p.country]
    if bare:
        noun = "port has" if len(bare) == 1 else "ports have"
        names = "; ".join(f"{p.id} {p.name}" for p in bare)
        console.print(f"{len(bare)} {noun} no country: {names}", markup=False)


def _say_missing_countries(console: Console, ports: Ports) -> None:
    """Note Ports with no `country`; they are never matched by `country:NAME`."""
    missing = ports.missing_country()
    if missing:
        console.print(f"{len(missing)} Ports have no country (not an error):")
        for port in missing:
            console.print(f"  {port.id} {port.name}", markup=False)


@app.command()
def check(ctx: typer.Context) -> None:
    """Validate `queries.toml` and `config.toml` settings, naming each bad entry and why."""
    deps: Deps = ctx.obj
    console = Console()
    found = [
        *problems(queries_path(deps.store)),
        *watch_problems(queries_path(deps.store)),
        *journey_problems(queries_path(deps.store)),
        *politeness_problems(config_path(deps.store)),
    ]
    ports, problem = read_ports(deps.ports_path)
    if problem is not None:
        found.append(problem)
    elif ports is not None:
        found += unresolved_ports(queries_path(deps.store), ports)
    for line in found:
        console.print(line, markup=False)
    if ports is not None:
        _say_missing_countries(console, ports)
    if found:
        raise typer.Exit(1)
    console.print("queries.toml and ports.toml are fine.", markup=False)


catalog_app = typer.Typer(help="Crawl the whole ticker, recording observations only.")
app.add_typer(catalog_app, name="catalog")
app.add_typer(journey_app, name="journey")
search_app = typer.Typer(help="Manage saved Searches.", no_args_is_help=True)
watch_app = typer.Typer(help="Manage saved Watches.", no_args_is_help=True)
app.add_typer(search_app, name="search")
app.add_typer(watch_app, name="watch")
for _kind, _group in (
    ("search", search_app),
    ("watch", watch_app),
    ("journey", journey_app),
):
    register(_group, _kind)
app.command("rename")(rename)


def _month_option(value: str | None) -> date | None:
    if value is None:
        return None
    match = re.fullmatch(r"(\d{4})-(\d{2})", value)
    try:
        if match is not None:
            return date(int(match.group(1)), int(match.group(2)), 1)
    except ValueError:
        pass
    raise typer.BadParameter("use YYYY-MM, like 2027-06")


@catalog_app.command("refresh")
def catalog_refresh(  # noqa: PLR0913, PLR0917  (one option per input)
    ctx: typer.Context,
    region: Annotated[int | None, typer.Option(help="Only this region id.")] = None,
    from_month: Annotated[
        str | None, typer.Option("--from", help="First month, YYYY-MM.")
    ] = None,
    to_month: Annotated[
        str | None, typer.Option("--to", help="Last month, YYYY-MM.")
    ] = None,
    max_pages: Annotated[
        int | None,
        typer.Option(min=1, help="Stop after this many fetches (default: config)."),
    ] = None,
    cabin: Annotated[
        str | None,
        typer.Option(
            help="Crawl this class's prices (oceanview, balcony or suite) instead of "
            "the site's cheapest class; stored as that class's series."
        ),
    ] = None,
) -> None:
    """Crawl every region and month (or just those given) and record the prices."""
    deps: Deps = ctx.obj
    console = Console()
    if cabin is not None and cabin not in CLASS_CABINS:
        raise typer.BadParameter(
            f"use one of {', '.join(CLASS_CABINS)}", param_hint="--cabin"
        )
    start, end = _month_option(from_month), _month_option(to_month)
    with open_session(deps, console, max_pages=max_pages) as session:
        seen = run_catalog(
            deps.store,
            session.repo,
            session.fetcher,
            now=deps.clock(),
            member_zip=session.member_zip,
            say=session.say,
            region=region,
            start=start,
            end=end,
            cabin=cabin or SEARCH_CABIN,
        )
    console.print(f"Recorded {seen} Sailings.", markup=False)


@catalog_app.command("itineraries")
def catalog_itineraries(
    ctx: typer.Context,
    min_nights: Annotated[
        int,
        typer.Option(min=1, help="Only Sailings of at least this many nights."),
    ] = DEFAULT_MIN_NIGHTS,
    max_pages: Annotated[
        int | None,
        typer.Option(min=1, help="Stop after this many fetches (default: config)."),
    ] = None,
) -> None:
    """Fetch and keep the itinerary of each upcoming long Sailing that has none.

    Journeys then count a port of call for `--visit`. Run it again to carry on after a
    stop.
    """
    deps: Deps = ctx.obj
    console = Console()
    cap = (
        politeness(config_path(deps.store)).max_pages
        if max_pages is None
        else max_pages
    )
    with open_session(deps, console, max_pages=cap) as session:
        try:
            run_itineraries(
                session.repo,
                session.fetcher,
                now=deps.clock(),
                min_nights=min_nights,
                max_pages=cap,
                say=session.say,
            )
        finally:  # new ports of call are listed in `ports.toml` even after a stop
            _geocode_new_ports(deps, console, _ports(deps, console))
