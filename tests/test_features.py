import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
from pandas.testing import assert_series_equal

from f1_strategy.processing.features import (
    FEATURES, event_history, previous_laps, race_features, validate_tyre_state,
)


class FeatureTimingTests(unittest.TestCase):
    def setUp(self):
        starts = pd.date_range("2026-03-08T04:00Z", periods=4, freq="90s")
        self.race = Mock(source="openf1")
        self.race.laps = pd.DataFrame({
            "season": 2026, "round": 1, "driver_id": "russell", "team_id": "mercedes",
            "lap_number": [1, 2, 3, 4], "date_start": starts, "lap_duration": [88., 89., 90., 91.],
        })
        cutoff = starts[2]
        self.weather = pd.DataFrame({
            "date": [cutoff - pd.Timedelta(seconds=10), cutoff, cutoff + pd.Timedelta(seconds=10)],
            "track_temperature": [30., 99., 100.], "air_temperature": 20., "humidity": 50.,
            "rainfall": 0, "wind_speed": 5.,
        })
        self.race.read.side_effect = lambda name: self.weather if name == "weather" else pd.DataFrame()
        self.event = SimpleNamespace(circuit_id="albert_park", regulation="2026+")

    def test_feature_row_survives_changes_to_current_and_future_outcomes(self):
        before = race_features(self.race, self.event, {}, {}, {}, None).iloc[2]
        self.race.laps.loc[2:, "lap_duration"] = [5., 200.]
        self.race.laps["duration_sector_1"] = 42
        self.race.laps["is_pit_out_lap"] = True
        self.weather.loc[1:, "track_temperature"] = 150.
        after = race_features(self.race, self.event, {}, {}, {}, None).iloc[2]
        assert_series_equal(before, after)
        self.assertEqual(before.track_temperature, 30)
        self.assertEqual(before.last_lap_time_s, 88)
        self.assertTrue(pd.isna(before.compound))
        self.assertEqual(set(self.race.read.call_args_list[-1].args), {"race_control"})
        self.assertNotIn("lap_time_s", FEATURES)

    def test_replay_never_uses_a_lap_that_has_not_finished(self):
        self.race.laps.loc[0, "lap_duration"] = 200
        calculated = previous_laps(self.race.laps, "openf1")
        self.assertEqual(calculated.loc[2, "prior_lap_count"], 0)
        self.assertTrue(pd.isna(calculated.loc[2, "last_lap_time_s"]))

    def test_untimed_position_uses_two_lap_embargo(self):
        laps = self.race.laps.assign(position=[9, 8, 4, 3])
        calculated = previous_laps(laps, "jolpica")
        self.assertTrue(pd.isna(calculated.loc[1, "prior_position"]))
        self.assertEqual(calculated.loc[3, "prior_position"], 8)
        self.assertEqual(calculated.loc[3, "prior_position_gain"], 1)

    def test_tyre_feed_requires_a_timestamp_strictly_before_prediction(self):
        lap = self.race.laps.iloc[2]
        state = dict(season=2026, round=1, driver_id="russell", lap_number=3, stint_lap=3,
                     tyre_age_at_start=2)
        timed = pd.DataFrame([{**state, "compound": compound, "available_at": lap.date_start + delta}
                              for compound, delta in (
                                  ("SOFT", pd.Timedelta(seconds=-1)), ("HARD", pd.Timedelta(0)),
                                  ("WET", pd.Timedelta(seconds=1)),
                              )])
        out = race_features(self.race, self.event, {}, {}, {}, validate_tyre_state(timed))
        self.assertEqual(out.loc[2, "compound"], "SOFT")
        self.assertTrue(pd.isna(out.loc[1, "compound"]))
        timed["available_at"] = timed.available_at.dt.tz_localize(None)
        with self.assertRaisesRegex(ValueError, "Zeitzone"):
            validate_tyre_state(timed)

    def test_history_excludes_same_weekend_and_resets_at_regulation_change(self):
        data = SimpleNamespace()
        data.calendar = pd.DataFrame({
            "season": [2025, 2026, 2026, 2026], "round": [24, 1, 2, 3],
            "date": pd.to_datetime(["2025-12-07", "2026-03-08", "2026-03-09", "2026-03-15"], utc=True),
            "regulation": ["2022–2025", "2026+", "2026+", "2026+"], "circuit_id": "test",
        })
        data.results = pd.DataFrame([
            {"season": y, "round": r, "driver_id": driver, "team_id": driver, "position": p}
            for y, r in [(2025, 24), (2026, 1), (2026, 2), (2026, 3)]
            for driver, p in [("a", 1), ("b", 2)]
        ])
        data.qualifying = data.results.assign(Q1="1:31.1", Q2=None, Q3=None)
        counts = [len(d.get(("2026+", "a"), [])) for _, _, d, _, _ in event_history(data)]
        self.assertEqual(counts, [0, 0, 0, 2])

    def test_feature_traffic_uses_earlier_crossings_with_buffer(self):
        from f1_strategy.processing.features import crossing_gap

        t = pd.Timestamp("2026-03-08T04:05Z")
        laps = pd.DataFrame({"lap_number": [5, 5, 5, 5, 4], "date_start": [
            t, t - pd.Timedelta(seconds=2), t - pd.Timedelta(seconds=7),
            t + pd.Timedelta(seconds=1), t - pd.Timedelta(seconds=6),
        ]})
        self.assertEqual(crossing_gap(laps).iloc[0], 7)
        self.assertEqual(crossing_gap(laps, delay=pd.Timedelta(0)).iloc[0], 2)

    def test_known_track_layout_change_resets_track_reference(self):
        from f1_strategy.processing.race_data import circuit_layout

        self.assertNotEqual(circuit_layout("yas_marina", 2020), circuit_layout("yas_marina", 2021))
        self.assertEqual(circuit_layout("yas_marina", 2021), circuit_layout("yas_marina", 2026))
