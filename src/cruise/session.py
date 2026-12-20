"""What a command that fetches needs open: the store's database and a logged-in fetcher.

One place for the setup `look`, `catalog refresh` and `journey find` share, and for how
they end when the site asks for a login.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING

import httpx
import typer
from rich.console import Console

from cruise.config import member_zip, politeness
from cruise.cookies import load_cookies
from cruise.http import Fetcher, Page
from cruise.look import LoggedOutError
from cruise.pacing import CappedFetcher, StopFetching
from cruise.relogin import ReloginFetcher
from cruise.repository import Repository
from cruise.store import config_path, cookies_path, db_path

if TYPE_CHECKING:
    from cruise.cli import Deps


class Login(Enum):
    """When a session asks for the saved login."""

    NOW = auto()  # at once: no saved session ends the command
    WHEN_NEEDED = auto()  # when a page is first fetched: nothing to fetch, no login
    NEVER = auto()  # the command only reads the store; its fetcher must not be used


@dataclass(frozen=True)
class Session:
    """The pieces a fetching command works with.

    Attributes:
        repo: The store's database.
        fetcher: Fetches pages, logging in again when the session dies.
        member_zip: The member zip from `config.toml`, or None.
        say: Prints a progress line.
    """

    repo: Repository
    fetcher: Fetcher
    member_zip: str | None
    say: Callable[[str], None]


class _Offline:
    """The fetcher of a session opened without a login: using it is a bug."""

    def fetch(self, url: str) -> Page:
        raise RuntimeError(f"fetch without a session: {url}")


class _LoginOnUse:
    """A fetcher that asks for the saved session only when it is first used."""

    def __init__(self, deps: "Deps", console: Console) -> None:
        self._deps = deps
        self._console = console
        self._inner: Fetcher | None = None

    def fetch(self, url: str) -> Page:
        if self._inner is None:
            cookies = require_cookies(self._deps, self._console)
            self._inner = self._deps.make_fetcher(cookies)
        return self._inner.fetch(url)


def require_cookies(deps: "Deps", console: Console) -> dict[str, str]:
    """The saved session cookies; says to log in and exits 1 when there are none."""
    cookies = load_cookies(cookies_path(deps.store))
    if cookies is None:
        console.print("No saved session: run `cruise login` first.")
        raise typer.Exit(1)
    return cookies


def _stopped(console: Console, why: str) -> None:
    console.print(f"{why}; what was fetched is kept; try again later.", markup=False)


@contextmanager
def open_session(
    deps: "Deps",
    console: Console,
    *,
    max_pages: int | None = None,
    login: Login = Login.NOW,
) -> Iterator[Session]:
    """Open the database and fetcher for one command; closes the database after.

    A page that lands on the login page ends the command: its message is printed and
    the exit code is 1. So does a stop: the page cap (`max_pages`, else `config.toml`,
    else 1000) or the site no longer answering. Both print one line and exit 1, with
    what was fetched already kept.

    Args:
        deps: What the command reaches outside for.
        console: Where the closing lines go.
        max_pages: Page cap for this run; None takes it from `config.toml`.
        login: When to ask for the saved session (see `Login`).
    """
    inner: Fetcher
    if login is Login.NEVER:
        inner = _Offline()
    elif login is Login.WHEN_NEEDED:
        inner = _LoginOnUse(deps, console)
    else:
        inner = deps.make_fetcher(require_cookies(deps, console))

    def say(line: str) -> None:
        console.print(line, markup=False)

    cap = (
        politeness(config_path(deps.store)).max_pages
        if max_pages is None
        else max_pages
    )
    fetcher = CappedFetcher(
        ReloginFetcher(
            inner,
            deps.store,
            deps.browser,
            deps.make_fetcher,
            say,
            deps.meter,
        ),
        cap,
        deps.meter,
    )
    repo = Repository(db_path(deps.store))
    try:
        yield Session(repo, fetcher, member_zip(config_path(deps.store)), say)
    except LoggedOutError as err:
        console.print(f"{err}", markup=False)
        raise typer.Exit(1) from err
    except StopFetching as err:
        _stopped(console, f"{err} after {fetcher.count} pages")
        raise typer.Exit(1) from err
    except httpx.TransportError as err:
        _stopped(console, f"site stopped answering after {fetcher.count} pages")
        raise typer.Exit(1) from err
    finally:
        repo.close()
