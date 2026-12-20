from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from cruise.ports import load_ports
from cruise.queries import QueryError
from cruise.saved import problems as journey_problems
from cruise.saved_journeys import (
    InputError,
    SavedJourney,
    append_entry,
    describe_ports,
    load_journeys,
    resolve_ports,
    to_specs,
    unresolved_ports,
)

PORTS = """
[ports.1]
name = "Seattle, WA"
country = "United States"
source = "hand"
checked = true

[ports.3]
name = "Vancouver, BC"
country = "Canada"
source = "hand"
checked = true
"""

ENTRY = """
[journey.summer]
start = "Seattle"
from = "2027-05-01"
to = "2027-06-15"
end = "same"
max_days = 45
budget = 4000
revisit = false
reach = 0
top = 5
"""


def _ports(tmp_path: Path):
    path = tmp_path / "ports.toml"
    path.write_text(PORTS)
    return load_ports(path)


def _file(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "queries.toml"
    path.write_text(text)
    return path


def test_loads_an_entry_with_its_fields(tmp_path):
    saved = load_journeys(_file(tmp_path, ENTRY))
    assert saved == [
        SavedJourney(
            "summer",
            "Seattle",
            date(2027, 5, 1),
            date(2027, 6, 15),
            end="same",
            max_days=45,
            budget=4000,
            revisit=False,
            reach=0.0,
            top=5,
        )
    ]


def test_missing_file_has_no_journeys(tmp_path):
    assert load_journeys(tmp_path / "queries.toml") == []


def test_paused_flag_is_read(tmp_path):
    text = ENTRY + "paused = true\n"
    assert load_journeys(_file(tmp_path, text))[0].paused is True


@pytest.mark.parametrize(
    ("body", "word"),
    [
        ('start = "Seattle"\nfrom = "2027-05-01"\n', "to"),
        ('from = "2027-05-01"\nto = "2027-06-01"\n', "start"),
        ('start = 1\nfrom = "2027-07-01"\nto = "2027-06-01"\n', "after"),
        ('start = 1\nfrom = "May"\nto = "2027-06-01"\n', "from"),
        (
            'start = 1\nfrom = "2027-05-01"\nto = "2027-06-01"\nmax_days = "x"\n',
            "max_days",
        ),
        ('start = 1\nfrom = "2027-05-01"\nto = "2027-06-01"\nbogus = 1\n', "bogus"),
        ('start = 1\nfrom = "2027-05-01"\nto = "2027-06-01"\nrevisit = 3\n', "revisit"),
    ],
)
def test_problems_name_the_entry_and_the_reason(tmp_path, body, word):
    found = journey_problems(_file(tmp_path, f"[journey.bad]\n{body}"))
    assert len(found) == 1
    assert found[0].startswith("journey.bad:")
    assert word in found[0]


def test_valid_file_has_no_problems(tmp_path):
    assert journey_problems(_file(tmp_path, ENTRY)) == []


def test_problems_flag_ports_that_do_not_resolve(tmp_path):
    ports = _ports(tmp_path)
    text = ENTRY.replace('"Seattle"', '"Atlantis"')
    found = unresolved_ports(_file(tmp_path, text), ports)
    assert len(found) == 1
    assert "Atlantis" in found[0]


def test_to_specs_resolves_ports_and_defaults_the_end_bound(tmp_path):
    ports = _ports(tmp_path)
    saved = load_journeys(_file(tmp_path, ENTRY.replace("max_days = 45\n", "")))[0]
    (spec,) = to_specs(saved, ports)
    assert (spec.start_port, spec.end_port) == (1, 1)
    assert spec.max_days == 60
    assert spec.revisit is False


def test_to_specs_rejects_an_unknown_port(tmp_path):
    saved = SavedJourney("x", "Atlantis", date(2027, 1, 1), date(2027, 2, 1))
    with pytest.raises(InputError):
        to_specs(saved, None)


def test_append_entry_round_trips_and_keeps_the_rest_of_the_file(tmp_path):
    path = _file(tmp_path, "# mine\n[search.alaska]\nregion = 9\n")
    saved = SavedJourney(
        "My trip",
        3,
        date(2027, 5, 1),
        date(2027, 6, 1),
        end=None,
        latest_arrival=date(2027, 7, 1),
        min_sailings=2,
        reach=50.0,
        start_reach=30.0,
        end_reach=70.5,
    )
    append_entry(path, saved)
    assert path.read_text().startswith("# mine\n[search.alaska]")
    assert load_journeys(path) == [saved]
    assert journey_problems(path) == []


def test_start_and_end_reach_default_to_zero_for_old_entries(tmp_path):
    saved = load_journeys(_file(tmp_path, ENTRY))[0]
    assert (saved.start_reach, saved.end_reach) == (0.0, 0.0)


@pytest.mark.parametrize("field", ["start_reach", "end_reach"])
@pytest.mark.parametrize("bad", ["-1", '"far"'])
def test_start_and_end_reach_must_be_km_of_zero_or_more(tmp_path, field, bad):
    path = _file(tmp_path, ENTRY + f"{field} = {bad}\n")
    with pytest.raises(QueryError, match=field):
        load_journeys(path)
    assert journey_problems(path)


def test_the_default_zero_reaches_are_not_written(tmp_path):
    path = _file(tmp_path, "")
    append_entry(path, SavedJourney("a", 1, date(2027, 5, 1), date(2027, 6, 1)))
    assert "start_reach" not in path.read_text()
    assert "end_reach" not in path.read_text()


def test_append_entry_refuses_a_name_already_used(tmp_path):
    path = _file(tmp_path, "[search.dup]\nregion = 9\n")
    saved = SavedJourney("dup", 1, date(2027, 5, 1), date(2027, 6, 1))
    with pytest.raises(InputError, match="dup"):
        append_entry(path, saved)


def test_resolve_ports_takes_a_country_a_list_or_one_port(tmp_path):
    ports = _ports(tmp_path)
    assert resolve_ports("Seattle", ports, "start") == [1]
    assert resolve_ports("1, 3", ports, "start") == [1, 3]
    assert resolve_ports("Seattle, WA,Vancouver, BC", ports, "start") == [1, 3]
    assert resolve_ports("Seattle,Seattle, WA", ports, "start") == [1]
    assert resolve_ports("country:Canada", ports, "end") == [3]


def test_resolve_ports_errors_say_which_part_is_wrong(tmp_path):
    ports = _ports(tmp_path)
    with pytest.raises(InputError, match="Atlantis"):
        resolve_ports("Seattle,Atlantis", ports, "end")
    with pytest.raises(InputError, match="country 'Peru'"):
        resolve_ports("country:Peru", ports, "end")
    with pytest.raises(InputError, match="country 'Peru'"):
        resolve_ports("country:Peru", None, "end")
    with pytest.raises(InputError):
        resolve_ports("Seattle,,Vancouver", ports, "end")


def test_to_specs_makes_one_spec_per_start_sharing_the_end_ports(tmp_path):
    ports = _ports(tmp_path)
    saved = SavedJourney(
        "x", "country:United States", date(2027, 1, 1), date(2027, 2, 1), end="3,1"
    )
    specs = to_specs(saved, ports)
    assert [s.start_port for s in specs] == [1]
    assert specs[0].end_ports == (3, 1)
    assert specs[0].end_port == 3
    both = SavedJourney("x", "1,3", date(2027, 1, 1), date(2027, 2, 1), end="same")
    assert [(s.start_port, s.end_port) for s in to_specs(both, ports)] == [
        (1, 1),
        (3, 3),
    ]


def test_describe_ports_names_a_lone_port_and_echoes_anything_else(tmp_path):
    ports = _ports(tmp_path)
    assert describe_ports("seattle", [1], ports) == "Seattle, WA"
    assert describe_ports("1,3", [1, 3], ports) == "1,3"
    assert describe_ports("country:Canada", [3], ports) == "country:Canada"
    assert describe_ports(None, [], ports) == "anywhere"


def test_rank_defaults_to_cost_per_night_and_is_written_only_when_changed(tmp_path):
    path = tmp_path / "queries.toml"
    plain = SavedJourney("a", 1, date(2027, 1, 1), date(2027, 2, 1))
    append_entry(path, plain)
    assert "rank" not in path.read_text()
    append_entry(
        path, SavedJourney("b", 1, date(2027, 1, 1), date(2027, 2, 1), rank="fastest")
    )
    assert [s.rank for s in load_journeys(path)] == ["cost-per-night", "fastest"]


def test_an_unknown_rank_is_a_problem_naming_the_choices(tmp_path):
    found = journey_problems(_file(tmp_path, ENTRY + 'rank = "best"\n'))
    assert len(found) == 1
    assert "journey.summer: rank must be one of" in found[0]


def test_visit_entries_are_written_as_a_list_and_read_back(tmp_path):
    path = tmp_path / "queries.toml"
    saved = SavedJourney(
        "v",
        1,
        date(2027, 1, 1),
        date(2027, 2, 1),
        visit=(3, "Seattle, WA", "country:Canada"),
    )
    append_entry(path, saved)
    assert load_journeys(path)[0].visit == (3, "Seattle, WA", "country:Canada")


def test_to_specs_resolves_each_visit_entry_to_a_set_of_ports(tmp_path):
    ports = _ports(tmp_path)
    saved = SavedJourney(
        "v", 1, date(2027, 1, 1), date(2027, 2, 1), visit=("country:Canada", "1,3")
    )
    (spec,) = to_specs(saved, ports)
    assert spec.visit == (frozenset({3}), frozenset({1, 3}))


@pytest.mark.parametrize("value", ['"x"', "[1.5]", '[""]', "[[1]]"])
def test_a_bad_visit_value_is_a_problem(tmp_path, value):
    found = journey_problems(_file(tmp_path, ENTRY + f"visit = {value}\n"))
    assert len(found) == 1
    assert "visit" in found[0]


def test_min_connect_defaults_to_one_and_is_written_only_when_changed(tmp_path):
    path = tmp_path / "queries.toml"
    append_entry(path, SavedJourney("a", 1, date(2027, 1, 1), date(2027, 2, 1)))
    assert "min_connect" not in path.read_text()
    append_entry(
        path,
        SavedJourney("b", 1, date(2027, 1, 1), date(2027, 2, 1), min_connect=0),
    )
    assert "min_connect = 0" in path.read_text()
    assert [s.min_connect for s in load_journeys(path)] == [1, 0]


def test_a_saved_journey_without_min_connect_searches_with_the_default(tmp_path):
    path = tmp_path / "queries.toml"
    path.write_text(ENTRY)
    (saved,) = load_journeys(path)
    (spec,) = to_specs(saved, _ports(tmp_path))
    assert spec.min_connect == 1
    assert to_specs(replace(saved, min_connect=3), _ports(tmp_path))[0].min_connect == 3
