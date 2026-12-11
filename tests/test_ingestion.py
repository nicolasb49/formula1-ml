import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
import requests

from f1_strategy.ingestion import jolpica, openf1
from f1_strategy.ingestion.catalog import Catalog
from f1_strategy.ingestion.http import PublicAPI
from f1_strategy.processing.validation import race_control_signal


class IngestionTests(unittest.TestCase):
    def test_partition_refresh_is_atomic_and_cached(self):
        with tempfile.TemporaryDirectory() as tmp, closing(Catalog(Path(tmp))) as store:
            row = {"driver": "hamilton", "lap": 1, "seconds": 94.233}
            keys = ["driver", "lap"]
            loader = Mock(return_value=pd.DataFrame([row, row]))
            path = store.fetch("laps", keys, loader)
            self.assertEqual(len(pd.read_parquet(path)), 1)
            self.assertEqual(store.fetch("laps", keys, loader), path)
            loader.assert_called_once()
            store.refresh = True
            for value, status in ((pd.DataFrame([row, {**row, "seconds": 0}]), "error"),
                                  (pd.DataFrame(), "empty")):
                loader.return_value = value
                self.assertEqual(store.fetch("laps", keys, loader), path)
                entry = store.db.execute("SELECT status, rows FROM partitions").fetchone()
                self.assertEqual(tuple(entry), (status, 1))
            store.refresh = False
            loader.reset_mock()
            self.assertEqual(store.fetch("laps", keys, loader), path)
            loader.assert_not_called()
            store.refresh = True
            loader.return_value = pd.DataFrame([row])
            new_path = store.fetch("laps", keys, loader)
            self.assertEqual(list(path.parent.glob("*.parquet")), [new_path])

    def test_pagination_split_in_same_lap_and_missing_page(self):
        def page(offset, driver, duration):
            timing = {"driverId": driver, "time": duration, "position": str(offset + 1)}
            race = {"season": "2018", "round": "1", "Laps": [{"number": "1", "Timings": [timing]}]}
            return {"MRData": {"offset": offset, "limit": 1, "total": 2, "RaceTable": {"Races": [race]}}}
        first = page(0, "hamilton", "1:34.233")
        second = page(1, "raikkonen", "1:35.474")
        api = Mock()
        api.get.side_effect = [first, second]
        rows = jolpica.fetch(api, 2018, "laps", 1)
        self.assertAlmostEqual(rows.lap_duration.iloc[0], 94.233)
        self.assertAlmostEqual(rows.lap_duration.iloc[1], 95.474)
        api.get.side_effect = [first, first]
        with self.assertRaisesRegex(ValueError, "Paginierung"):
            jolpica.fetch(api, 2018, "laps", 1)

    def test_openf1_scope_nulls_and_race_control(self):
        api = Mock()
        api.get.return_value = [{"session_key": 11436, "meeting_key": 1302, "driver_number": 1,
                                 "lap_number": 1, "lap_duration": 96.885, "duration_sector_1": 22.784}]
        laps = openf1.measurements(api, "laps", 11436)
        self.assertTrue(pd.isna(laps.iloc[0].duration_sector_2))
        with self.assertRaisesRegex(ValueError, "abweichenden Filter"):
            openf1.measurements(api, "laps", 11234)
        signal = {"message": "VSC ENDING", "flag": None, "scope": None}
        self.assertEqual(race_control_signal(signal), "vsc_ending")
        self.assertIsNone(race_control_signal({**signal, "message": "GREEN LIGHT - PIT EXIT OPEN"}))

    @patch("f1_strategy.ingestion.http.time.sleep")
    def test_rate_limit_retries_but_access_denial_does_not(self, sleep):
        with closing(PublicAPI()) as api:
            limited, ok, denied = Mock(status_code=429, headers={"Retry-After": "2"}), Mock(status_code=200), Mock(status_code=403)
            ok.json.return_value = []
            denied.raise_for_status.side_effect = requests.HTTPError("403")
            api.session.get = Mock(side_effect=[limited, ok, denied])
            self.assertEqual(api.get(openf1.BASE), [])
            self.assertTrue(any(call.args[0] > 1 for call in sleep.call_args_list))
            with self.assertRaises(requests.HTTPError):
                api.get(openf1.BASE)
            self.assertEqual(api.session.get.call_count, 3)

    def test_planner_matches_meeting_and_skips_unfinished_sessions(self):
        from types import SimpleNamespace
        from f1_strategy.ingestion.pipeline import open_weekend
        store = Mock()
        ending = pd.Timestamp("2026-12-06T15:00:00Z")
        session_rows = [
            (1302, 11436, "Race", ending - pd.Timedelta(hours=2), ending),
            (1302, 11435, "Qualifying", ending - pd.Timedelta(days=1, hours=2), ending - pd.Timedelta(days=1)),
            (1301, 11428, "Race", ending - pd.Timedelta(days=7, hours=2), ending - pd.Timedelta(days=7)),
        ]
        sessions = pd.DataFrame(session_rows, columns=["meeting_key", "session_key", "session_name", "date_start", "date_end"])
        args = SimpleNamespace(session=None, telemetry=False, driver=None)
        with patch("f1_strategy.ingestion.pipeline.modern_session") as fetch:
            open_weekend(store, Mock(), sessions, 2026, 22, ending.normalize(), None, args,
                         ending - pd.Timedelta(minutes=1))
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(fetch.call_args.args[2:6], (2026, 22, "Q", 11435))

    def test_current_season_fetches_only_due_rounds(self):
        old = pd.DataFrame({"round": [1, 2], "position": [1, 1], "points": [25, 25]})
        dates = pd.DataFrame({"round": [1, 2, 3], "date": ["2026-03-08", "2026-11-29", "2026-12-06"]})
        now = pd.Timestamp("2026-12-11T12:00Z")
        with tempfile.TemporaryDirectory() as tmp:
            previous, calendar = Path(tmp) / "old.parquet", Path(tmp) / "calendar.parquet"
            old.to_parquet(previous)
            dates.to_parquet(calendar)
            api = Mock()
            with patch.object(jolpica, "fetch") as fetch:
                fetch.side_effect = [old.iloc[[1]], pd.DataFrame({"round": [3], "position": [1], "points": [25]})]
                updated = jolpica.update_classification(api, 2026, "results", previous, calendar, now)
                self.assertEqual([call.args[-1] for call in fetch.call_args_list], [2, 3])
                self.assertEqual(updated["round"].to_list(), [1, 2, 3])

    def test_long_retry_after_survives_restart(self):
        import sqlite3
        with closing(sqlite3.connect(":memory:")) as db, closing(PublicAPI(db)) as api:
            response = Mock(status_code=429, headers={"Retry-After": "120"})
            response.raise_for_status.side_effect = requests.HTTPError("429")
            api.session.get = Mock(return_value=response)
            with self.assertRaises(requests.HTTPError):
                api.get(openf1.BASE)
            with closing(PublicAPI(db)) as restarted:
                restarted.session.get = Mock()
                with self.assertRaisesRegex(RuntimeError, "Retry-After"):
                    restarted.get(openf1.BASE)
                restarted.session.get.assert_not_called()

    def test_archive_omits_generated_laps_and_interpolated_samples(self):
        from f1_strategy.ingestion.fastf1_archive import ArchiveSession

        archive = ArchiveSession(2018, 1, "R", Path("."), True, False)
        archive.session = Mock()
        lap = dict(DriverNumber="44", LapNumber=1, Compound="", Stint=1, TyreLife=None,
                   Sector1Time=None, Sector2Time=None, Sector3Time=None, IsAccurate=False)
        archive.session.laps = pd.DataFrame([{**lap, "FastF1Generated": True},
                                            {**lap, "FastF1Generated": False, "LapNumber": 2}])
        clean = archive.data("lap_detail")
        self.assertEqual(clean.LapNumber.to_list(), [2])
        self.assertTrue(clean[["Compound", "Stint", "TyreLife"]].isna().all().all())
        sample = dict(Date="2018-03-25", Speed=0, RPM=0, nGear=0, Brake=False, Throttle=0)
        archive.session.car_data = {"44": pd.DataFrame([{**sample, "Source": "car"},
                                                        {**sample, "Source": "interpolation"}])}
        self.assertEqual(len(archive.data("car_data")), 1)

    def test_jolpica_rejects_repeated_results_under_a_new_offset(self):
        timing = {"driverId": "hamilton", "time": "1:34.233", "position": "1"}
        race = {"season": "2018", "round": "1", "Laps": [{"number": "1", "Timings": [timing]}]}
        api = Mock()
        api.get.side_effect = [{"MRData": {"offset": i, "limit": 1, "total": 2,
                                           "RaceTable": {"Races": [race]}}} for i in (0, 1)]
        with self.assertRaisesRegex(ValueError, "Überlappende"):
            jolpica.fetch(api, 2018, "laps", 1)

    def test_bad_stint_preserves_other_observations_and_reports_gap(self):
        api = Mock()
        good = {"session_key": 11234, "driver_number": 1, "stint_number": 1,
                "lap_start": 1, "lap_end": 10, "tyre_age_at_start": None}
        api.get.return_value = [good, {**good, "stint_number": 2, "lap_start": 11}]
        with tempfile.TemporaryDirectory() as tmp, closing(Catalog(Path(tmp))) as store:
            path = store.fetch("stints", openf1.KEYS["stints"],
                               lambda: openf1.measurements(api, "stints", 11234))
            self.assertEqual(len(pd.read_parquet(path)), 1)
            row = store.db.execute("SELECT status, detail FROM partitions").fetchone()
            self.assertEqual(row["status"], "partial")
            self.assertIn("Ende vor Beginn", row["detail"])

    def test_missing_race_pits_request_jolpica_fallback_only_for_pits(self):
        from f1_strategy.ingestion.pipeline import modern_session
        store = Mock()
        store.fetch.side_effect = lambda name, *args: None if name.endswith("/pit") else Path(name)
        modern_session(store, Mock(), 2023, 1, "R", 7953, None, False, None)
        requested = [call.args[0] for call in store.fetch.call_args_list]
        self.assertIn("jolpica/2023/1/R/pitstops", requested)
        self.assertNotIn("jolpica/2023/1/R/laps", requested)
