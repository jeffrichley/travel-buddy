import gzip
from pathlib import Path

from cruise.archive import read_page, save_page


def test_page_is_kept_gzipped_under_its_run(tmp_path: Path):
    rel = save_page(tmp_path, 3, 1, "<html>café</html>")
    assert rel.startswith("raw/run-0003/")
    assert (
        gzip.decompress((tmp_path / rel).read_bytes()).decode() == "<html>café</html>"
    )


def test_pages_in_one_run_get_distinct_paths(tmp_path: Path):
    assert save_page(tmp_path, 3, 1, "a") != save_page(tmp_path, 3, 2, "b")


def test_read_page_round_trips(tmp_path: Path):
    assert read_page(tmp_path, save_page(tmp_path, 1, 1, "héllo")) == "héllo"
