from pathlib import Path

from cruise.crawl import PARENT_REGIONS, REGIONS
from cruise.regions import SITE_REGIONS, parse_region_names, region_name

SAMPLE = Path(__file__).parent / "samples" / "region-select.html"


def test_names_parse_from_the_sites_region_list():
    names = parse_region_names(SAMPLE.read_text())
    assert names[9] == "Alaska"
    assert names[31] == "Alaska Cruise & Land Tour"
    assert 0 not in names


def test_static_table_matches_the_saved_site_list():
    assert SITE_REGIONS == parse_region_names(SAMPLE.read_text())


def test_every_crawled_leaf_and_parent_region_has_a_name():
    for region in (*REGIONS, *PARENT_REGIONS):
        assert region_name(region) != f"Region {region}"


def test_a_page_without_the_list_gives_no_names():
    assert parse_region_names("<html></html>") == {}


def test_unlisted_and_missing_regions_have_fallback_labels():
    assert region_name(9999) == "Region 9999"
    assert region_name(None) == "Unknown region"
