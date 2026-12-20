from cruise.config import Politeness, member_email, politeness, politeness_problems


def test_member_email_is_read_from_config(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('member_zip = "12345"\nmember_email = "me@example.com"\n')
    assert member_email(path) == "me@example.com"


def test_member_email_is_none_without_file_or_key(tmp_path):
    path = tmp_path / "config.toml"
    assert member_email(path) is None
    path.write_text('member_zip = "12345"\n')
    assert member_email(path) is None


def test_politeness_defaults_without_a_file(tmp_path):
    assert politeness(tmp_path / "config.toml") == Politeness(3.0, 50, 30.0, 1000)
    assert politeness_problems(tmp_path / "config.toml") == []


def test_politeness_is_read_from_config(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        "fetch_interval_seconds = 5\npause_every_pages = 20\n"
        "pause_seconds = 12.5\nmax_pages = 300\n"
    )
    assert politeness(path) == Politeness(5, 20, 12.5, 300)
    assert politeness_problems(path) == []


def test_politeness_rejects_non_positive_and_non_numbers(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        'fetch_interval_seconds = 0\npause_every_pages = 2.5\npause_seconds = "x"\n'
        "max_pages = -1\n"
    )
    assert len(politeness_problems(path)) == 4
    assert politeness(path) == Politeness()
