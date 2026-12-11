import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from f1_strategy.jobs import track_update


class FoundationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "workspace"

    def test_cli_initialization_preserves_existing_workspace(self):
        command = [sys.executable, "-m", "f1_strategy.cli", "init"]
        subprocess.run(command, env={**os.environ, "F1_WORKSPACE": str(self.root)}, check=True)
        for directory in ("raw", "processed", "models"):
            self.assertTrue((self.root / directory).is_dir())
        with track_update(self.root, "test-update"):
            pass
        subprocess.run(command + ["--workspace", str(self.root)], check=True)
        with closing(sqlite3.connect(self.root / "metadata.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM update_runs").fetchone(), (1,))

    def test_update_lifecycle(self):
        with track_update(self.root, "data") as run_id:
            with closing(sqlite3.connect(self.root / "metadata.sqlite3")) as db:
                row = db.execute("SELECT status FROM update_runs WHERE id = ?", (run_id,)).fetchone()
                self.assertEqual(row, ("running",))

        with self.assertRaisesRegex(ValueError, "invalid"):
            with track_update(self.root, "model"):
                raise ValueError("invalid")

        with closing(sqlite3.connect(self.root / "metadata.sqlite3")) as db:
            runs = db.execute(
                "SELECT job, status, finished_at IS NOT NULL FROM update_runs ORDER BY id"
            ).fetchall()
        self.assertEqual(runs, [("data", "succeeded", 1), ("model", "failed", 1)])
