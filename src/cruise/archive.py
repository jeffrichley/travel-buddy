"""The raw-page archive: every fetched page kept gzipped under its run, forever."""

import gzip
from pathlib import Path


def save_page(store: Path, run_id: int, seq: int, text: str) -> str:
    """Write one page into the archive.

    Args:
        store: The store directory.
        run_id: The run that fetched it.
        seq: The page's position within the run (1-based).
        text: The response body.

    Returns:
        The path relative to `store`, for the repository's page index.
    """
    relative = f"raw/run-{run_id:04d}/{seq:05d}.html.gz"
    path = store / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(text.encode()))
    return relative


def read_page(store: Path, relative: str) -> str:
    """Read a page back by the path `save_page` returned."""
    return gzip.decompress((store / relative).read_bytes()).decode()
