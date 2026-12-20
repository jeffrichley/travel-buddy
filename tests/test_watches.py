from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from cruise.look import ingest_page
from cruise.queries import QueryError
from cruise.repository import Repository
from cruise.ticker import TickerRow
from cruise.watches import (
    Condition,
    condition_label,
    evaluate_watches,
    load_watches,
    watch_problems,
)
from helpers import record_look, watch_row

_DAY = datetime(2026, 12, 1, tzinfo=UTC)


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "queries.toml"
    path.write_text(text)
    return path


def test_a_watch_is_search_filters_inline_plus_a_conditions_table(tmp_path):
    path = _write(
        tmp_path,
        """
[watch.alaska]
region = 9
cabin = "balcony"
[watch.alaska.conditions]
price_at_most = 1500
per_night_at_most = 200
discount_at_least = 40
sold_out_to_available = true
status_appears = ["resident-rate"]
""",
    )
    (watch,) = load_watches(path)
    assert watch.search.name == "alaska"
    assert watch.search.region == 9
    assert watch.search.cabins == ("balcony",)
    assert [c.key for c in watch.conditions] == [
        "price:1500",
        "per_night:200",
        "discount:40",
        "available:",
        "status:resident-rate",
    ]
    # watching for a return from Sold Out means seeing the Sold Out rows
    assert watch.search.include_sold_out is True


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("region = 9\n", "needs a conditions table"),
        ("[watch.w.conditions]\n", "at least one condition"),
        ("[watch.w.conditions]\nprice_at_most = 0\n", "price_at_most"),
        ("[watch.w.conditions]\nbogus = 1\n", "unknown condition bogus"),
        ("[watch.w.conditions]\nsold_out_to_available = false\n", "must be true"),
        ('[watch.w.conditions]\nstatus_appears = ["nope"]\n', "status_appears"),
        ("regoin = 9\n[watch.w.conditions]\nprice_at_most = 5\n", "unknown field"),
    ],
)
def test_check_names_each_bad_watch_and_why(tmp_path, body, reason):
    path = _write(tmp_path, f"[watch.w]\n{body}")
    (line,) = watch_problems(path)
    assert line.startswith("watch.w: ")
    assert reason in line


def test_a_watch_may_not_share_a_name_with_a_search(tmp_path):
    path = _write(
        tmp_path,
        "[search.x]\nregion = 1\n[watch.x]\n[watch.x.conditions]\nprice_at_most = 5\n",
    )
    assert "watch.x: a Search already has that name" in watch_problems(path)
    with pytest.raises(QueryError):
        load_watches(path)


def test_condition_labels_read_plainly():
    assert condition_label("price:1500") == "price ≤ $1,500"
    assert condition_label("per_night:200") == "per night ≤ $200"
    assert condition_label("discount:40") == "discount ≥ 40%"
    assert condition_label("available:") == "Sold Out → available"
    assert condition_label("status:resident-rate") == "status tag: resident-rate"
    assert Condition.from_key("price:1500").kind == "price"


# ---- evaluation, through the repository ----


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Repository]:
    opened = Repository(tmp_path / "cruise.db")
    yield opened
    opened.close()


_row = watch_row


def _look(repo: Repository, watch_name: str, day: int, row: TickerRow, rate="standard"):
    """One run in which the Watch's Search matched the row."""
    return record_look(
        repo, datetime(2026, 12, day, tzinfo=UTC), [row], search=watch_name, rate=rate
    )


def _watch(tmp_path: Path, conditions: str):
    path = _write(tmp_path, f"[watch.w]\n[watch.w.conditions]\n{conditions}\n")
    return load_watches(path)


def _fired(repo: Repository, run: int) -> list[tuple[str, int, bool]]:
    return [(f.condition, f.price, f.again) for f in repo.firings(run_id=run)]


def test_price_fires_on_false_to_true_then_still_firing_then_again_on_a_drop(
    tmp_path, repo
):
    watches = _watch(tmp_path, "price_at_most = 1500")
    run = _look(repo, "w", 1, _row(1800))
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == []

    run = _look(repo, "w", 2, _row(1400))
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == [("price:1500", 1400, False)]

    run = _look(repo, "w", 3, _row(1400))  # still true: quiet
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == []
    assert [s.price for s in repo.still_firing(run)] == [1400]

    run = _look(repo, "w", 4, _row(1350))  # below the last Firing price
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == [("price:1500", 1350, True)]

    run = _look(repo, "w", 5, _row(1380))  # above the last Firing price: quiet
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == []


def test_it_fires_again_after_the_condition_lapses_and_returns(tmp_path, repo):
    watches = _watch(tmp_path, "price_at_most = 1500")
    for day, price in ((1, 1400), (2, 1700), (3, 1450)):
        run = _look(repo, "w", day, _row(price))
        evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == [("price:1500", 1450, False)]
    assert len(repo.firings()) == 2


def test_first_look_fires_a_threshold_that_already_holds(tmp_path, repo):
    watches = _watch(tmp_path, "price_at_most = 1500")
    run = _look(repo, "w", 1, _row(1000))
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == [("price:1500", 1000, False)]


def test_per_night_and_discount_conditions(tmp_path, repo):
    watches = _watch(tmp_path, "per_night_at_most = 150\ndiscount_at_least = 40")
    run = _look(repo, "w", 1, _row(1400, discount=20))  # 200 a night, 20%
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == []
    run = _look(repo, "w", 2, _row(1000, discount=45))  # 143 a night, 45%
    evaluate_watches(repo, run, watches)
    assert sorted(c for c, _, _ in _fired(repo, run)) == [
        "discount:40",
        "per_night:150",
    ]


def test_sold_out_to_available_only_fires_after_being_seen_sold_out(tmp_path, repo):
    watches = _watch(tmp_path, "sold_out_to_available = true")
    run = _look(repo, "w", 1, _row(1400))  # first sight, available: baseline only
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == []
    run = _look(repo, "w", 2, _row(1400, "Sold Out"))
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == []
    run = _look(repo, "w", 3, _row(1400))
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == [("available:", 1400, False)]


def test_a_sold_out_row_never_meets_a_price_threshold(tmp_path, repo):
    watches = _watch(tmp_path, "price_at_most = 1500")
    run = _look(repo, "w", 1, _row(1000, "Sold Out"))
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == []


def test_status_tag_appears_is_a_transition_not_a_state(tmp_path, repo):
    watches = _watch(tmp_path, 'status_appears = ["reduced-again"]')
    run = _look(repo, "w", 1, _row(1400, "Reduced Again!"))  # already there: baseline
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == []
    run = _look(repo, "w", 2, _row(1400))
    evaluate_watches(repo, run, watches)
    run = _look(repo, "w", 3, _row(1400, "Reduced Again!"))
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == [("status:reduced-again", 1400, False)]


def test_resident_rows_fire_only_within_their_own_series(tmp_path, repo):
    watches = _watch(tmp_path, "price_at_most = 1500")
    run = _look(repo, "w", 1, _row(1400))  # standard series fires
    evaluate_watches(repo, run, watches)
    run = _look(repo, "w", 2, _row(1300, "Resident Rate"), rate="resident")
    evaluate_watches(repo, run, watches)
    # a resident price is its own series: a fresh false -> true, not an "again" drop
    (firing,) = repo.firings(run_id=run)
    assert (firing.rate_type, firing.again) == ("resident", False)
    run = _look(repo, "w", 3, _row(1450))  # back to standard: its series still true
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == []


def test_firing_log_records_when_sailing_condition_and_price(tmp_path, repo):
    watches = _watch(tmp_path, "price_at_most = 1500")
    run = _look(repo, "w", 2, _row(1400))
    evaluate_watches(repo, run, watches)
    (f,) = repo.firings()
    assert f.at == datetime(2026, 12, 2, tzinfo=UTC)
    assert (f.watch, f.ship_name, f.start_date, f.condition, f.price) == (
        "w", "Ship", date(2027, 6, 1), "price:1500", 1400,
    )  # fmt: skip
    assert f.per_night == 200


# ---- baseline conditions ----


def _sailing(price: int | None, ship_id: int, status: str = "") -> TickerRow:
    return replace(
        _row(price or 0, status), ship_id=ship_id, fastdeal=ship_id, price=price
    )


def _look_many(repo: Repository, watch_name: str, day: int, rows: list[TickerRow]):
    return record_look(
        repo, datetime(2026, 12, day, tzinfo=UTC), rows, search=watch_name
    )


def _step(repo: Repository, watches, day: int, price: int, status: str = "") -> int:
    run = _look(repo, "w", day, _row(price, status))
    evaluate_watches(repo, run, watches)
    return run


def test_new_conditions_parse_and_read_plainly(tmp_path):
    (watch,) = _watch(
        tmp_path,
        "drop_pct_at_least = 10\ndrop_amount_at_least = 150\nbelow_first_seen = true\n"
        "below_lowest_ever = true\nnew_sailing = true",
    )
    keys = [c.key for c in watch.conditions]
    assert keys == [
        "drop_pct:10",
        "drop_amount:150",
        "below_first:",
        "below_low:",
        "new:",
    ]
    assert [condition_label(k) for k in keys] == [
        "drop ≥ 10% since last look",
        "drop ≥ $150 since last look",
        "below first seen",
        "below lowest ever",
        "new Sailing",
    ]


@pytest.mark.parametrize(
    "body",
    ["drop_pct_at_least = 0", "drop_pct_at_least = 101", "drop_amount_at_least = 0",
     "below_first_seen = false", "below_lowest_ever = 1", "new_sailing = false"],
)  # fmt: skip
def test_bad_new_conditions_are_named(tmp_path, body):
    path = _write(tmp_path, f"[watch.w]\n[watch.w.conditions]\n{body}\n")
    (line,) = watch_problems(path)
    assert line.startswith("watch.w: ")


def test_drop_uses_this_watchs_own_last_check_price(tmp_path, repo):
    path = _write(
        tmp_path,
        "[watch.w]\n[watch.w.conditions]\ndrop_pct_at_least = 10\n"
        "[watch.w2]\n[watch.w2.conditions]\ndrop_pct_at_least = 10\n",
    )
    w, w2 = load_watches(path)
    both = [w, w2]
    for day, price, ran in ((1, 1500, both), (2, 1400, [w]), (3, 1300, both)):
        run = repo.start_run(datetime(2026, 12, day, tzinfo=UTC))
        sid = repo.record_observation(
            run, _row(price), cabin_class="inside", rate_type="standard",
            member_zip=None,
        )  # fmt: skip
        for watch in ran:
            repo.record_hit(run, watch.name, sid, "inside")
        evaluate_watches(repo, run, ran)
    # w saw 1400 last (7% down to 1300: quiet); w2 last saw 1500 (13% down: fires)
    assert [(f.watch, f.condition, f.price) for f in repo.firings(run_id=run)] == [
        ("w2", "drop_pct:10", 1300)
    ]


def test_drop_amount_fires_on_dollars_since_last_look(tmp_path, repo):
    watches = _watch(tmp_path, "drop_amount_at_least = 100")
    _step(repo, watches, 1, 1500)
    run = _step(repo, watches, 2, 1450)
    assert _fired(repo, run) == []
    run = _step(repo, watches, 3, 1340)
    assert _fired(repo, run) == [("drop_amount:100", 1340, False)]


def test_below_first_seen_compares_with_the_watchs_first_price(tmp_path, repo):
    watches = _watch(tmp_path, "below_first_seen = true")
    _step(repo, watches, 1, 1500)
    run = _step(repo, watches, 2, 1600)
    assert _fired(repo, run) == []
    run = _step(repo, watches, 3, 1550)  # lower than last look, not below first
    assert _fired(repo, run) == []
    run = _step(repo, watches, 4, 1400)
    assert _fired(repo, run) == [("below_first:", 1400, False)]


def test_below_lowest_ever_uses_only_this_watchs_observations(tmp_path, repo):
    watches = _watch(tmp_path, "below_lowest_ever = true")
    _step(repo, watches, 1, 1500)
    # the store sees 1000 for the Sailing, but not through this Watch
    other = repo.start_run(datetime(2026, 12, 2, tzinfo=UTC))
    repo.record_observation(
        other, _row(1000), cabin_class="inside", rate_type="standard", member_zip=None
    )
    run = _step(repo, watches, 3, 1400)
    assert _fired(repo, run) == [("below_low:", 1400, False)]
    run = _step(repo, watches, 4, 1450)
    assert _fired(repo, run) == []
    run = _step(repo, watches, 5, 1400)  # equal to the lowest, not below it
    assert _fired(repo, run) == []
    run = _step(repo, watches, 6, 1300)
    assert _fired(repo, run) == [("below_low:", 1300, False)]


def test_new_means_new_to_this_watch_and_a_returning_sailing_is_not_new(tmp_path, repo):
    watches = _watch(tmp_path, "new_sailing = true")
    a, b = _sailing(1500, 5), _sailing(1800, 6)
    for day, rows in ((1, [a]), (2, [a, b]), (3, [a]), (4, [a, b])):
        run = _look_many(repo, "w", day, rows)
        evaluate_watches(repo, run, watches)
        fired = [(f.ship_name, f.condition) for f in repo.firings(run_id=run)]
        assert fired == ([("Ship", "new:")] if day == 2 else [])
    assert len(repo.firings()) == 1


def test_first_run_sets_baselines_only_but_thresholds_still_fire(tmp_path, repo):
    watches = _watch(
        tmp_path,
        "price_at_most = 1500\ndrop_pct_at_least = 10\nbelow_first_seen = true\n"
        "below_lowest_ever = true\nnew_sailing = true",
    )
    run = _step(repo, watches, 1, 1000)
    assert _fired(repo, run) == [("price:1500", 1000, False)]


def test_a_first_resident_observation_is_never_a_drop(tmp_path, repo):
    watches = _watch(tmp_path, "drop_pct_at_least = 10\nbelow_first_seen = true")
    _step(repo, watches, 1, 1500)
    run = _look(repo, "w", 2, _row(1000, "Resident Rate"), rate="resident")
    evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == []
    run = _look(repo, "w", 3, _row(850, "Resident Rate"), rate="resident")
    evaluate_watches(repo, run, watches)  # now a real drop within the resident series
    assert _fired(repo, run) == [
        ("drop_pct:10", 850, False),
        ("below_first:", 850, False),
    ]


def test_sold_out_rows_do_not_move_baselines_or_drop(tmp_path, repo):
    watches = _watch(tmp_path, "drop_pct_at_least = 10\nbelow_lowest_ever = true")
    _step(repo, watches, 1, 1500)
    run = _step(repo, watches, 2, 900, "Sold Out")
    assert _fired(repo, run) == []
    run = _step(repo, watches, 3, 1450)
    # still below the 1500 it saw, so the Sold Out 900 set no lowest; and no drop from 900
    assert _fired(repo, run) == [("below_low:", 1450, False)]


def _ingest(repo: Repository, watch, day: int, row: TickerRow) -> int:
    run = repo.start_run(datetime(2026, 12, day, tzinfo=UTC))
    ingest_page(repo, run, watch.search, [row], member_zip=None, cabin="inside")
    return run


def test_a_sold_out_row_without_a_price_still_resets_sold_out_to_available(
    tmp_path, repo
):
    (watch,) = _watch(tmp_path, "sold_out_to_available = true")
    for day, price, status in ((1, 1400, ""), (2, None, "Sold Out"), (3, 1400, "")):
        run = _ingest(repo, watch, day, _sailing(price, 5, status))
        evaluate_watches(repo, run, [watch])
    assert _fired(repo, run) == [("available:", 1400, False)]


def test_a_sailing_first_seen_sold_out_without_a_price_fires_on_return(tmp_path, repo):
    (watch,) = _watch(tmp_path, "sold_out_to_available = true")
    for day, price, status in ((1, None, "Sold Out"), (2, 1400, "")):
        run = _ingest(repo, watch, day, _sailing(price, 5, status))
        evaluate_watches(repo, run, [watch])
    assert _fired(repo, run) == [("available:", 1400, False)]


def test_a_search_still_drops_sold_out_rows_by_default(tmp_path, repo):
    (watch,) = _watch(tmp_path, "price_at_most = 1500")
    run = _ingest(repo, watch, 1, _sailing(None, 5, "Sold Out"))
    assert repo.sold_out_hits(run, "w") == []


def test_resume_starts_fresh_baselines_only_but_thresholds_still_fire(tmp_path, repo):
    watches = _watch(tmp_path, "price_at_most = 1500\nbelow_first_seen = true")
    _step(repo, watches, 1, 1400)  # fires price; baseline 1400
    repo.reset_watch("w")  # what `watch resume` does
    run = _step(repo, watches, 2, 1300)  # lower than the old first, but a fresh start
    assert _fired(repo, run) == [("price:1500", 1300, False)]  # threshold fires again
    run = _step(repo, watches, 3, 1200)
    assert ("below_first:", 1200, False) in _fired(repo, run)  # baselines now set


def test_a_filter_change_sets_baselines_for_newly_matching_sailings(tmp_path, repo):
    watches = _watch(tmp_path, "new_sailing = true\nprice_at_most = 1500")
    a, b = _sailing(1800, 5), _sailing(1400, 6)
    run = _look_many(repo, "w", 1, [a])
    evaluate_watches(repo, run, watches)
    path = _write(
        tmp_path,
        "[watch.w]\nregion = 9\n[watch.w.conditions]\nnew_sailing = true\n"
        "price_at_most = 1500\n",
    )
    widened = load_watches(path)  # filters changed: b newly matches
    run = _look_many(repo, "w", 2, [a, b])
    evaluate_watches(repo, run, widened)
    assert _fired(repo, run) == [("price:1500", 1400, False)]  # no "new", threshold ok
    run = _look_many(repo, "w", 3, [a, b, _sailing(1900, 7)])
    evaluate_watches(repo, run, widened)  # same filters: a later newcomer is new
    assert _fired(repo, run) == [("new:", 1900, False)]


def test_changing_only_conditions_or_pausing_is_not_a_filter_change(tmp_path, repo):
    watches = _watch(tmp_path, "new_sailing = true")
    a, b = _sailing(1800, 5), _sailing(1400, 6)
    evaluate_watches(repo, _look_many(repo, "w", 1, [a]), watches)
    path = _write(
        tmp_path,
        "[watch.w]\npaused = true\n[watch.w.conditions]\nnew_sailing = true\n"
        "price_at_most = 100\n",
    )
    run = _look_many(repo, "w", 2, [a, b])
    evaluate_watches(repo, run, load_watches(path))
    assert _fired(repo, run) == [("new:", 1400, False)]


def test_a_sailing_that_stops_matching_lapses_and_fires_when_it_returns(tmp_path, repo):
    watches = _watch(tmp_path, "price_at_most = 1500")
    for day, row in ((1, _row(1400)), (3, _row(1400))):
        if day == 3:  # day 2: the Search's filters no longer keep the Sailing
            evaluate_watches(
                repo, repo.start_run(datetime(2026, 12, 2, tzinfo=UTC)), watches
            )
        run = _look(repo, "w", day, row)
        evaluate_watches(repo, run, watches)
    assert _fired(repo, run) == [("price:1500", 1400, False)]
    assert not repo.still_firing(run)


# ---- a deal the upgrade recovered: listed by this Watch before, but with no state ----


def _forget_deal(repo: Repository, watch: str, fastdeal: int) -> None:
    """Leave a deal as the upgrade and `reparse` leave a recovered one: hits, no state."""
    for table in ("watch_state", "watch_baseline"):
        repo._db.execute(
            f"DELETE FROM {table} WHERE watch = ? AND fastdeal = ?", (watch, fastdeal)
        )
    repo._db.commit()


def test_a_recovered_deal_the_watch_listed_before_is_not_new_and_does_not_fire(
    tmp_path, repo
):
    watches = _watch(tmp_path, "new_sailing = true\nprice_at_most = 1600")
    a, b = _sailing(1500, 5), _sailing(1500, 6)
    evaluate_watches(repo, _look_many(repo, "w", 1, [a, b]), watches)
    _forget_deal(repo, "w", 6)
    run = _look_many(repo, "w", 2, [a, b])
    evaluate_watches(repo, run, watches)
    assert repo.firings(run_id=run) == []
    evaluate_watches(repo, _look_many(repo, "w", 3, [a, b]), watches)
    assert len(repo.firings()) == 2  # only the first look's price Firings


def test_a_recovered_deal_still_fires_when_its_price_crosses_after_the_baseline(
    tmp_path, repo
):
    watches = _watch(tmp_path, "price_at_most = 1400\ndrop_amount_at_least = 50")
    a, b = _sailing(1500, 5), _sailing(1500, 6)
    evaluate_watches(repo, _look_many(repo, "w", 1, [a, b]), watches)
    _forget_deal(repo, "w", 6)
    run = _look_many(repo, "w", 2, [a, replace(b, price=1350)])
    evaluate_watches(repo, run, watches)
    fired = sorted((f.fastdeal, f.condition) for f in repo.firings(run_id=run))
    assert fired == [(6, "drop_amount:50"), (6, "price:1400")]


def test_a_deal_this_watch_never_listed_is_new_even_if_a_catalog_saw_it_first(
    tmp_path, repo
):
    watches = _watch(tmp_path, "new_sailing = true")
    a, c = _sailing(1500, 5), _sailing(1500, 8)
    evaluate_watches(repo, _look_many(repo, "w", 1, [a]), watches)
    record_look(repo, datetime(2026, 12, 2, tzinfo=UTC), [c])  # a catalog run
    run = _look_many(repo, "w", 3, [a, c])
    evaluate_watches(repo, run, watches)
    assert [(f.fastdeal, f.condition) for f in repo.firings(run_id=run)] == [
        (8, "new:")
    ]


# ---- a drop that only returns to an earlier price ----


def _local_day(day: int) -> date:
    """The local day of `_look`'s run on a December day (it runs at midnight UTC)."""
    return datetime(2026, 12, day, tzinfo=UTC).astimezone().date()


def _earlier(repo: Repository, run: int) -> tuple[date, int] | None:
    (firing,) = repo.firings(run_id=run)
    return (firing.earlier.day, firing.earlier.price) if firing.earlier else None


def _prices(tmp_path: Path, repo: Repository, conditions: str, *looks) -> int:
    """Look on each (day, price[, status]); the last run."""
    watches = _watch(tmp_path, conditions)
    run = 0
    for day, price, *status in looks:
        run = _look(repo, "w", day, _row(price, *status))
        evaluate_watches(repo, run, watches)
    return run


@pytest.mark.parametrize(
    "condition", ["drop_pct_at_least = 5", "drop_amount_at_least = 50"]
)
def test_a_drop_back_to_an_earlier_price_says_when_it_was_that(
    tmp_path, repo, condition
):
    run = _prices(
        tmp_path, repo, condition, (17, 1550), (18, 1550), (19, 1699), (20, 1550)
    )
    assert _earlier(repo, run) == (_local_day(18), 1550)


def test_a_drop_to_above_an_earlier_lower_price_gives_that_price(tmp_path, repo):
    looks = ((17, 1500), (19, 1699), (20, 1550))
    run = _prices(tmp_path, repo, "drop_pct_at_least = 5", *looks)
    assert _earlier(repo, run) == (_local_day(17), 1500)


def test_a_new_low_has_no_earlier_price(tmp_path, repo):
    looks = ((17, 1600), (19, 1699), (20, 1550))
    run = _prices(tmp_path, repo, "drop_pct_at_least = 5", *looks)
    assert _earlier(repo, run) is None


def test_a_crawl_that_saw_the_same_drop_first_is_not_an_earlier_price(tmp_path, repo):
    watches = _watch(tmp_path, "drop_pct_at_least = 5")
    evaluate_watches(repo, _look(repo, "w", 19, _row(1699)), watches)
    record_look(repo, datetime(2026, 12, 20, 8, tzinfo=UTC), [_row(1550)])
    run = _look(repo, "w", 20, _row(1550))
    evaluate_watches(repo, run, watches)
    assert _earlier(repo, run) is None


def test_an_earlier_price_past_thirty_days_or_sold_out_does_not_count(tmp_path, repo):
    record_look(repo, datetime(2026, 11, 1, tzinfo=UTC), [_row(1500)])
    looks = ((17, 1500, "Sold Out"), (19, 1699), (20, 1550))
    run = _prices(tmp_path, repo, "drop_pct_at_least = 5", *looks)
    assert _earlier(repo, run) is None


def test_only_drops_look_for_an_earlier_price(tmp_path, repo):
    looks = ((18, 1550), (19, 1699), (20, 1550))
    run = _prices(tmp_path, repo, "price_at_most = 1600", *looks)
    assert _earlier(repo, run) is None
