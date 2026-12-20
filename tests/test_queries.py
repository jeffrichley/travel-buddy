from pathlib import Path

import pytest

from cruise.queries import QueryError, load_searches, problems, ticker_url

BASE = "https://www.vacationstogo.com/ticker.cfm"


def _load(tmp_path: Path, text: str):
    path = tmp_path / "queries.toml"
    path.write_text(text)
    return load_searches(path)


def test_missing_file_means_no_searches(tmp_path):
    assert load_searches(tmp_path / "queries.toml") == []


def test_named_searches_load_in_file_order(tmp_path):
    searches = _load(
        tmp_path,
        """
[search.alaska-june]
from = "2027-06"
to = "2027-06"
region = 9

[search.anything]
""",
    )
    assert [s.name for s in searches] == ["alaska-june", "anything"]
    assert searches[0].region == 9


def test_month_range_and_region_map_to_ticker_params(tmp_path):
    [search] = _load(
        tmp_path, '[search.a]\nfrom = "2027-06"\nto = "2027-12"\nregion = 9\n'
    )
    assert ticker_url(search) == f"{BASE}?sm=20276&tm=202712&r=9"


def test_day_precision_adds_day_params(tmp_path):
    [search] = _load(tmp_path, '[search.a]\nfrom = "2027-06-05"\nto = "2027-06-20"\n')
    assert ticker_url(search) == f"{BASE}?sm=20276&tm=20276&sd=5&td=20"


def test_search_without_filters_fetches_the_bare_ticker(tmp_path):
    [search] = _load(tmp_path, "[search.a]\n")
    assert ticker_url(search) == BASE


@pytest.mark.parametrize(
    "body",
    [
        '[search.a]\nfrom = "June 2027"\n',
        '[search.a]\nregion = "alaska"\n',
        "[search.a]\nbogus = 1\n",
        "search = 3\n",
    ],
)
def test_invalid_entries_raise_naming_the_problem(tmp_path, body):
    with pytest.raises(QueryError):
        _load(tmp_path, body)


def test_site_side_filters_map_to_ticker_params_with_or_as_repeated_keys(tmp_path):
    [search] = _load(
        tmp_path,
        """[search.a]
region = 9
line = [12, 15]
ship = 932
length = 2
depart_from = [8, 1790]
visits = 218
round_trip = true
""",
    )
    assert ticker_url(search) == (
        f"{BASE}?r=9&l=12&l=15&s=932&n=2&d=8&d=1790&v=218&rt=1"
    )


def test_cabin_classes_default_to_inside_and_each_gets_its_own_url(tmp_path):
    [plain, multi] = _load(
        tmp_path,
        '[search.a]\n[search.b]\ncabin = ["inside", "balcony", "suite"]\nregion = 9\n',
    )
    assert plain.cabins == ("inside",)
    assert [ticker_url(multi, c) for c in multi.cabins] == [
        f"{BASE}?r=9",
        f"{BASE}?r=9&rm=2",
        f"{BASE}?r=9&rm=3",
    ]


def test_post_parse_filters_load_without_touching_the_url(tmp_path):
    [search] = _load(
        tmp_path,
        """[search.a]
one_way = true
start_port = [8]
end_port = 253
max_price = 2000
max_per_night = 300
min_discount = 40
min_nights = 7
max_nights = 10
status = ["reduced-again"]
include_sold_out = true
""",
    )
    assert ticker_url(search) == BASE
    assert search.one_way is True
    assert search.start_ports == (8,)
    assert search.end_ports == (253,)
    assert (search.max_price, search.max_per_night, search.min_discount) == (
        2000,
        300,
        40,
    )
    assert (search.min_nights, search.max_nights) == (7, 10)
    assert search.status == ("reduced-again",)
    assert search.include_sold_out is True


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ('[search.a]\ncabin = "penthouse"\n', "cabin"),
        ('[search.a]\nstatus = ["glittery"]\n', "status"),
        ("[search.a]\nline = []\n", "line"),
        ('[search.a]\nline = ["x"]\n', "line"),
        ('[search.a]\nmax_price = "cheap"\n', "max_price"),
        ("[search.a]\nround_trip = true\none_way = true\n", "round_trip"),
        ("[search.a]\nmin_nights = 9\nmax_nights = 7\n", "nights"),
        ("[search.a]\nround_trip = 1\n", "round_trip"),
    ],
)
def test_invalid_filters_name_the_search_and_the_field(tmp_path, body, reason):
    with pytest.raises(QueryError, match=rf"search\.a: .*{reason}"):
        _load(tmp_path, body)


def test_problems_lists_every_bad_entry_with_name_and_reason(tmp_path):
    path = tmp_path / "queries.toml"
    path.write_text(
        '[search.ok]\n[search.bad1]\nbogus = 1\n[search.bad2]\nregion = "x"\n'
    )
    found = problems(path)
    assert len(found) == 2
    assert found[0].startswith("search.bad1:")
    assert found[1].startswith("search.bad2:")


def test_problems_reports_broken_toml_and_is_empty_when_fine(tmp_path):
    path = tmp_path / "queries.toml"
    assert problems(path) == []
    path.write_text("[search.a\n")
    [one] = problems(path)
    assert "queries.toml" in one
