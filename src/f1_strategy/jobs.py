"""Gemeinsames Laufprotokoll für künftige Daten- und Modellupdates."""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from collections.abc import Iterator

from .storage import initialize_workspace


@contextmanager
def track_update(root: Path, job: str) -> Iterator[int]:
    """Start und Ergebnis persistieren und Fehler an den Aufrufer weitergeben."""
    database = initialize_workspace(root)
    with closing(sqlite3.connect(database)) as connection:
        with connection:
            cursor = connection.execute(
                "INSERT INTO update_runs (job, status) VALUES (?, 'running')", (job,)
            )
            run_id = cursor.lastrowid

        status = "failed"
        try:
            yield run_id
            status = "succeeded"
        finally:
            with connection:
                connection.execute(
                    "UPDATE update_runs SET status = ?, finished_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (status, run_id),
                )
