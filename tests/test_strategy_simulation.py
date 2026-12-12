import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import Mock

if find_spec("sklearn") is None:
    raise unittest.SkipTest("Install the optional ML dependencies to test the simulator.")

import pandas as pd

from f1_strategy.models.lap_prediction import RaceState, Scenario, Tyres, Weather
from f1_strategy.models.tyre_wear import DryPaceProfile, DryStintCurve
from f1_strategy.simulation.historical import HistoricalRace
from f1_strategy.simulation.strategy import Neutralization, RaceSimulator, Stop, Strategy, one_stop_grid


class StrategyTests(unittest.TestCase):
    def setUp(self):
        time = datetime(2026, 3, 29, 4, tzinfo=timezone.utc)
        self.state = RaceState(2026, 3, time.date(), "suzuka", "russell", "mercedes", 1, time)
        self.dry = Scenario(tyres=Tyres("SOFT", 0), weather=Weather(rainfall=False), track_state="green")
        self.pace = Mock()
        self.wear = Mock()
        self.wear.profile_at.return_value = DryPaceProfile(
            "test", -.08, (DryStintCurve("SOFT", 2, 20, "linear", (1.2,)),
                           DryStintCurve("HARD", 2, 40, "linear", (.8,))), False
        )

        def lap_model(state, scenario):
            secs = 100.0 + (5 if state.lap_number == 1 else 0)
            secs += {"pit_in": 3, "pit_out": 17}.get(scenario.pit_phase, 0)
            secs += {"sc": 25, "vsc": 12}.get(scenario.track_state, 0)
            secs += -1 if (scenario.tyres or state.tyres) == Tyres("SOFT", 2) else 0
            return SimpleNamespace(expected_seconds=secs, version="test-laps", warnings=(), route="test")

        self.pace.predict.side_effect = lap_model

    def simulator(self, periods=()):
        return RaceSimulator(self.pace, self.wear, self.state, 10, self.dry, periods)

    def test_stop_charges_each_phase_once_and_installs_set_next_lap(self):
        sim = self.simulator()
        result = sim.run(Strategy("one", (Stop(4, Tyres("HARD", 1)),)))
        self.assertEqual(result.pit_loss_s, 20)
        self.assertEqual((result.laps[3].compound, result.laps[3].pit_phase), ("SOFT", "pit_in"))
        self.assertEqual((result.laps[4].compound, result.laps[4].tyre_age), ("HARD", 1))
        self.assertEqual(result.laps[4].pit_phase, "pit_out")
        self.assertAlmostEqual(result.laps[0].lap_time_s, 105)
        self.assertAlmostEqual(result.laps[5].fuel_delta_s, -.40)
        self.assertAlmostEqual(result.laps[6].tyre_delta_s, 1 + .08)
        self.assertAlmostEqual(result.elapsed_s, sum(lap.lap_time_s for lap in result.laps))
        # Strategy branches never feed generated race information into a model query.
        calls = self.pace.predict.call_count
        other = sim.run(Strategy("other", (Stop(5, Tyres("HARD", 0)),)))
        self.assertNotEqual(other.elapsed_s, result.elapsed_s)
        self.assertEqual(self.pace.predict.call_count, calls)

    def test_scenario_period_applies_explicit_discount_to_relevant_lap(self):
        neutral = self.simulator((Neutralization(4, 4, "vsc", .5),))
        result = neutral.run(Strategy("under-vsc", (Stop(4, Tyres("HARD", 0)),)))
        self.assertEqual(result.laps[3].track_phase, "vsc")
        self.assertAlmostEqual(result.laps[3].neutralization_loss_s, 12)
        self.assertAlmostEqual(result.pit_loss_s, 18.5)
        self.assertEqual(result.laps[4].track_phase, "green")
        with self.assertRaisesRegex(ValueError, "überschneiden"):
            self.simulator((Neutralization(4, 5, "sc", .5), Neutralization(5, 6, "vsc", .4)))

    def test_rejects_terminal_stop_duplicate_stop_and_extrapolation(self):
        sim = self.simulator()
        bad = ((Stop(10, Tyres("HARD", 0)),),
               (Stop(4, Tyres("HARD", 0)), Stop(4, Tyres("HARD", 0))),
               (Stop(4, Tyres("SOFT", 20)),))
        for stops in bad:
            with self.subTest(stops=stops), self.assertRaises(ValueError):
                sim.run(Strategy("bad", stops))
        late = RaceSimulator(self.pace, self.wear, replace(self.state, lap_number=6), 10, self.dry)
        with self.assertRaisesRegex(ValueError, "montierte"):
            late.run(Strategy("bad", starting_tyres=Tyres("HARD", 0)))
        self.assertEqual(len(one_stop_grid(4, 7, ("SOFT", "HARD"))), 8)

    def test_historical_snapshot_is_invariant_to_future_weather_and_stint_end(self):
        race = HistoricalRace.__new__(HistoricalRace)
        ts = pd.Timestamp(self.state.as_of)
        lap_times = pd.date_range(ts, periods=3, freq="100s")
        race.event = pd.Series(dict(season=2026, round=3, date=ts.normalize(), circuit_id="suzuka"))
        race.drivers = {"russell": pd.DataFrame(dict(
            lap_number=[1, 2, 3], lap_duration=[88., 89., 95.], date_start=lap_times, driver_number=63,
            team_id="mercedes"))}
        race.stints = pd.DataFrame(dict(driver_number=[63, 63], lap_start=[1, 8], lap_end=[7, 45],
                                        compound=["HARD", "SOFT"], tyre_age_at_start=[0, 0]))
        race.weather = pd.DataFrame(dict(date=[ts+pd.Timedelta(seconds=80), ts+pd.Timedelta(seconds=110)],
                                         rainfall=[0, 1], air_temperature=20., track_temperature=27.,
                                         humidity=60., wind_speed=1.))
        race.control = pd.Series(["green"], index=pd.DatetimeIndex([ts]))
        before, tyre = race.snapshot("russell", 2)
        race.stints.loc[0, "lap_end"] = 1
        race.weather.loc[1, "track_temperature"] = 41.
        race.drivers["russell"].loc[2, "lap_duration"] = 1.
        after, next_tyre = race.snapshot("russell", 2)
        self.assertEqual(before, after)
        self.assertEqual(tyre, next_tyre)
        self.assertEqual(tyre, Tyres("HARD", 1))
        self.assertEqual(len(before.previous_laps), 1)

    def test_observed_tyres_do_not_enter_the_neutral_pace_query(self):
        weather = Weather(rainfall=False)
        earlier = self.state.as_of - timedelta(seconds=1)
        state = replace(self.state, lap_number=6, tyres=Tyres("SOFT", 2), tyres_available_at=earlier,
                        weather=weather, weather_available_at=earlier,
                        track_state="green", track_available_at=earlier)
        sim = RaceSimulator(self.pace, self.wear, state, 10)
        self.assertEqual(sim.base_pace, 100)
        self.assertEqual(sim.pit_losses, {"pit_in": 3, "pit_out": 17})
        self.assertEqual(sim.run(Strategy("keep")).laps[0].lap_time_s, 100)
