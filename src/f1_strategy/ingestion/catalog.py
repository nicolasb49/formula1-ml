"""Transactional partition catalogue with immutable, compressed Parquet files."""

import sqlite3
import time
from pathlib import Path
from uuid import uuid4

from f1_strategy.processing.validation import unique_observations
from f1_strategy.storage import initialize_workspace


class Catalog:
    def __init__(self, root: Path, refresh=False):
        self.base = root / "processed"
        self.db = sqlite3.connect(initialize_workspace(root))
        self.db.row_factory = sqlite3.Row
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS partitions (
                name TEXT PRIMARY KEY, status TEXT NOT NULL, attempted REAL NOT NULL,
                path TEXT, rows INTEGER NOT NULL DEFAULT 0, detail TEXT NOT NULL
            )
        """)
        self.refresh = refresh
        self.errors = 0

    def current(self, name):
        row = self.db.execute("SELECT path FROM partitions WHERE name=?", (name,)).fetchone()
        if row and row["path"]:
            path = self.base / row["path"]
            if path.is_file():
                return path
        return None

    def fetch(self, name, keys, loader, ttl=None, *, required=()):
        """Cache a complete partition. A failed refresh preserves its last good version."""
        old = self.db.execute("SELECT * FROM partitions WHERE name=?", (name,)).fetchone()
        path = self.base / old["path"] if old and old["path"] else None
        exists = bool(path and path.is_file())
        if old and not self.refresh:
            age = time.time() - old["attempted"]
            if old["status"] == "partial" and exists and age < 86400:
                return path
            if old["status"] == "ok" and exists and (ttl is None or age < ttl):
                return path
            if old["status"] == "empty" and age < 86400 and (not path or exists):
                return path

        new_path = None
        try:
            frame = loader()
            if frame.empty:
                self.record(name, "empty", "Quelle lieferte keine Zeilen.")
                return path if exists else None
            note = frame.attrs.get("validation_note", "")
            frame = unique_observations(frame, keys, required)
            directory = self.base / name
            directory.mkdir(parents=True, exist_ok=True)
            new_path = directory / f"{uuid4().hex}.parquet"
            frame.to_parquet(new_path, engine="pyarrow", compression="zstd", index=False)
            with self.db:
                self.db.execute("""
                    INSERT OR REPLACE INTO partitions VALUES (?, ?, ?, ?, ?, ?)
                """, (name, "partial" if note else "ok", time.time(),
                      str(new_path.relative_to(self.base)), len(frame), note))
        except Exception as exc:
            if new_path:
                new_path.unlink(missing_ok=True)
            self.errors += 1
            self.record(name, "error", f"{type(exc).__name__}: {exc}")
            return path if exists else None
        # The catalogue now points to the fully written file. Also reclaim files
        # left by an interrupted writer. The sync command holds the workspace lock.
        for obsolete in directory.glob("*.parquet"):
            if obsolete != new_path:
                obsolete.unlink(missing_ok=True)
        return new_path

    def record(self, name, status, detail):
        print(f"{name} [{status}] {detail}", flush=True)
        with self.db:
            self.db.execute("""
                INSERT INTO partitions (name,status,attempted,detail) VALUES (?,?,?,?)
                ON CONFLICT(name) DO UPDATE SET status=excluded.status,
                    attempted=excluded.attempted, detail=excluded.detail
            """, (name, status, time.time(), detail))

    def retire_fallback(self, name):
        path = self.current(name)
        if path:
            with self.db:
                self.db.execute("DELETE FROM partitions WHERE name=?", (name,))
            path.unlink(missing_ok=True)

    def clear_gap(self, name):
        with self.db:
            self.db.execute("DELETE FROM partitions WHERE name=? AND path IS NULL", (name,))

    def close(self):
        self.db.close()


def field_coverage(path: Path):
    """Use footer counts when available and scan only columns without statistics."""
    import pyarrow.parquet as pq

    parquet = pq.ParquetFile(path)
    metadata = parquet.metadata
    for i in range(metadata.num_columns):
        groups = [metadata.row_group(g).column(i) for g in range(metadata.num_row_groups)]
        if all(g.statistics and g.statistics.has_null_count for g in groups):
            present = metadata.num_rows - sum(g.statistics.null_count for g in groups)
        else:
            column = groups[0].path_in_schema
            present = metadata.num_rows - parquet.read(columns=[column]).column(column).null_count
        yield groups[0].path_in_schema, present
