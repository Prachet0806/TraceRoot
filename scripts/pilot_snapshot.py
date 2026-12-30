"""Create or restore a consistent SQLite copy without modifying the source."""

from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def copy_database(source: Path, destination: Path) -> None:
    if not source.is_file() or destination.exists():
        raise ValueError("Source must exist and destination must not exist")
    # closing() releases the file handles; sqlite3's own context manager only commits.
    with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)
            result = dst.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                raise ValueError(f"Snapshot integrity check failed: {result}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: pilot_snapshot.py SOURCE_DB NEW_DESTINATION_DB")
    copy_database(Path(sys.argv[1]), Path(sys.argv[2]))
