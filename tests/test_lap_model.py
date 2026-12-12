import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace

if find_spec("sklearn") is None:
    raise unittest.SkipTest("Install the optional ML dependencies to test lap models.")

import joblib
import numpy as np
import pandas as pd
import sklearn

from f1_strategy.models.lap_data import session_status, track_transitions
from f1_strategy.models.lap_estimator import CANDIDATES, SelectedPace, error_radius
from f1_strategy.models.lap_prediction import (
    CompletedLap, LapPredictor, PriorForm, RaceState, Scenario, Tyres, Weather, snapshot,
)
from f1_strategy.models.lap_training import SCHEMA, choose, split_until


class StubEstimator:
    name = "test-regressor"
    intervals = {"ordinary": {"radius": 4.0, "races": 2}, "tyre": {"radius": 6.0, "races": 2}}

    def predict(self, frame, route, *, conditional):
        value = frame.mean_last_3_lap_time_s.iloc[0]
        if route.iloc[0] == "unsupported":
            value = np.nan
        if conditional:
            value += frame.age_eval.iloc[0] / 10
        return np.array([value]), np.array([conditional])


class StubRelease:
    def component(self, weather_available, regulation=None):
        return StubEstimator()


class LapPredictionTests(unittest.TestCase):
    def setUp(self):
        time = datetime(2026, 3, 8, 4, 45, tzinfo=timezone.utc)
        self.state = RaceState(2026, 1, time.date(), "albert_park", "russell", "mercedes", 24, time,
                               previous_laps=(CompletedLap(23, 89.0, time - timedelta(seconds=2)),))

    def test_strictly_prior_observations(self):
        for state in (
            replace(self.state, previous_laps=(CompletedLap(24, 90, self.state.as_of - timedelta(seconds=1)),)),
            replace(self.state, previous_laps=(CompletedLap(23, 90, self.state.as_of),)),
            replace(self.state, weather=Weather(track_temperature=30), weather_available_at=self.state.as_of),
            replace(self.state, tyres=Tyres("HARD", 2), tyres_available_at=self.state.as_of + timedelta(seconds=1)),
            replace(self.state, track_state="sc", track_available_at=self.state.as_of),
            replace(self.state, prior=PriorForm(self.state.as_of - timedelta(hours=1))),
        ):
            with self.subTest(state=state), self.assertRaises(ValueError):
                snapshot(state, Scenario())
        with self.assertRaises(ValueError):
            snapshot(replace(self.state, as_of=self.state.as_of.replace(tzinfo=None)), Scenario())

    def test_scenario_overrides_state_without_changing_original(self):
        state = replace(self.state, weather=Weather(track_temperature=30),
                        weather_available_at=self.state.as_of - timedelta(seconds=30),
                        tyres=Tyres("MEDIUM", 8), tyres_available_at=self.state.as_of - timedelta(seconds=15))
        frame, route, tyres, track = snapshot(state, Scenario(
            tyres=Tyres("HARD", 11), weather=Weather(track_temperature=24, rainfall=True), track_state="green"
        ))
        self.assertEqual((route, tyres.compound, track), ("ordinary", "HARD", "green"))
        self.assertEqual(frame.track_temperature.iloc[0], 24)
        self.assertEqual(frame.mean_last_3_lap_time_s.iloc[0], 89)
        self.assertEqual(state.tyres.compound, "MEDIUM")
        self.assertEqual(snapshot(state, Scenario(track_state="sc", pit_phase="pit_in"))[1], "unsupported")

    def test_unavailable_future_artifact_is_never_opened(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            model_file = path / "old.joblib"
            joblib.dump(StubRelease(), model_file)
            manifest = {
                "schema": SCHEMA, "sklearn": sklearn.__version__, "version": "run",
                "snapshots": [
                    {"tag": "future", "file": "absent.joblib", "available_from": "2026-03-09"},
                    {"tag": "prior", "file": model_file.name, "available_from": "2025-12-10",
                     "sha256": hashlib.sha256(model_file.read_bytes()).hexdigest()},
                ],
            }
            (path / "manifest.json").write_text(json.dumps(manifest))
            predictor = LapPredictor(path)
            choice = predictor.predict(self.state, Scenario(tyres=Tyres("HARD", 10), track_state="green"))
            self.assertEqual((choice.expected_seconds, choice.lower_seconds, choice.upper_seconds),
                             (90.0, 84.0, 96.0))
            self.assertEqual(choice.version, "run/prior")
            early = replace(self.state, season=2018, event_date=date(2018, 3, 25),
                            as_of=self.state.as_of.replace(year=2018, day=25), previous_laps=())
            self.assertIsNone(predictor.predict(early).expected_seconds)

    def test_weather_expires_and_cold_start_uses_no_future_information(self):
        stale = replace(self.state, weather=Weather(track_temperature=30),
                        weather_available_at=self.state.as_of - timedelta(minutes=6))
        self.assertIsNone(snapshot(stale, Scenario())[0].track_temperature.iloc[0])

    def test_control_transition_known_only_after_announcement(self):
        t = pd.Timestamp(self.state.as_of)
        messages = pd.DataFrame({
            "date": [t - timedelta(seconds=20), t + timedelta(seconds=1), t + timedelta(seconds=80)],
            "message": ["SESSION STARTED", "VSC DEPLOYED", "VSC ENDING"],
            "flag": None, "scope": None, "signal": [None, "vsc_deployed", "vsc_ending"],
        })
        starts = [t, t + timedelta(seconds=10), t + timedelta(seconds=100)]
        ends = [t + timedelta(seconds=79), t + timedelta(seconds=79), t + timedelta(seconds=180)]
        known, realized = session_status(starts, ends, track_transitions(messages))
        self.assertEqual(known, ["green", "vsc", "unknown"])
        self.assertEqual(realized, ["transition", "vsc", "unknown"])

    def test_calibration_and_score_selection_respect_race_blocks(self):
        dates = [date(2025, 1, day) for day in (1, 5, 10, 15, 20)]
        self.assertEqual(split_until(dates), (dates[:3], dates[3:]))
        self.assertIsNone(error_radius(range(19)))
        self.assertEqual(error_radius(range(100)), 90)
        scores = {model: float(i) for i, model in enumerate(reversed(CANDIDATES))}
        evidence = [(day, {"with_weather": scores}) for day in dates[:2]]
        self.assertEqual(choose(evidence), {"without_weather": "baseline", "with_weather": "adaptive"})

    def test_unseen_regulation_routes_to_the_statistical_model(self):
        weather = SimpleNamespace(name="ridge")
        sparse = SimpleNamespace(name="adaptive")
        anchor = SimpleNamespace(name="baseline", regimes={"2022–2025"})
        portfolio = SelectedPace(weather, sparse, anchor)
        self.assertIs(portfolio.component(True, "2026+"), anchor)
        self.assertIs(portfolio.component(True, "2022–2025"), weather)
        self.assertIs(portfolio.component(False, "2022–2025"), sparse)
