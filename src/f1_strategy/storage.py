"""Lokaler Arbeitsbereich und persistente Metadaten."""

import sqlite3
from contextlib import closing
from pathlib import Path


def initialize_workspace(root: Path) -> Path:
    """Arbeitsverzeichnisse und Datenbank bei Bedarf anlegen."""
    for directory in ("raw", "processed", "models"):
        (root / directory).mkdir(parents=True, exist_ok=True)

    database = root / "metadata.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS update_runs (
                id INTEGER PRIMARY KEY,
                job TEXT NOT NULL,
                started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                finished_at TEXT,
                status TEXT NOT NULL CHECK (status IN ('running', 'succeeded', 'failed'))
            )
            """
        )
    return database
