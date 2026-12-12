"""Offline strategy replay with archived outcomes isolated from forecast inputs."""

import hashlib
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
from filelock import FileLock

from f1_strategy.models.lap_data import session_status, track_transitions
from f1_strategy.models.lap_prediction import CompletedLap, LapPredictor, RaceState, Scenario, Tyres, Weather
from f1_strategy.models.tyre_wear import TyreWearPredictor
from f1_strategy.processing.features import LAG
from f1_strategy.processing.race_data import RaceData
from .strategy import RaceSimulator, Stop, Strategy


class HistoricalRace:
    def __init__(self, data, season, round_number):
        calendar = data.calendar.query("season == @season and round == @round_number")
        if len(calendar) != 1:
            raise ValueError(f"Rennen {season}/{round_number} fehlt im Kalender.")
        self.event = calendar.iloc[0]
        self.race = data.race(season, round_number)
        if self.race.laps.empty or self.race.source != "openf1":
            raise ValueError(f"Rennen {season}/{round_number} benötigt OpenF1-Runden mit Zeitstempeln.")
        self.drivers = dict(tuple(self.race.laps.groupby("driver_id")))
        self.stints = self.race.read("stints")
        self.weather = self.race.read("weather")
        self.control = track_transitions(self.race.read("race_control"))
        self.pits = self.race.pits()
        if self.stints.empty or self.weather.empty or self.control.empty:
            raise ValueError(f"Rennen {season}/{round_number} benötigt Stints, Wetter und Rennkontrolle.")

    def snapshot(self, driver_id, lap_number):
        if driver_id not in self.drivers:
            raise ValueError("Fahrer fehlt im Rundenbestand.")
        laps = self.drivers[driver_id]
        rows = laps.loc[laps.lap_number.eq(lap_number)]
        if len(rows) != 1 or pd.isna(rows.iloc[0].date_start):
            raise ValueError("Startzeit der Entscheidungsrunde fehlt.")
        row = rows.iloc[0]
        cutoff = row.date_start - LAG
        weather = self.weather.loc[self.weather.date.lt(cutoff)].sort_values("date").tail(1)
        if weather.empty or row.date_start - weather.iloc[0].date > pd.Timedelta(minutes=5):
            raise ValueError("Keine rechtzeitig verfügbare Wettermessung.")
        measurement = weather.iloc[0]
        if pd.isna(measurement.rainfall) or measurement.rainfall != 0:
            raise ValueError("Entscheidungsrunde ohne bestätigte Trockenbedingung.")
        observed_starts = self.stints.loc[self.stints.driver_number.eq(row.driver_number) &
                                         self.stints.lap_start.le(lap_number)]
        current_stint = observed_starts.loc[observed_starts.lap_start.eq(observed_starts.lap_start.max())]
        if len(current_stint) != 1:
            raise ValueError("Reifensatz am Prognosestart archivseitig nicht eindeutig.")
        stint = current_stint.iloc[0]
        if lap_number != 1 and lap_number == stint.lap_start:
            raise ValueError("Entscheidungsrunde fällt auf den ersten Umlauf nach einem Wechsel.")
        tyre_age = stint.tyre_age_at_start + lap_number - stint.lap_start
        if pd.isna(tyre_age) or not float(tyre_age).is_integer() or tyre_age < 0:
            raise ValueError("Reifenalter am Prognosestart fehlt.")
        earlier = laps.loc[laps.lap_number.lt(lap_number) & laps.lap_duration.gt(0)].copy()
        earlier["available"] = earlier.date_start + pd.to_timedelta(earlier.lap_duration, unit="s")
        previous = tuple(CompletedLap(int(item.lap_number), item.lap_duration, item.available)
                         for item in earlier.loc[earlier.available.lt(cutoff)].tail(3).itertuples())
        known_control = self.control.loc[self.control.index < cutoff]
        if not known_control.empty and known_control.iloc[-1] in {"sc", "vsc", "suspended"}:
            raise ValueError("Entscheidungsrunde liegt in einer bekannten Neutralisierung.")
        weather_state = Weather(**{
            name: value if pd.notna(value) else None for name, value in measurement[[
                "air_temperature", "track_temperature", "humidity", "rainfall", "wind_speed"
            ]].items()
        })
        # The tyre annotations are conditional ground-truth inputs about the
        # set already mounted. Their first receipt is not preserved by OpenF1.
        state = RaceState(
            int(self.event.season), int(self.event["round"]), self.event.date.date(), self.event.circuit_id,
            driver_id, row.team_id if pd.notna(row.team_id) else None, lap_number, row.date_start,
            previous_laps=previous, weather=weather_state, weather_available_at=measurement.date,
        )
        return state, Tyres(stint.compound, int(tyre_age))

    def observed_plan(self, driver_id, first, last):
        """Recover the realized plan as an explicit input to the conditional backtest."""
        laps = self.drivers[driver_id]
        driver_number = laps.driver_number.iloc[0]
        stints = self.stints.loc[self.stints.driver_number.eq(driver_number) &
                                 self.stints.lap_end.ge(first) & self.stints.lap_start.le(last)]
        stints = stints.sort_values("lap_start")
        cursor = first
        stops = []
        for stint in stints.itertuples():
            if max(first, stint.lap_start) != cursor:
                raise ValueError("Lücke oder Überlappung in den gemeldeten Stints.")
            if stint.lap_start > first:
                age = stint.tyre_age_at_start
                if pd.isna(age) or age < 0 or not float(age).is_integer():
                    raise ValueError("Reifenalter nach einem archivierten Stopp fehlt.")
                stops.append(Stop(int(stint.lap_start) - 1, Tyres(stint.compound, int(age))))
            cursor = int(stint.lap_end) + 1
        if cursor <= last or stints.empty:
            raise ValueError("Stintdaten decken die geplante Ziellänge nicht ab.")
        if self.pits.empty:
            raise ValueError("Boxenstoppquelle für den Strategieabgleich fehlt.")
        driver_key = "driver_number" if "driver_number" in self.pits else "driver_id"
        key_value = driver_number if driver_key == "driver_number" else driver_id
        pit_rows = self.pits[self.pits[driver_key].eq(key_value) & self.pits.lap_number.between(first, last)]
        if sorted(pit_rows.lap_number.tolist()) != [stop.after_lap for stop in stops]:
            raise ValueError("Boxenstoppliste und Stintwechsel stimmen nicht überein.")
        return Strategy("observed", tuple(stops))

    def targets(self, driver_id, first, last):
        laps = self.drivers[driver_id]
        rows = laps.loc[laps.lap_number.between(first, last)].copy().sort_values("lap_number")
        if (rows.lap_number.tolist() != list(range(first, last + 1))
                or not (np.isfinite(rows.lap_duration) & rows.lap_duration.gt(0)).all()
                or rows.date_start.isna().any()):
            raise ValueError("Keine vollständigen gemessenen Runden bis zur geplanten Zielrunde.")
        ends = rows.date_start + pd.to_timedelta(rows.lap_duration, unit="s")
        _, rows["actual_phase"] = session_status(rows.date_start, ends, self.control)
        # Report later rain separately. The simulation always assumes dry weather.
        rainy = self.weather.loc[self.weather.rainfall.eq(1), "date"]
        if not rainy.empty:
            rows["observed_rain"] = [rainy.between(start, end).any() for start, end in zip(rows.date_start, ends)]
        else:
            rows["observed_rain"] = False
        return rows


def metrics(frames, expected, actual):
    error = frames[expected] - frames[actual]
    return dict(n=len(error), mae_s=float(error.abs().mean()) if len(error) else None,
                rmse_s=float(np.sqrt(error.pow(2).mean())) if len(error) else None,
                bias_s=float(error.mean()) if len(error) else None)


def evaluate_race(race, lap_model, tyre_model, start, finish):
    scored = []
    skipped = Counter()
    for driver in race.drivers:
        try:
            state, tyres = race.snapshot(driver, start)
            targets = race.targets(driver, start, finish)
            plan = race.observed_plan(driver, start, finish)
            simulator = RaceSimulator(lap_model, tyre_model, state, finish,
                                      condition=Scenario(tyres=tyres, track_state="green"))
            simulated = simulator.run(plan)
            flat = simulator.run(plan, constant_pace=True)
        except ValueError as exc:
            reason = str(exc)
            if "außerhalb der Abdeckung bis" in reason:
                reason = "Reifenalter außerhalb der Modellabdeckung."
            skipped[reason] += 1
            continue
        rows = pd.DataFrame([asdict(lap) for lap in simulated.laps])
        rows["base_only_s"] = [lap.lap_time_s for lap in flat.laps]
        rows["observed_s"] = targets.lap_duration.to_numpy()
        rows["actual_phase"] = targets.actual_phase.to_numpy()
        rows["observed_rain"] = targets.observed_rain.to_numpy()
        rows["driver_id"] = driver
        rows["season"], rows["round"] = int(race.event.season), int(race.event["round"])
        rows["lap_model_version"] = simulator.lap_model_version
        scored.append(rows)
    return scored, skipped


def validate(root: Path, lap_release: Path, wear_release: Path, season: int, events, start: int):
    lap_model = LapPredictor(lap_release)
    tyre_model = TyreWearPredictor(wear_release)
    if start < 1 or len({number for number, _ in events}) != len(events)             or any(number < 1 or finish < start for number, finish in events):
        raise ValueError("Ungültige oder doppelte Validierungsrennen.")
    with FileLock(root / ".sync.lock", timeout=0):
        data = RaceData(root)
        frames, skips = [], {}
        for number, finish in events:
            race = HistoricalRace(data, season, number)
            rows, skipped = evaluate_race(race, lap_model, tyre_model, start, finish)
            frames.extend(rows)
            skips[str(number)] = dict(skipped)
        input_paths = data.paths
    if not frames:
        raise ValueError(f"Keine auswertbaren vollständigen Fahrerfenster. Ausschlüsse: {skips}")
    laps = pd.concat(frames, ignore_index=True)
    total = laps.groupby(["season", "round", "driver_id"]).agg(
        predicted_s=("lap_time_s", "sum"), observed_s=("observed_s", "sum"),
        base_only_s=("base_only_s", "sum"), laps=("number", "count"),
    ).reset_index()
    green = laps[laps.actual_phase.eq("green") & ~laps.observed_rain]
    green_pits = green.loc[green.pit_phase.ne("none")]
    manifest = dict(season=season, events=events, first_lap=start,
                    lap_version=lap_model.manifest["version"], tyre_version=tyre_model.release["version"],
                    inputs=input_paths, skipped=skips, driver_windows=len(total), races=total["round"].nunique(),
                    elapsed=metrics(total, "predicted_s", "observed_s"),
                    constant_elapsed=metrics(total, "base_only_s", "observed_s"),
                    timed_laps=metrics(laps, "lap_time_s", "observed_s"),
                    confirmed_green=metrics(green, "lap_time_s", "observed_s"),
                    confirmed_green_pit_laps=metrics(green_pits, "lap_time_s", "observed_s"),
                    constant_confirmed_green=metrics(green, "base_only_s", "observed_s"))
    code = Path(__file__).read_bytes() + Path(__file__).with_name("strategy.py").read_bytes()
    token = hashlib.sha256(code + json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:16]
    base = root / "simulation" / "validation"
    base.mkdir(parents=True, exist_ok=True)
    published = base / token
    with FileLock(base / ".export.lock", timeout=0):
        if not published.exists():
            with TemporaryDirectory(dir=base) as staging:
                out = Path(staging) / "output"
                out.mkdir()
                laps.to_csv(out / "lap_predictions.csv", index=False)
                total.to_csv(out / "driver_totals.csv", index=False)
                (out / "manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n")
                out.rename(published)
    return published
