import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import Mock

if find_spec("sklearn") is None:
    raise unittest.SkipTest("Install the optional ML dependencies to test tyre models.")

import pandas as pd

from f1_strategy.models.lap_prediction import RaceState, Scenario, Tyres, Weather
from f1_strategy.models.tyre_training import fit, predict_pairs, same_stint_pairs
from f1_strategy.models.tyre_wear import SCHEMA, TyreWearPredictor, components


class TyreWearTests(unittest.TestCase):
    def setUp(self):
        self.model = {"family": "piecewise", "fuel_per_lap_s": -0.07, "fuel_only_per_lap_s": -0.04,
                      "curves": {"HARD": [1., 2., 3.]}, "support": {"HARD": [2, 40]}}
        now = datetime(2026, 3, 29, 6, 0, tzinfo=timezone.utc)
        self.state = RaceState(2026, 3, now.date(), "suzuka", "russell", "mercedes", 24, now,
                               weather=Weather(rainfall=False), weather_available_at=now - timedelta(seconds=10),
                               tyres=Tyres("HARD", 11), tyres_available_at=now - timedelta(seconds=2),
                               track_state="green", track_available_at=now - timedelta(seconds=1))

    def test_project_start_to_target_crossing_an_age_knot(self):
        fuel, wear = components(self.model, ["HARD"], [11], 3)
        self.assertAlmostEqual(fuel, -.21)
        self.assertAlmostEqual(wear[0], .5)
        pace = Mock()
        pace.predict.return_value.expected_seconds = 89.
        pace.predict.return_value.warnings = ()
        with tempfile.TemporaryDirectory() as path:
            manifest = dict(schema=SCHEMA, available_from="2025-12-10", model=self.model, version="test",
                            regulations=["2022–2025"], intervals={"3": {"radius_s": .8}})
            (Path(path) / "manifest.json").write_text(json.dumps(manifest))
            estimator = TyreWearPredictor(path, pace)
            projected = estimator.predict(self.state, 3, stint_lap=5)
            self.assertAlmostEqual(projected.pace_delta_s, .29)
            self.assertAlmostEqual(projected.projected_lap_time_s, 89.29)
            self.assertAlmostEqual(projected.upper_delta_s, 1.09)
            pace.predict.assert_called_once()
            with self.assertRaisesRegex(ValueError, "dritten"):
                estimator.predict(self.state, 3, stint_lap=2)
            for scenario in (Scenario(track_state="sc"), Scenario(weather=Weather(rainfall=True)),
                             Scenario(tyres=Tyres("HARD", 39)), Scenario(tyres=Tyres("WET", 8))):
                with self.subTest(scenario=scenario), self.assertRaises(ValueError):
                    estimator.predict(self.state, 3, stint_lap=5, scenario=scenario)
            manifest["available_from"] = "2026-03-30"
            (Path(path) / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "noch nicht verfügbar"):
                TyreWearPredictor(path).predict(self.state, 3, stint_lap=5)

    def test_pairs_never_cross_pit_or_missing_lap_and_only_truth_uses_future_time(self):
        laps = pd.DataFrame(dict(
            season=2025, round=1, driver_id="a", event_date=date(2025, 3, 1),
            circuit_id="test", regulation="2022–2025", compound="HARD",
            lap_number=range(3, 11), tyre_age=[3, 4, 5, 6, 3, 4, 5, 6],
            stint_number=[1, 1, 1, 1, 2, 2, 2, 2], lap_time_s=[90.] * 8,
            eligible=[True, True, False, True, True, True, True, True],
        ))
        before = predict_pairs(self.model, same_stint_pairs(laps))
        laps.loc[laps.lap_number.eq(10), "lap_time_s"] = 91.
        after = predict_pairs(self.model, same_stint_pairs(laps))
        self.assertEqual(list(before.query("horizon == 3").lap_number), [7])
        self.assertNotIn(4, before.query("horizon == 1").lap_number.tolist())
        self.assertNotIn(6, before.query("horizon == 1").lap_number.tolist())
        pd.testing.assert_series_equal(before.estimate_delta_s, after.estimate_delta_s)
        self.assertNotEqual(before.target_delta_s.sum(), after.target_delta_s.sum())

    def test_staggered_stops_separate_negative_progress_and_positive_age(self):
        rows = []
        for race in range(1, 5):
            for driver, switch in enumerate([22, 30, 39]):
                for lap in range(4, 62):
                    stint = 1 if lap <= switch else 2
                    age = lap if stint == 1 else lap - switch + 2
                    rows.append(dict(eligible=True, event_date=date(2025, 3, race),
                                     driver_id=str(driver), compound="HARD", lap_number=lap,
                                     track_temperature=27., stint_number=stint, tyre_age=age,
                                     lap_time_s=91. + driver - .08 * lap + .12 * age))
        model = fit(pd.DataFrame(rows), "linear")
        self.assertAlmostEqual(model["fuel_per_lap_s"], -.08, delta=.01)
        self.assertAlmostEqual(model["curves"]["HARD"][0] / 10, .12, delta=.01)
