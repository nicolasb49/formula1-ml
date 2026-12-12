"""Data and model adapters for the command-centre web application."""

import json
from dataclasses import asdict
from functools import lru_cache
from logging import getLogger
from pathlib import Path
from threading import RLock, Thread
from types import SimpleNamespace

import pandas as pd
from filelock import FileLock

from f1_strategy.processing.outcomes import archived_tyres
from f1_strategy.processing.race_data import RaceData
from f1_strategy.replay.race import CAR_FIELDS, ReplayRace
from f1_strategy.replay.timeline import millis, value_or_none

LOG = getLogger(__name__)


def records(frame, columns):
    return [{column: value_or_none(value) for column, value in row.items()}
            for row in frame.reindex(columns=columns).to_dict("records")]


def _release(root, kind, schema):
    candidates = []
    for path in (root / "models" / kind).glob("*/manifest.json"):
        try:
            manifest = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if manifest.get("schema") == schema:
            candidates.append(path)
    return max(candidates, key=lambda path: path.stat().st_mtime).parent if candidates else None


class Dashboard:
    def __init__(self, root, lap_model=None, tyre_model=None):
        self.root = root
        self.lock = RLock()
        self.generation = None
        self.data = None
        self.job = None
        self.lap_predictor = self.wear_predictor = None
        try:
            from f1_strategy.models.lap_prediction import LapPredictor
            from f1_strategy.models.lap_training import SCHEMA as LAP_SCHEMA
            from f1_strategy.models.tyre_wear import SCHEMA as TYRE_SCHEMA, TyreWearPredictor
        except ModuleNotFoundError:
            if lap_model or tyre_model:
                raise ValueError("Für ML-Funktionen das Projekt mit dem Extra [ml] installieren.")
        else:
            lap_model = lap_model or _release(root, "lap_time", LAP_SCHEMA)
            tyre_model = tyre_model or _release(root, "tyre_wear", TYRE_SCHEMA)
            if lap_model:
                self.lap_predictor = LapPredictor(lap_model)
            if tyre_model:
                self.wear_predictor = TyreWearPredictor(tyre_model)

    def _refresh(self):
        path = self.root / "metadata.sqlite3"
        if not path.is_file():
            raise ValueError("Kein Datenbestand vorhanden. Zuerst f1-strategy sync --level results ausführen.")
        stamp = path.stat().st_mtime_ns
        if self.generation != stamp:
            self.data = RaceData(self.root)
            self.generation = stamp
            self._event.cache_clear()
            self._replay.cache_clear()

    def _read(self, function, *args):
        with self.lock:
            with FileLock(self.root / ".sync.lock", timeout=2):
                self._refresh()
                return function(*args)

    def catalog(self):
        def collect():
            events = self.data.calendar.sort_values(["season", "round"], ascending=[False, True])
            rows = []
            for item in events.itertuples(index=False):
                season, number = int(item[0]), int(item[1])
                prefix = f"openf1/{season}/{number}/R"
                rows.append(dict(season=season, round=number, name=item.race_name, circuit=item.circuit,
                                 date=item.date.date().isoformat(),
                                 replay=any(key.startswith(f"{prefix}/location/") for key in self.data.paths)))
            return dict(events=rows, models=self.model_info())
        return self._read(collect)

    def model_info(self):
        return dict(lap=self.lap_predictor.manifest["version"] if self.lap_predictor else None,
                    tyre=self.wear_predictor.release["version"] if self.wear_predictor else None)

    @lru_cache(maxsize=12)
    def _event(self, season, number):
        rows = self.data.calendar.query("season == @season and round == @number")
        if rows.empty:
            raise ValueError("Grand Prix fehlt im lokalen Kalender.")
        return rows.iloc[0], self.data.race(season, number)

    @lru_cache(maxsize=2)
    def _replay(self, season, number):
        return ReplayRace(self.data, season, number)

    def replay(self, season, number):
        return self._read(self._replay, season, number)

    def _results(self, season, number):
        return self.data.results.query("season == @season and round == @number").sort_values("position")

    def overview(self, season, number):
        def collect():
            event, race = self._event(season, number)
            rows = self._results(season, number)
            result_fields = ["driver_id", "driver_number", "given_name", "family_name", "team",
                             "position", "grid", "points", "laps", "status", "time"]
            results = records(rows, result_fields)
            qualify = self.data.qualifying.query("season == @season and round == @number")
            drivers = {row["driver_id"]: row for row in records(pd.concat([qualify, rows]), result_fields)}
            fastest = None
            if not race.laps.empty:
                timed = race.laps[race.laps.lap_duration.gt(0)]
                if not timed.empty:
                    lap = timed.loc[timed.lap_duration.idxmin()]
                    fastest = dict(driver_id=lap.driver_id, seconds=float(lap.lap_duration), lap=int(lap.lap_number))
                for driver in race.laps.driver_id.unique():
                    drivers.setdefault(driver, dict(driver_id=driver))
            coverage = {}
            for dataset in ("laps", "stints", "weather", "race_control", "position", "intervals", "location", "car_data"):
                path = f"{race.open}/{dataset}"
                coverage[dataset] = path in self.data.paths or any(key.startswith(path + "/") for key in self.data.paths)
            coverage["laps"] = not race.laps.empty
            pits = race.pits()
            return dict(season=season, round=number, name=event.race_name, circuit=event.circuit,
                        country=event.country, date=event.date.date().isoformat(), regulation=event.regulation,
                        results=results, drivers=list(drivers.values()), fastest=fastest, coverage=coverage,
                        pit_count=int(len(pits)) if not pits.empty else None)
        return self._read(collect)

    def analytics(self, season, number, driver, comparison=None, lap=None):
        def collect():
            _, race = self._event(season, number)
            if race.laps.empty:
                return dict(drivers=[], telemetry=[], stints=[])
            joined = race.laps.join(archived_tyres(race))
            columns = ["lap_number", "lap_duration", "compound", "tyre_age", "stint_number",
                       "duration_sector_1", "duration_sector_2", "duration_sector_3"]
            selectors = list(dict.fromkeys(item for item in [driver, comparison] if item))
            drivers, telemetry = [], []
            stints = []
            for identity in selectors:
                frame = joined[joined.driver_id.eq(identity)]
                if frame.empty:
                    continue
                drivers.append(dict(driver_id=identity, laps=records(frame, columns)))
                if identity == driver:
                    for (_, compound), rows in frame.dropna(subset=["compound"]).groupby(["stint_number", "compound"]):
                        stints.append(dict(compound=compound, start=int(rows.lap_number.min()),
                                           end=int(rows.lap_number.max()), age=value_or_none(rows.tyre_age.iloc[0]),
                                           samples=int(rows.lap_duration.count())))
                if race.source != "openf1":
                    continue
                driver_number = int(frame.driver_number.iloc[0])
                car = race.read(f"car_data/{driver_number}")
                if car.empty:
                    continue
                chosen = frame[frame.lap_number.eq(lap)] if lap else frame[frame.lap_duration.gt(0)].nsmallest(1, "lap_duration")
                if chosen.empty:
                    continue
                row = chosen.iloc[0]
                if pd.isna(row.date_start) or pd.isna(row.lap_duration) or row.lap_duration <= 0:
                    continue
                stream = car[car.date.between(row.date_start, row.date_start + pd.Timedelta(seconds=row.lap_duration))].copy()
                stream["elapsed_s"] = (stream.date - row.date_start).dt.total_seconds().round(3)
                telemetry.append(dict(driver_id=identity, lap=int(row.lap_number),
                                      samples=records(stream, ["elapsed_s", *CAR_FIELDS])))
            return dict(drivers=drivers, telemetry=telemetry, stints=stints)
        return self._read(collect)

    def state(self, season, number, cursor, driver):
        replay = self.replay(season, number)
        selected = next((k for k, row in replay.drivers.items() if row["driver_id"] == driver), None)
        if selected is None:
            raise ValueError("Für diesen Fahrer liegt kein Replay-Zustand vor.")
        return replay.model_state_at(cursor, selected)

    def prediction(self, season, number, cursor, driver, compound=None, age=None):
        if not self.lap_predictor:
            raise ValueError("Kein trainiertes Rundenzeitmodell gefunden.")
        from f1_strategy.models.lap_prediction import Scenario, Tyres

        state = self.state(season, number, cursor, driver)
        scenario = Scenario(tyres=Tyres(compound, age)) if compound is not None and age is not None else None
        prediction = self.lap_predictor.predict(state, scenario)
        return dict(lap=state.lap_number, timestamp=state.as_of.isoformat(), completed=len(state.previous_laps),
                    track=state.track_state, forecast=asdict(prediction), hypothetical=scenario is not None)

    def tyre_curves(self, season, number, cursor, driver):
        if not self.wear_predictor:
            raise ValueError("Kein trainiertes Reifenmodell gefunden.")
        state = self.state(season, number, cursor, driver)
        profile = self.wear_predictor.profile_at(state)
        curves = []
        for curve in profile.curves:
            ages = range(int(curve.minimum_age), int(curve.maximum_age) + 1)
            baseline = curve.cumulative_penalty(int(curve.minimum_age))
            curves.append(dict(compound=curve.compound, points=[
                [age, curve.cumulative_penalty(age) - baseline] for age in ages
            ]))
        return dict(version=profile.version, fuel_s_per_lap=profile.fuel_per_lap_s,
                    regulation_trained=profile.trained_regulation, curves=curves)

    def strategies(self, payload):
        if not self.wear_predictor or not self.lap_predictor:
            raise ValueError("Rundenzeit- und Reifenmodell sind für Strategy Lab erforderlich.")
        from f1_strategy.models.lap_prediction import Scenario, Tyres
        from f1_strategy.simulation.strategy import RaceSimulator, Stop, Strategy

        state = self.state(int(payload["season"]), int(payload["round"]), int(payload["t_ms"]), payload["driver"])
        end = int(payload["finish"])
        if not state.lap_number <= end <= state.lap_number + 80:
            raise ValueError("Die Zielrunde muss zwischen der nächsten Runde und 80 Runden danach liegen.")
        plans = payload["plans"]
        if not isinstance(plans, list) or not 2 <= len(plans) <= 8:
            raise ValueError("Zwei bis acht Vergleichspläne angeben.")
        tyres = Tyres(payload["compound"], int(payload["age"]))
        track = "green" if payload.get("assume_green") is True else state.track_state
        simulation = RaceSimulator(self.lap_predictor, self.wear_predictor, state, end,
                                   Scenario(tyres=tyres, track_state=track))
        scored, rejected = [], []
        for plan in plans:
            name = str(plan["name"])[:48]
            raw_stops = plan["stops"]
            if not isinstance(raw_stops, list) or len(raw_stops) > 5:
                raise ValueError("Pro Strategie sind bis zu fünf Stopps möglich.")
            try:
                stops = tuple(Stop(int(stop["lap"]), Tyres(stop["compound"], int(stop.get("age", 0))))
                              for stop in raw_stops)
                result = simulation.run(Strategy(name, stops))
            except ValueError as exc:
                rejected.append(dict(name=name, reason=str(exc)))
            else:
                scored.append(dict(name=name, total_s=result.elapsed_s, pit_s=result.pit_loss_s,
                                   laps=[[lap.number, lap.lap_time_s, lap.elapsed_s] for lap in result.laps]))
        return dict(first=state.lap_number, finish=end, notes=simulation.notes,
                    model=simulation.lap_model_version, tyre_model=simulation.profile.version,
                    results=sorted(scored, key=lambda row: row["total_s"]), rejected=rejected)

    def download(self, season, number):
        self._read(self._event, season, number)
        with self.lock:
            if self.job and self.job["state"] == "running":
                raise ValueError("Ein Datenimport läuft bereits.")
            self.job = dict(state="running", season=season, round=number)
        Thread(target=self._download, args=(season, number), daemon=True).start()
        return self.import_status()

    def _download(self, season, number):
        from f1_strategy.ingestion.pipeline import sync

        args = SimpleNamespace(start_year=season, end_year=season, race_round=number,
                               level="timing", session="R", telemetry=season >= 2023, replay=season >= 2023,
                               driver=None, fastf1=False, refresh=False)
        status = dict(state="complete", season=season, round=number)
        try:
            sync(self.root, args)
        except Exception as exc:
            LOG.exception("Replay data import failed")
            status.update(state="failed", message=str(exc))
        with self.lock:
            self.generation = None
            self.job = status

    def import_status(self):
        with self.lock:
            return dict(self.job) if self.job else {"state": "idle"}
