import unittest
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pandas as pd

from f1_strategy.ingestion.openf1 import measurements
from f1_strategy.replay.race import ReplayRace
from f1_strategy.replay.timeline import Timeline, millis


def fixtures():
    start = pd.Timestamp("2026-03-29T04:00:00Z")
    times = pd.date_range(start, periods=361, freq="500ms")
    theta = np.linspace(0, 4 * np.pi, len(times))
    coords = pd.DataFrame(dict(date=times, x=500 + 200*np.cos(theta), y=300 + 50*np.sin(theta)))
    car = pd.DataFrame(dict(date=[start + pd.Timedelta(seconds=99), start + pd.Timedelta(seconds=101)],
                            speed=[215, 310], rpm=11000, n_gear=5, throttle=100, brake=0, drs=None))
    laps = pd.DataFrame(dict(
        driver_number=63, driver_id="russell", team_id="mercedes", is_pit_out_lap=False,
        lap_number=[1, 2, 3], lap_duration=[90, 90, 90],
        date_start=[start + pd.Timedelta(seconds=offset) for offset in (0, 90, 180)],
    ))
    weather = pd.DataFrame(dict(date=[start + pd.Timedelta(seconds=offset) for offset in (-10, 98, 102)],
                                track_temperature=[28, 31, 99], rainfall=[0, 1, 1]))
    stints = pd.DataFrame(dict(driver_number=63, lap_start=[1, 2], lap_end=[1, 3],
                               compound=["HARD", "SOFT"], tyre_age_at_start=[0, 4]))
    messages = pd.DataFrame(dict(
        date=[start, start + pd.Timedelta(seconds=103)], message=["SESSION STARTED", "VSC DEPLOYED"],
        category=["SessionStatus", "SafetyCar"], signal=[None, "vsc_deployed"], flag=None, scope=None,
    ))
    sub = {"weather": weather, "stints": stints, "location/63": coords, "car_data/63": car,
           "race_control": messages,
           "position": pd.DataFrame({"driver_number": [63], "date": [start], "position": [1]}),
           "intervals": pd.DataFrame({"driver_number": [63], "date": [start + pd.Timedelta(seconds=99)],
                                     "gap_to_leader": ["0"], "interval": ["+1 LAP"]}),
           "pit": pd.DataFrame({"driver_number": [63], "date": [start + pd.Timedelta(seconds=90)],
                                "lap_number": [1], "lane_duration": [22.0]})}
    race = SimpleNamespace(laps=laps, source="openf1", read=lambda dataset: sub.get(dataset, pd.DataFrame()))
    data = SimpleNamespace(calendar=pd.DataFrame([dict(season=2026, round=3, race_name="Race",
                                                      circuit_id="suzuka", circuit="Suzuka", date=start.normalize())]),
                           race=lambda *args: race)
    return data, sub


class ReplayTests(unittest.TestCase):
    def test_strict_sampling_and_bounded_visual_brackets(self):
        data, _ = fixtures()
        replay = ReplayRace(data, 2026, 3)
        self.assertEqual(len(replay.track["points"]), 361)
        self.assertEqual(replay.metadata()["coverage"], dict(location=1, telemetry=1, classification=1, intervals=1))
        block = replay.positions_at_block(5)[63]
        self.assertGreaterEqual(block[0][0], 59_000)
        self.assertLessEqual(block[-1][0], 73_000)
        view = replay.display_at(100_000)["drivers"][0]
        self.assertEqual(view["telemetry"]["speed"], 215)
        self.assertEqual(view["tyres"], dict(compound="SOFT", age=4))
        self.assertEqual(view["last_pit"]["at_ms"], 90_000)
        self.assertEqual(view["gap"]["interval"], "+1 LAP")
        self.assertIsNone(replay.display_at(150_000)["drivers"][0]["telemetry"])
        with self.assertRaises(ValueError):
            replay.positions_at_block(-1)

    @unittest.skipIf(find_spec("sklearn") is None, "optional ML dependencies")
    def test_model_state_excludes_future_samples_and_retrospective_tyres(self):
        data, streams = fixtures()
        replay = ReplayRace(data, 2026, 3)
        baseline = replay.model_state_at(100_000, 63)
        self.assertEqual(baseline.lap_number, 3)
        self.assertEqual(len(baseline.previous_laps), 1)
        self.assertLess(baseline.previous_laps[0].available_at, baseline.as_of)
        self.assertEqual(baseline.weather.track_temperature, 28)
        self.assertEqual(baseline.track_state, "green")
        self.assertIsNone(baseline.tyres)
        streams["stints"].loc[1, "compound"] = "WET"
        streams["weather"].loc[2, "track_temperature"] = 200
        data.race().laps.loc[1, "lap_duration"] = 10
        reloaded = ReplayRace(data, 2026, 3)
        self.assertEqual(reloaded.model_state_at(100_000, 63), baseline)
        self.assertEqual(reloaded.display_at(100_000)["drivers"][0]["tyres"]["compound"], "WET")

    def test_empty_and_exact_timestamps(self):
        data, _ = fixtures()
        start = data.race().laps.date_start.iloc[0]
        stream = Timeline(pd.DataFrame({"date": [start], "value": [1]}))
        self.assertIsNone(stream.last(millis(start), strictly=True))
        self.assertEqual(stream.last(millis(start))[1].value, 1)
        self.assertIsNone(stream.last(millis(start) + 10, max_age=5))
        self.assertIsNone(Timeline().last(millis(start)))

    def test_interval_mixed_values_are_persistable(self):
        api = Mock()
        api.get.return_value = [dict(session_key=71, meeting_key=70, driver_number=i,
                                     date="2026-03-29T04:00:00Z", gap_to_leader=gap, interval=None)
                                for i, gap in ((1, 2.5), (2, "+1 LAP"))]
        frame = measurements(api, "intervals", 71)
        self.assertEqual(frame.gap_to_leader.tolist(), ["2.5", "+1 LAP"])
