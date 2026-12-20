import json
import sys
import textwrap
from datetime import UTC, datetime
from pathlib import Path

from cruise import saved
from cruise.cli import Deps, app
from cruise.cookies import COOKIE_NAMES
from cruise.http import SITE, Page
from cruise.queries import QueryError, load_searches
from cruise.report import build_report
from cruise.repository import Repository
from helpers import FakeBrowser, FakeFetcher, watch_row

SAMPLE = (
    Path(__file__).parent / "samples" / "ticker-alaska-jun2027-balcony.html"
).read_text()
URL = f"{SITE}/ticker.cfm?sm=20276&tm=20276&r=9"
FILE = textwrap.dedent(
    """\
    # my cruises
    [search.alaska]
    from = "2027-06"
    to = "2027-06"
    region = 9

    [watch.cheap]  # the cheap one
    region = 9
    [watch.cheap.conditions]
    price_at_most = 1500

    [journey.loop]
    start = 1
    from = "2027-05-01"
    to = "2027-06-01"
    """
)


def _deps(home: Path, editor=None, fetcher=None) -> Deps:
    (home / "queries.toml").write_text(FILE)
    kw = {"editor": editor} if editor else {}
    return Deps(
        home,
        FakeBrowser({}),
        lambda _cookies: fetcher or FakeFetcher({}),
        clock=lambda: datetime(2026, 12, 18, 9, 0, tzinfo=UTC),
        **kw,
    )


def _text(home: Path) -> str:
    return (home / "queries.toml").read_text()


def test_list_and_show_work_on_all_three_kinds(cli, tmp_path):
    deps = _deps(tmp_path)
    for kind, name in (("search", "alaska"), ("watch", "cheap"), ("journey", "loop")):
        listed = cli.invoke(app, [kind, "list"], obj=deps)
        assert name in listed.output
        shown = cli.invoke(app, [kind, "show", name], obj=deps)
        assert f"[{kind}.{name}]" in shown.output
    assert (
        "price_at_most" in cli.invoke(app, ["watch", "show", "cheap"], obj=deps).output
    )
    assert (
        "No such watch: nope"
        in cli.invoke(app, ["watch", "show", "nope"], obj=deps).output
    )


def test_list_of_an_empty_file_says_so(cli, tmp_path):
    deps = Deps(tmp_path, FakeBrowser({}), lambda _c: FakeFetcher({}))
    for kind, plural in (
        ("journey", "journeys"),
        ("search", "searches"),
        ("watch", "watches"),
    ):
        listed = cli.invoke(app, [kind, "list"], obj=deps)
        assert f"No {plural} saved" in listed.output


def test_pause_and_resume_edit_the_file_and_keep_comments(cli, tmp_path):
    deps = _deps(tmp_path)
    for kind, name in (("search", "alaska"), ("watch", "cheap"), ("journey", "loop")):
        assert cli.invoke(app, [kind, "pause", name], obj=deps).exit_code == 0
    assert saved.paused_names(tmp_path / "queries.toml", "watch") == ["cheap"]
    assert saved.paused_names(tmp_path / "queries.toml", "journey") == ["loop"]
    assert "paused" in cli.invoke(app, ["search", "list"], obj=deps).output
    assert "# my cruises" in _text(tmp_path)
    assert "# the cheap one" in _text(tmp_path)
    for kind, name in (("search", "alaska"), ("watch", "cheap"), ("journey", "loop")):
        assert cli.invoke(app, [kind, "resume", name], obj=deps).exit_code == 0
    assert _text(tmp_path) == FILE


def test_pause_works_when_the_main_watch_table_is_missing(cli, tmp_path):
    (tmp_path / "queries.toml").write_text("[watch.w.conditions]\nprice_at_most = 5\n")
    deps = Deps(tmp_path, FakeBrowser({}), lambda _c: FakeFetcher({}))
    assert cli.invoke(app, ["watch", "pause", "w"], obj=deps).exit_code == 0
    assert saved.paused_names(tmp_path / "queries.toml", "watch") == ["w"]


def test_rm_drops_every_table_of_the_entry_only(cli, tmp_path):
    deps = _deps(tmp_path)
    result = cli.invoke(app, ["watch", "rm", "cheap"], obj=deps)
    assert "history stays" in result.output
    assert "cheap" not in _text(tmp_path)
    assert "[search.alaska]" in _text(tmp_path)
    assert "[journey.loop]" in _text(tmp_path)
    assert cli.invoke(app, ["watch", "rm", "cheap"], obj=deps).exit_code == 1


def test_a_layout_the_tool_cannot_edit_is_refused_and_untouched(cli, tmp_path):
    (tmp_path / "queries.toml").write_text("[search]\nalaska = { region = 9 }\n")
    deps = Deps(tmp_path, FakeBrowser({}), lambda _c: FakeFetcher({}))
    for command in ("rm", "pause"):
        result = cli.invoke(app, ["search", command, "alaska"], obj=deps)
        assert result.exit_code == 1
        assert "cannot edit" in result.output
    assert _text(tmp_path) == "[search]\nalaska = { region = 9 }\n"
    result = cli.invoke(app, ["rename", "alaska", "other"], obj=deps)
    assert "cannot edit" in result.output


def _editor(*versions: str):
    """An editor that writes each version in turn, remembering what it was given."""
    given: list[str] = []
    queue = list(versions)

    def edit(path: Path) -> int:
        given.append(path.read_text())
        if queue:
            path.write_text(queue.pop(0))
        return 0

    edit.given = given  # type: ignore[attr-defined]
    return edit


def test_edit_saves_a_valid_change_in_place(cli, tmp_path):
    editor = _editor("[search.alaska]\nregion = 12\n")
    deps = _deps(tmp_path, editor)
    result = cli.invoke(app, ["search", "edit", "alaska"], obj=deps)
    assert result.exit_code == 0, result.output
    assert editor.given[0].startswith("[search.alaska]")
    (search,) = load_searches(tmp_path / "queries.toml")
    assert search.region == 12
    assert _text(tmp_path).startswith("# my cruises\n[search.alaska]\nregion = 12")
    assert "[watch.cheap]" in _text(tmp_path)


def test_edit_reopens_on_error_until_valid(cli, tmp_path):
    bad = "[search.alaska]\nregoin = 9\n"
    editor = _editor(bad, "[search.alaska]\nregion = 3\n")
    deps = _deps(tmp_path, editor)
    result = cli.invoke(app, ["search", "edit", "alaska"], obj=deps)
    assert result.exit_code == 0
    assert "unknown field regoin" in result.output
    assert len(editor.given) == 2
    assert editor.given[1] == bad  # reopened on what was typed
    assert load_searches(tmp_path / "queries.toml")[0].region == 3


def test_edit_gives_up_when_the_error_is_left_unfixed(cli, tmp_path):
    editor = _editor("[search.alaska]\nregoin = 9\n", "[search.alaska]\nregoin = 9\n")
    deps = _deps(tmp_path, editor)
    result = cli.invoke(app, ["search", "edit", "alaska"], obj=deps)
    assert result.exit_code == 1
    assert _text(tmp_path) == FILE


def test_edit_rejects_a_rename_toml_errors_and_a_failing_editor(cli, tmp_path):
    for text, reason in (
        ("[search.other]\nregion = 9\n", "only [search.alaska]"),
        ("[search.alaska\n", "not valid toml"),
        ("", "only [search.alaska]"),
    ):
        editor = _editor(text, text)
        deps = _deps(tmp_path, editor)
        result = cli.invoke(app, ["search", "edit", "alaska"], obj=deps)
        assert reason in result.output
        assert _text(tmp_path) == FILE
    result = cli.invoke(
        app, ["search", "edit", "alaska"], obj=_deps(tmp_path, lambda _p: 1)
    )
    assert "editor failed" in result.output


GOOD_LOOP = '[journey.loop]\nstart = 1\nfrom = "2027-05-01"\nto = "2027-06-01"\n'


def test_edit_a_watch_and_a_journey(cli, tmp_path):
    watch = "[watch.cheap]\nregion = 9\n[watch.cheap.conditions]\nprice_at_most = 900\n"
    deps = _deps(tmp_path, _editor(watch))
    assert cli.invoke(app, ["watch", "edit", "cheap"], obj=deps).exit_code == 0
    assert "price_at_most = 900" in _text(tmp_path)
    deps = _deps(tmp_path, _editor("[journey.loop]\npaused = 3\n", GOOD_LOOP))
    result = cli.invoke(app, ["journey", "edit", "loop"], obj=deps)
    assert "paused must be true or false" in result.output
    assert result.exit_code == 0


def test_the_default_editor_runs_dollar_editor(cli, tmp_path, monkeypatch):
    script = tmp_path / "fake_editor.py"
    script.write_text(
        "import sys\nopen(sys.argv[1], 'w').write('[search.alaska]\\nregion = 21\\n')\n"
    )
    monkeypatch.setenv("EDITOR", f"{sys.executable} {script}")
    deps = _deps(tmp_path)
    assert cli.invoke(app, ["search", "edit", "alaska"], obj=deps).exit_code == 0
    assert load_searches(tmp_path / "queries.toml")[0].region == 21


def test_rename_rewrites_the_file_and_the_store(cli, tmp_path):
    deps = _deps(tmp_path)
    repo = Repository(tmp_path / "cruise.db")
    run = repo.start_run(datetime(2026, 12, 1, tzinfo=UTC))
    repo.record_page(run, "cheap", "u", "p")
    repo.put_filter_hash("cheap", "h")
    repo.put_watch_state("cheap", _sailing(repo, run), "inside", "standard", "price:1500",
                         active=True, last_price=1, fired_price=1, seen_run=run)  # fmt: skip
    repo.close()
    result = cli.invoke(app, ["rename", "cheap", "bargain"], obj=deps)
    assert result.exit_code == 0, result.output
    text = _text(tmp_path)
    assert "[watch.bargain]" in text
    assert "[watch.bargain.conditions]" in text
    assert "cheap" not in text.replace("# the cheap one", "")
    repo = Repository(tmp_path / "cruise.db")
    try:
        assert not repo.has_history("cheap")
        assert repo.has_history("bargain")
        assert repo.filter_hash("bargain") == "h"
        assert [p.search_name for p in repo.pages()] == ["bargain"]
    finally:
        repo.close()


def _sailing(repo: Repository, run: int) -> int:
    return repo.record_observation(
        run,
        watch_row(1000),
        cabin_class="inside",
        rate_type="standard",
        member_zip=None,
    )


def test_rename_refuses_unknown_taken_and_historied_names(cli, tmp_path):
    deps = _deps(tmp_path)
    assert (
        "No saved query called x"
        in cli.invoke(app, ["rename", "x", "y"], obj=deps).output
    )
    assert (
        "already exists"
        in cli.invoke(app, ["rename", "cheap", "alaska"], obj=deps).output
    )
    repo = Repository(tmp_path / "cruise.db")
    repo.put_filter_hash("old-ghost", "h")
    repo.close()
    result = cli.invoke(app, ["rename", "cheap", "old-ghost"], obj=deps)
    assert result.exit_code == 1
    assert "already holds history" in result.output
    assert _text(tmp_path) == FILE


def test_rename_quotes_awkward_names(cli, tmp_path):
    deps = _deps(tmp_path)
    assert cli.invoke(app, ["rename", "loop", "my loop"], obj=deps).exit_code == 0
    assert '[journey."my loop"]' in _text(tmp_path)
    assert "my loop" in cli.invoke(app, ["journey", "list"], obj=deps).output


def _look_setup(home: Path):
    (home / "cookies.json").write_text(json.dumps({n: "v" for n in COOKIE_NAMES}))
    fetcher = FakeFetcher({URL: Page(URL, 200, SAMPLE)})
    return _deps(home, fetcher=fetcher), fetcher


def test_look_skips_paused_runs_them_once_when_named_and_does_not_resume(cli, tmp_path):
    deps, fetcher = _look_setup(tmp_path)
    cli.invoke(app, ["search", "pause", "alaska"], obj=deps)
    cli.invoke(app, ["watch", "pause", "cheap"], obj=deps)
    result = cli.invoke(app, ["look", "--no-open", "--no-journeys"], obj=deps)
    assert fetcher.requested == []
    assert "Nothing to run" in result.output
    result = cli.invoke(app, ["look", "alaska", "--no-open"], obj=deps)
    assert result.exit_code == 0, result.output
    assert fetcher.requested == [URL]
    assert saved.paused_names(tmp_path / "queries.toml", "search") == ["alaska"]


def test_report_shows_paused_queries_on_one_jump_bar_line_only(cli, tmp_path):
    deps, _ = _look_setup(tmp_path)
    cli.invoke(app, ["look", "--no-open", "--no-journeys"], obj=deps)
    cli.invoke(app, ["search", "pause", "alaska"], obj=deps)
    cli.invoke(app, ["journey", "pause", "loop"], obj=deps)
    cli.invoke(app, ["report"], obj=deps)
    html = (tmp_path / "report.html").read_text()
    assert 'class="paused">Paused: alaska, loop</span>' in html
    assert 'id="search-alaska"' not in html
    assert html.index("Paused:") < html.index("<main>")


def test_deleted_history_is_kept_and_returns_when_the_name_is_readded(cli, tmp_path):
    deps, _ = _look_setup(tmp_path)
    cli.invoke(app, ["look", "--no-open", "--no-journeys"], obj=deps)
    cli.invoke(app, ["search", "rm", "alaska"], obj=deps)
    cli.invoke(app, ["report"], obj=deps)
    assert 'id="search-alaska"' not in (tmp_path / "report.html").read_text()
    repo = Repository(tmp_path / "cruise.db")
    try:
        assert repo.has_history("alaska")
        (tmp_path / "queries.toml").write_text(FILE)
        searches = load_searches(tmp_path / "queries.toml")
        html = build_report(repo, searches)
    finally:
        repo.close()
    assert 'id="search-alaska"' in html
    assert "Carnival Legend" in html


def test_resume_clears_the_watchs_state_and_baselines(cli, tmp_path):
    deps = _deps(tmp_path)
    repo = Repository(tmp_path / "cruise.db")
    run = repo.start_run(datetime(2026, 12, 1, tzinfo=UTC))
    sid = _sailing(repo, run)
    repo.put_watch_baseline("cheap", sid, "inside", "standard", run_id=run, price=9)
    repo.put_watch_state("cheap", sid, "inside", "standard", "price:1500",
                         active=True, last_price=9, fired_price=9, seen_run=run)  # fmt: skip
    repo.close()
    cli.invoke(app, ["watch", "pause", "cheap"], obj=deps)
    cli.invoke(app, ["watch", "resume", "cheap"], obj=deps)
    repo = Repository(tmp_path / "cruise.db")
    try:
        assert repo.watch_baseline("cheap", sid, "inside", "standard") is None
        assert (
            repo.watch_state("cheap", sid, "inside", "standard", "price:1500") is None
        )
    finally:
        repo.close()


def test_check_names_a_bad_journey_entry(cli, tmp_path):
    (tmp_path / "queries.toml").write_text(
        GOOD_LOOP.replace("loop", "j") + "paused = 1\n"
    )
    deps = Deps(tmp_path, FakeBrowser({}), lambda _c: FakeFetcher({}))
    result = cli.invoke(app, ["check"], obj=deps)
    assert result.exit_code == 1
    assert "journey.j: paused must be true or false" in result.output


def test_validate_entry_helpers_raise_query_errors():
    for text in ("[search.a]\nregoin = 1\n", "x = 1\n"):
        try:
            saved.validate_entry(text, "search", "a")
        except QueryError:
            continue
        raise AssertionError(text)
