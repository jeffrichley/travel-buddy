"""Watches: a Search plus conditions, tested per Sailing each look.

In `queries.toml` a Watch is `[watch.NAME]` (the Search filters inline) with a
`[watch.NAME.conditions]` table. A condition is identified by a key `kind:value`
(`price:1500`), and its truth is kept per Watch + Sailing + series + condition, where a
series is a cabin class and rate type (each is its own Deal series; a Resident Rate
price never mixes with the standard one).

Some conditions compare with what this Watch itself saw before: its own last check,
its first sight and its lowest price (a `Baseline`, kept per series), and whether it
has met the Sailing before. A Watch's first run only sets those baselines.

To add a condition kind: write a `_Kind` (its `holds`, label, and whether its first
sight only sets a baseline), register it in `_KINDS`, and give it a branch in
`_parse_condition`. State, Firing, still firing and "again" then work as is.
"""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from cruise.detail import STANDARD
from cruise.queries import (
    QueryError,
    Search,
    build_search,
    problems,
    read_entries,
)
from cruise.repository import Baseline, Match, Repository
from cruise.ticker import TAG_NAMES, parse_status
from cruise.tomlvals import is_int

CONDITIONS_KEY = "conditions"


@dataclass(frozen=True)
class Condition:
    """One condition of a Watch.

    Attributes:
        kind: The kind, e.g. `price`.
        value: The threshold as canonical text (a number, tags joined by commas, or "").
    """

    kind: str
    value: str

    @property
    def key(self) -> str:
        """The identity stored in state and the firing log."""
        return f"{self.kind}:{self.value}"

    @staticmethod
    def from_key(key: str) -> "Condition":
        """The Condition a stored key names."""
        kind, _, value = key.partition(":")
        return Condition(kind, value)


@dataclass(frozen=True)
class Watch:
    """A saved Watch.

    Attributes:
        search: The Search it runs (its name is the Watch's name).
        conditions: What Fires it, any one.
    """

    search: Search
    conditions: tuple[Condition, ...]

    @property
    def name(self) -> str:
        """The Watch's identity in the store."""
        return self.search.name


@dataclass(frozen=True)
class _Prior:
    """What the Watch knew before this run's look at one series."""

    baseline: Baseline | None  # None: the series is new to the Watch
    new_sailing: bool  # the Watch has history, and none of it is this Sailing


@dataclass(frozen=True)
class _Kind:
    label: Callable[[str], str]
    holds: Callable[[str, Match, _Prior], bool]
    baseline_only: bool = False  # first sight while true only sets the baseline


def _tags(match: Match) -> frozenset[str]:
    return parse_status(match.status_tags)


def _live(match: Match) -> bool:
    return "sold-out" not in _tags(match)


def _discount_holds(value: str, m: Match, _p: _Prior) -> bool:
    return _live(m) and m.discount_pct is not None and m.discount_pct >= int(value)


def _drop(m: Match, p: _Prior) -> int:
    """Dollars below this Watch's last check of the series (0 without one)."""
    if p.baseline is None or not _live(m):
        return 0
    return p.baseline.last_price - m.price


_KINDS: dict[str, _Kind] = {
    "price": _Kind(
        lambda v: f"price ≤ ${int(v):,}",
        lambda v, m, _p: _live(m) and m.price <= int(v),
    ),
    "per_night": _Kind(
        lambda v: f"per night ≤ ${int(v):,}",
        lambda v, m, _p: _live(m) and m.per_night <= int(v),
    ),
    "discount": _Kind(lambda v: f"discount ≥ {v}%", _discount_holds),
    "available": _Kind(
        lambda _v: "Sold Out → available",
        lambda _v, m, _p: _live(m),
        baseline_only=True,
    ),
    "status": _Kind(
        lambda v: f"status tag: {v}",
        lambda v, m, _p: bool(_tags(m) & set(v.split(","))),
        baseline_only=True,
    ),
    "drop_pct": _Kind(
        lambda v: f"drop ≥ {v}% since last look",
        lambda v, m, p: (
            p.baseline is not None
            and p.baseline.last_price > 0
            and _drop(m, p) * 100 >= int(v) * p.baseline.last_price
        ),
    ),
    "drop_amount": _Kind(
        lambda v: f"drop ≥ ${int(v):,} since last look",
        lambda v, m, p: p.baseline is not None and _drop(m, p) >= int(v),
    ),
    "below_first": _Kind(
        lambda _v: "below first seen",
        lambda _v, m, p: (
            p.baseline is not None and _live(m) and m.price < p.baseline.first_price
        ),
    ),
    "below_low": _Kind(
        lambda _v: "below lowest ever",
        lambda _v, m, p: (
            p.baseline is not None and _live(m) and m.price < p.baseline.low_price
        ),
    ),
    "new": _Kind(lambda _v: "new Sailing", lambda _v, _m, p: p.new_sailing),
}


def condition_label(key: str) -> str:
    """Plain words for a stored condition key."""
    condition = Condition.from_key(key)
    return _KINDS[condition.kind].label(condition.value)


def _parse_conditions(name: str, table: object) -> tuple[Condition, ...]:
    if not isinstance(table, dict):
        raise QueryError(f"watch.{name}: needs a conditions table")
    found: list[Condition] = []
    for key, raw in table.items():
        found.append(_parse_condition(name, key, raw))
    if not found:
        raise QueryError(f"watch.{name}: conditions needs at least one condition")
    return tuple(found)


def _whole(name: str, key: str, raw: object, low: int, high: int | None) -> str:
    if not is_int(raw) or raw < low:
        raise QueryError(f"watch.{name}: {key} must be a whole number from {low}")
    if high is not None and raw > high:
        raise QueryError(f"watch.{name}: {key} must be at most {high}")
    return str(raw)


# toml key -> (kind, highest allowed) for the conditions that take a whole number
_NUMBERS: dict[str, tuple[str, int | None]] = {
    "price_at_most": ("price", None),
    "per_night_at_most": ("per_night", None),
    "discount_at_least": ("discount", 100),
    "drop_pct_at_least": ("drop_pct", 100),
    "drop_amount_at_least": ("drop_amount", None),
}
# toml key -> kind for the conditions that are just switched on
_FLAGS = {
    "sold_out_to_available": "available",
    "below_first_seen": "below_first",
    "below_lowest_ever": "below_low",
    "new_sailing": "new",
}


def _parse_condition(name: str, key: str, raw: object) -> Condition:
    if key in _NUMBERS:
        kind, high = _NUMBERS[key]
        return Condition(kind, _whole(name, key, raw, 1, high))
    if key in _FLAGS:
        if raw is not True:
            raise QueryError(f"watch.{name}: {key} must be true (or left out)")
        return Condition(_FLAGS[key], "")
    if key == "status_appears":
        tags: list[str] = [str(t) for t in raw] if isinstance(raw, list) else [str(raw)]
        if not tags or any(t not in TAG_NAMES for t in tags):
            allowed = ", ".join(sorted(TAG_NAMES))
            raise QueryError(f"watch.{name}: {key} must be from {allowed}")
        return Condition("status", ",".join(sorted(set(tags))))
    raise QueryError(f"watch.{name}: unknown condition {key}")


def build_watch(name: str, fields: object, search_names: set[str]) -> Watch:
    """Build one Watch from its raw table; QueryError names `watch.NAME`."""
    if name in search_names:
        raise QueryError(f"watch.{name}: a Search already has that name")
    if not isinstance(fields, dict):
        raise QueryError(f"watch.{name}: must be a table")
    filters = {k: v for k, v in fields.items() if k != CONDITIONS_KEY}
    try:
        search = build_search(name, filters)
    except QueryError as err:
        raise QueryError(str(err).replace("search.", "watch.", 1)) from err
    conditions = _parse_conditions(name, fields.get(CONDITIONS_KEY))
    if any(c.kind == "available" for c in conditions):
        search = replace(search, include_sold_out=True)  # must see the Sold Out rows
    return Watch(search, conditions)


def load_watches(path: Path) -> list[Watch]:
    """Read the Watches from `queries.toml`.

    Args:
        path: The file; it may not exist.

    Returns:
        The Watches in file order; empty when the file is missing.

    Raises:
        QueryError: An entry is malformed, naming `watch.NAME` and the reason.
    """
    names = set(read_entries(path))
    return [build_watch(n, f, names) for n, f in read_entries(path, "watch").items()]


def watch_problems(path: Path) -> list[str]:
    """Every problem in the `[watch.*]` entries, one line each, for `cruise check`."""
    try:
        entries = read_entries(path, "watch")
        names = set(read_entries(path))
    except QueryError as err:
        return [] if str(err) in problems(path) else [str(err)]
    found: list[str] = []
    for name, fields in entries.items():
        try:
            build_watch(name, fields, names)
        except QueryError as err:
            found.append(str(err))
    return found


def filter_digest(search: Search) -> str:
    """A hash of a Watch's filters (not its name, conditions or paused flag)."""
    plain = replace(search, name="", paused=False)
    return hashlib.sha256(repr(plain).encode()).hexdigest()


def evaluate_watches(repo: Repository, run_id: int, watches: list[Watch]) -> None:
    """Test each Watch's Sailings of a run, writing Firings and updating state.

    For each Sailing series and condition: false → true fires (a baseline-only kind
    sets its baseline instead on first sight); still true stays quiet unless the price
    fell below the last Firing's (an "again" Firing); true → false is a lapse, so the
    next true fires. A Sailing the Watch did not match this run (vanished, or no longer kept by its
    filters) lapses quietly, so it fires again on its return, though it is not "new". A Sold
    Out row with no price counts as a lapse of "Sold Out → available". Baseline
    conditions (drop, below first or lowest, new) compare with what the Watch itself
    saw in earlier runs, so a Watch's first run only sets baselines. So does the first
    run after a change of filters (Sailings newly matching only set baselines, though
    thresholds still fire), and after a resume, which clears state and baselines.

    Args:
        repo: The store.
        run_id: The run whose matches to test.
        watches: The Watches that ran.
    """
    for watch in watches:
        has_history = repo.watch_has_seen(watch.name, run_id)
        digest = filter_digest(watch.search)
        stored = repo.filter_hash(watch.name)
        changed = stored is not None and stored != digest  # new matches set baselines
        repo.put_filter_hash(watch.name, digest)
        earlier: dict[int, dict[tuple[int, str, str], Match]] = {}
        for match in repo.matches(run_id, watch.name):
            if has_history:  # a fresh Watch (or a resumed one) has nothing to recover
                _recover(repo, run_id, watch, match, earlier)
            prior = _Prior(
                repo.watch_baseline(
                    watch.name, match.sailing_id, match.cabin_class, match.rate_type
                ),
                has_history
                and not changed
                and not repo.watch_has_seen(watch.name, run_id, match.sailing_id)
                # A Sailing only ever seen Sold Out has no baseline, but was listed.
                and not repo.earlier_hit_runs(watch.name, match.sailing_id, run_id),
            )
            _test(repo, run_id, watch, match, prior)
        _lapse_priceless_sold_out(repo, run_id, watch)
        repo.lapse_unseen_watch_state(watch.name, run_id)


def _test(  # noqa: PLR0913  (a series, what the Watch knew, and whether to stay quiet)
    repo: Repository,
    run_id: int,
    watch: Watch,
    match: Match,
    prior: _Prior,
    *,
    silent: bool = False,
) -> None:
    """Test one series against every condition, then move its baseline."""
    for condition in watch.conditions:
        _evaluate(
            repo, run_id, watch.name, match, condition, prior=prior, silent=silent
        )
    if _live(match):  # a Sold Out price is not a price to compare with
        repo.put_watch_baseline(
            watch.name,
            match.sailing_id,
            match.cabin_class,
            match.rate_type,
            run_id=run_id,
            price=match.price,
        )


def _recover(
    repo: Repository,
    run_id: int,
    watch: Watch,
    match: Match,
    earlier: dict[int, dict[tuple[int, str, str], Match]],
) -> None:
    """Give a deal this Watch listed before, but has no state for, a silent baseline.

    An upgrade (`reparse`) recovers deals the old Sailing key dropped, so a Watch's
    earlier looks listed them while it kept nothing about them. Test them against those
    looks without Firings, in run order, so they are not "new" and a threshold they
    already met does not fire for being recovered. A deal this Watch never listed has no
    such look and stays new.
    """
    series = (match.sailing_id, match.cabin_class, match.rate_type)
    if repo.watch_baseline(watch.name, *series) is not None:
        return
    for past in repo.earlier_hit_runs(watch.name, match.sailing_id, run_id):
        if past not in earlier:
            earlier[past] = {
                (m.sailing_id, m.cabin_class, m.rate_type): m
                for m in repo.matches(past, watch.name)
            }
        then = earlier[past].get(series)
        if then is not None:
            known = repo.watch_baseline(watch.name, *series)
            _test(
                repo, past, watch, then, _Prior(known, new_sailing=False), silent=True
            )


def _lapse_priceless_sold_out(repo: Repository, run_id: int, watch: Watch) -> None:
    """A Sold Out row can lose its price; it is still Sold Out, so availability lapses."""
    key = Condition("available", "").key
    if all(c.key != key for c in watch.conditions):
        return
    for sailing_id, cabin in repo.sold_out_hits(run_id, watch.name):
        series = (watch.name, sailing_id, cabin, STANDARD, key)
        state = repo.watch_state(*series)
        repo.put_watch_state(
            *series,
            active=False,
            last_price=state.last_price if state else 0,
            fired_price=state.fired_price if state else None,
            seen_run=run_id,
        )


def _evaluate(  # noqa: PLR0913  (a series, its condition and what the Watch knew)
    repo: Repository,
    run_id: int,
    watch: str,
    m: Match,
    condition: Condition,
    *,
    prior: _Prior,
    silent: bool = False,
) -> None:
    kind = _KINDS[condition.kind]
    series = (watch, m.sailing_id, m.cabin_class, m.rate_type, condition.key)
    held = kind.holds(condition.value, m, prior)
    state = repo.watch_state(*series)
    fired_price = state.fired_price if state else None
    fire, again = False, False
    if held and state is None:
        fire = not kind.baseline_only
    elif held and state is not None:
        if not state.active:
            fire = True
        elif fired_price is not None and m.price < fired_price:
            fire, again = True, True
    if fire and not silent:
        repo.record_firing(run_id, *series, price=m.price, again=again)
    if fire:
        fired_price = m.price
    repo.put_watch_state(
        *series,
        active=held,
        last_price=m.price,
        fired_price=fired_price,
        seen_run=run_id,
    )
