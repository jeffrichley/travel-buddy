import stat
from pathlib import Path

import pytest

from cruise.cookies import COOKIE_NAMES, load_cookies, save_cookies


def test_the_six_session_cookies_are_named() -> None:
    assert COOKIE_NAMES == (
        "CFID",
        "CFTOKEN",
        "VTG_COOKIE",
        "VTG",
        "VTGID",
        "TSPD_101",
    )


def test_saved_cookies_load_back_and_the_file_is_mode_600(tmp_path: Path) -> None:
    path = tmp_path / "store" / "cookies.json"
    jar = dict.fromkeys(COOKIE_NAMES, "v")
    save_cookies(path, jar)
    assert load_cookies(path) == jar
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_only_the_six_session_cookies_are_kept(tmp_path: Path) -> None:
    path = tmp_path / "cookies.json"
    jar = dict.fromkeys(COOKIE_NAMES, "v") | {"_ga": "tracking"}
    save_cookies(path, jar)
    assert set(load_cookies(path)) == set(COOKIE_NAMES)


def test_saving_with_a_cookie_missing_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "cookies.json"
    with pytest.raises(ValueError, match="TSPD_101"):
        save_cookies(path, dict.fromkeys(COOKIE_NAMES[:-1], "v"))
    assert not path.exists()


def test_loading_with_no_file_returns_nothing(tmp_path: Path) -> None:
    assert load_cookies(tmp_path / "none.json") is None
