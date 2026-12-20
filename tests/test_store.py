from pathlib import Path

import platformdirs

from cruise.store import store_dir


def test_cruise_home_overrides_the_store_dir(tmp_path: Path) -> None:
    assert store_dir({"CRUISE_HOME": str(tmp_path / "x")}) == tmp_path / "x"


def test_store_dir_defaults_to_the_platform_user_data_dir() -> None:
    assert store_dir({}) == Path(platformdirs.user_data_dir("cruise"))


def test_empty_cruise_home_is_ignored() -> None:
    assert store_dir({"CRUISE_HOME": ""}) == Path(platformdirs.user_data_dir("cruise"))
