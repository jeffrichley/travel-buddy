"""Suite-wide fixtures: the environment pinned once, and the CLI runner."""

from collections.abc import Iterator

import pytest
from typer.testing import CliRunner


@pytest.fixture(autouse=True)
def _pinned_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[None]:
    # A test that runs the CLI with its default Deps must never open the real store
    # (one did, and migrated it).
    monkeypatch.setenv("CRUISE_HOME", str(tmp_path_factory.mktemp("cruise-home")))
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("CI", raising=False)
    # A test that builds Deps without its own open_report must never open a real
    # browser tab (every check run did, once per such test).
    monkeypatch.setattr("webbrowser.open", lambda *_a, **_k: True)
    yield


@pytest.fixture
def cli() -> CliRunner:
    return CliRunner()
