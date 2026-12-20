"""Desktop notifications on the Mac, through `terminal-notifier` (Homebrew)."""

import subprocess
from pathlib import Path

_TIMEOUT_SECONDS = 30


class NotifyError(RuntimeError):
    """The notification could not be shown."""


def notify(title: str, text: str, opens: Path) -> None:
    """Show one notification; clicking it opens a file.

    Args:
        title: Its title.
        text: Its body.
        opens: The file a click opens.

    Raises:
        NotifyError: `terminal-notifier` is missing, failed or hung.
    """
    command = ["terminal-notifier", "-title", title, "-message", text]
    command += ["-open", opens.as_uri(), "-group", "cruise"]
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=_TIMEOUT_SECONDS)  # fmt: skip
    except (OSError, subprocess.SubprocessError) as err:
        raise NotifyError(str(err)) from err
