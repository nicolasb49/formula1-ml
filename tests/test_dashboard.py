import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd

from f1_strategy.dashboard.service import Dashboard


class DashboardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dashboard = Dashboard(Path(temporary.name))
        self.dashboard._read = lambda function, *args: function(*args)

    def test_driver_comparison_reads_each_real_driver_and_keeps_gaps(self):
        start = pd.Timestamp("2026-03-08T04:00Z")
        laps = pd.DataFrame(dict(driver_id=["a", "b"], driver_number=[63, 81], lap_number=[1, 1],
                                 date_start=[start, start], lap_duration=[93.0, 94.0]))
        race = Mock(laps=laps, source="openf1")
        race.read.side_effect = lambda name: (pd.DataFrame(dict(date=[start], speed=[220.0]))
                                               if name == "car_data/63" else pd.DataFrame())
        self.dashboard._event = Mock(return_value=(None, race))
        data = self.dashboard.analytics(2026, 1, "a", "b", 1)
        self.dashboard._event.assert_called_once_with(2026, 1)
        self.assertEqual([row["driver_id"] for row in data["drivers"]], ["a", "b"])
        self.assertEqual(data["telemetry"][0]["samples"][0]["speed"], 220)
        self.assertEqual(len(data["telemetry"]), 1)
        self.assertIsNone(data["drivers"][1]["laps"][0]["compound"])

    def test_replay_state_uses_stable_driver_identity_not_classification(self):
        sample = object()
        replay = SimpleNamespace(drivers={63: {"driver_id": "russell"}, 1: {"driver_id": "norris"}},
                                 model_state_at=Mock(return_value=sample))
        self.dashboard.replay = Mock(return_value=replay)
        self.assertIs(self.dashboard.state(2026, 23, 1068000, "russell"), sample)
        replay.model_state_at.assert_called_once_with(1068000, 63)
        with self.assertRaisesRegex(ValueError, "kein Replay-Zustand"):
            self.dashboard.state(2026, 23, 1068000, "missing")

    def test_download_calls_existing_ingestion_and_invalidates_local_snapshot(self):
        self.dashboard.generation = 123
        with patch("f1_strategy.ingestion.pipeline.sync") as sync:
            self.dashboard._download(2026, 23)
            root, args = sync.call_args.args
            self.assertEqual(root, self.dashboard.root)
            self.assertEqual(args.start_year, 2026)
            self.assertEqual(args.race_round, 23)
            self.assertTrue(args.replay)
            self.assertFalse(args.refresh)
            self.assertIsNone(self.dashboard.generation)
            self.assertEqual(self.dashboard.import_status()["state"], "complete")
