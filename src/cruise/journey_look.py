"""Run saved Journeys the way `look` does: find, verify the shown ones, store."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from cruise.http import Fetcher
from cruise.journey import Journey
from cruise.journey_verify import summary, verify_until_settled
from cruise.ports import Ports
from cruise.repository import Repository
from cruise.saved_journeys import InputError, SavedJourney, searcher, to_specs


def run_saved_journeys(  # noqa: PLR0913  (each argument is a seam faked in tests)
    store: Path,
    repo: Repository,
    fetcher: Fetcher,
    saved: list[SavedJourney],
    *,
    ports: Ports | None,
    now: datetime,
    member_zip: str | None,
    say: Callable[[str], None],
) -> dict[str, list[Journey]]:
    """Find each saved Journey in the catalog, verify the shown ones and store them.

    A Journey whose Ports do not resolve is reported through `say` and skipped. The
    results of the others are stored under a new run (or the verify run), so the report
    shows them even when none were found. Only verifying fetches.

    Raises:
        LoggedOutError: A page redirected to `login.cfm`.
    """
    shown: dict[str, list[Journey]] = {}
    for entry in saved:
        try:
            specs = to_specs(entry, ports)
        except InputError as err:
            say(f"journey.{entry.name}: {err}")
            continue
        say(f"Journey {entry.name}:")
        search = searcher(repo, entry, specs, ports=ports, now=lambda: now, say=say)
        verified = verify_until_settled(
            store,
            repo,
            fetcher,
            search,
            now=now,
            member_zip=member_zip,
            say=say,
            verify_age=entry.verify_age,
            cabin=entry.cabin,
        )
        for line in summary(verified):
            say(line)
        run_id, journeys = verified.run_id, verified.journeys
        repo.save_journeys(run_id, entry.name, journeys)
        shown[entry.name] = journeys
    return shown
