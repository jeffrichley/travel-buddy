"""The daily job's `run`, in a throwaway repo and HOME with every tool it calls faked."""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "morning-look.sh"


@pytest.fixture
def morning(tmp_path: Path):
    """Run the job on a branch with a `cruise look` that does `look`; its notices."""
    tools, repo = tmp_path / "bin", tmp_path / "repo"
    for folder in (tools, repo / "scripts", tmp_path / "Library" / "Logs"):
        folder.mkdir(parents=True)
    shutil.copy(SCRIPT, repo / "scripts")
    notices = tmp_path / "notices"

    def fake(name: str, body: str) -> None:
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o755)

    def run(
        *,
        branch: str = "main",
        look: str = "exit 0",
        online: bool = True,
        notifier_code: int = 0,
    ) -> tuple[int, str]:
        fake("git", f"echo {branch}")
        fake("route", f"exit {0 if online else 1}")
        fake("sleep", "exit 0")
        fake("dscacheutil", "echo ip_address: 192.0.2.1")
        fake("uv", look)
        fake(
            "terminal-notifier",
            f'printf "%s\\n" "$@" >> "{notices}"; exit {notifier_code}',
        )
        done = subprocess.run(
            ["/bin/sh", str(repo / "scripts" / SCRIPT.name), "run"],
            env={"HOME": str(tmp_path), "PATH": f"{tools}:/usr/bin:/bin"},
            check=False,
            timeout=30,
        )
        return done.returncode, notices.read_text() if notices.exists() else ""

    return run


def test_a_run_that_works_sends_no_failure_notice(morning):
    assert morning() == (0, "")


def test_a_run_skipped_off_main_says_which_branch(morning):
    code, notice = morning(branch="ticket/9")
    assert code == 1
    assert "ticket/9" in notice


def test_a_failed_look_gives_its_last_line_and_opens_the_log(morning):
    code, notice = morning(
        look='echo start; echo "site stopped answering"; echo; exit 1'
    )
    assert code == 1
    assert "site stopped answering\n" in notice
    assert "start" not in notice
    assert "cruise-morning-look.log" in notice


def test_a_run_with_no_network_says_so(morning):
    code, notice = morning(online=False)
    assert code == 1
    assert "no network" in notice


def test_a_failure_that_printed_nothing_gives_its_exit_code(morning):
    _, notice = morning(look="exit 3")
    assert "exit code 3" in notice


def test_a_run_that_is_stopped_says_so(morning):
    code, notice = morning(look="kill -TERM $PPID; exec /bin/sleep 20")
    assert code == 143
    assert "Stopped" in notice


def test_a_notifier_that_fails_keeps_the_runs_own_exit_code(morning):
    code, _ = morning(look="exit 3", notifier_code=5)
    assert code == 3


def test_a_failure_notice_never_replaces_a_price_alert(morning):
    _, notice = morning(look="exit 1")
    assert "-group\ncruise-failed\n" in notice
