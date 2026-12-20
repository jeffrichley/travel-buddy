import stat
from pathlib import Path

import pytest

from cruise.notify import NotifyError, notify


def _notifier(folder: Path, body: str) -> None:
    """A stand-in `terminal-notifier` on the PATH."""
    script = folder / "terminal-notifier"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)


def test_notify_passes_the_text_and_the_file_a_click_opens(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", f"{tmp_path}:/bin:/usr/bin")
    _notifier(tmp_path, f'printf "%s|" "$@" > "{tmp_path}/args"')
    notify("Two alerts", "a\nb", tmp_path / "report.html")
    args = (tmp_path / "args").read_text()
    assert "Two alerts|" in args
    assert "a\nb|" in args
    assert (tmp_path / "report.html").as_uri() in args


def test_notify_says_when_the_notifier_fails_or_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(NotifyError):
        notify("t", "x", tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path}:/bin")
    _notifier(tmp_path, "exit 3")
    with pytest.raises(NotifyError):
        notify("t", "x", tmp_path)
