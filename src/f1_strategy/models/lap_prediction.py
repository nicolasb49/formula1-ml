"""Prediction contract for simulation and a future replay adapter."""

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import joblib
import pandas as pd
import sklearn

from f1_strategy.processing.race_data import circuit_layout, regulation
from .lap_data import COMPOUNDS, INPUTS
from .lap_estimator import has_weather
from .lap_training import SCHEMA


@dataclass(frozen=True)
class CompletedLap:
    number: int
    seconds: float
    available_at: datetime


@dataclass(frozen=True)
class Weather:
    air_temperature: float | None = None
    track_temperature: float | None = None
    humidity: float | None = None
    rainfall: bool | None = None
    wind_speed: float | None = None


@dataclass(frozen=True)
class Tyres:
    compound: str
    age_laps: int


@dataclass(frozen=True)
class PriorForm:
    available_at: datetime
    driver_finish_fraction: float | None = None
    team_finish_fraction: float | None = None
    circuit_quali_s: float | None = None


@dataclass(frozen=True)
class RaceState:
    season: int
    round: int
    event_date: date
    circuit_id: str
    driver_id: str
    team_id: str | None
    lap_number: int
    as_of: datetime
    previous_laps: tuple[CompletedLap, ...] = ()
    weather: Weather | None = None
    weather_available_at: datetime | None = None
    tyres: Tyres | None = None
    tyres_available_at: datetime | None = None
    track_state: str = "unknown"
    track_available_at: datetime | None = None
    prior: PriorForm | None = None


@dataclass(frozen=True)
class Scenario:
    tyres: Tyres | None = None
    weather: Weather | None = None
    track_state: str | None = None
    pit_phase: str = "none"


@dataclass(frozen=True)
class Prediction:
    expected_seconds: float | None
    lower_seconds: float | None
    upper_seconds: float | None
    route: str
    version: str
    model: str
    calibration_races: int
    warnings: tuple[str, ...]


def utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Prognose- und Verfügbarkeitszeiten benötigen eine Zeitzone.")
    return value.astimezone(timezone.utc)


def before(available: datetime | None, cutoff: datetime):
    if available is None or utc(available) >= cutoff:
        raise ValueError("Jede verwendete Beobachtung muss strikt vor as_of verfügbar sein.")
    return utc(available)


def _number(value, name, minimum=None, maximum=None):
    if value is not None and (not math.isfinite(value) or
                              (minimum is not None and value < minimum) or
                              (maximum is not None and value > maximum)):
        raise ValueError(f"Ungültiger Wert für {name}.")


def snapshot(state: RaceState, scenario: Scenario):
    cutoff = utc(state.as_of)
    if state.season != state.event_date.year or state.lap_number < 1 or state.round < 1 or not state.driver_id or not state.circuit_id:
        raise ValueError("Ungültige Saison, Runde oder Rundennummer.")
    if not state.event_date - timedelta(days=1) <= cutoff.date() <= state.event_date + timedelta(days=2):
        raise ValueError("as_of liegt außerhalb des Rennwochenendes.")
    seen = set()
    for lap in state.previous_laps:
        before(lap.available_at, cutoff)
        if not 1 <= lap.number < state.lap_number or lap.number in seen:
            raise ValueError("Rundenhistorie enthält eine Zielrunde, zukünftige Runde oder ein Duplikat.")
        _number(lap.seconds, "Rundenzeit", 0.001)
        seen.add(lap.number)
    recent = sorted(state.previous_laps, key=lambda lap: lap.number)[-3:]
    weather = state.weather
    if weather is not None and cutoff - before(state.weather_available_at, cutoff) > timedelta(minutes=5):
        weather = None
    weather = scenario.weather or weather or Weather()
    for field in ("air_temperature", "track_temperature"):
        _number(getattr(weather, field), field)
    _number(weather.humidity, "Luftfeuchte", 0, 100)
    _number(weather.wind_speed, "Windgeschwindigkeit", 0)
    _number(weather.rainfall, "Niederschlag", 0, 1)
    if state.tyres:
        before(state.tyres_available_at, cutoff)
    tyres = scenario.tyres or state.tyres
    if tyres:
        if tyres.compound not in COMPOUNDS:
            raise ValueError("Unbekannte Reifenmischung.")
        _number(tyres.age_laps, "Reifenalter", 0)
    if state.track_state != "unknown":
        before(state.track_available_at, cutoff)
    track = scenario.track_state or state.track_state
    if track not in {"unknown", "green", "sc", "vsc", "suspended", "exceptional"}:
        raise ValueError("Unbekannter Streckenzustand.")
    if scenario.pit_phase not in {"none", "pit_in", "pit_out"}:
        raise ValueError("Ungültiges Boxenszenario.")
    prior = state.prior
    if prior:
        day = datetime.combine(state.event_date, datetime.min.time(), timezone.utc)
        before(prior.available_at, min(day, cutoff))
        _number(prior.driver_finish_fraction, "Fahrerform", 0, 1)
        _number(prior.team_finish_fraction, "Teamform", 0, 1)
        _number(prior.circuit_quali_s, "Qualifying-Referenz", 0.001)
    values = dict(
        driver_id=state.driver_id, team_id=state.team_id,
        circuit_layout=circuit_layout(state.circuit_id, state.season),
        regulation=regulation(state.season), lap_number=state.lap_number,
        driver_recent_finish_fraction=prior.driver_finish_fraction if prior else None,
        team_recent_finish_fraction=prior.team_finish_fraction if prior else None,
        circuit_prior_quali_s=prior.circuit_quali_s if prior else None,
        last_lap_time_s=recent[-1].seconds if recent else None,
        mean_last_3_lap_time_s=sum(row.seconds for row in recent) / len(recent) if recent else None,
        **vars(weather),
    )
    if track in {"suspended", "exceptional"} or track in {"sc", "vsc"} and scenario.pit_phase != "none":
        route = "unsupported"
    elif track in {"sc", "vsc"}:
        route = track
    elif scenario.pit_phase != "none":
        route = scenario.pit_phase
    else:
        route = "opening" if state.lap_number == 1 else "ordinary"
    frame = pd.DataFrame([values], columns=INPUTS)
    frame["compound_eval"] = tyres.compound if tyres else None
    frame["age_eval"] = float(tyres.age_laps) if tyres else float("nan")
    return frame, route, tyres, track


class LapPredictor:
    """Load a trusted local release. Each call chooses a model safe for its event date."""

    def __init__(self, release: str | Path):
        self.release = Path(release)
        self.manifest = json.loads((self.release / "manifest.json").read_text())
        if self.manifest["schema"] != SCHEMA or self.manifest["sklearn"] != sklearn.__version__:
            raise ValueError("Inkompatibles Modellformat oder scikit-learn-Version. Modell neu trainieren.")
        self._models = {}

    def _select(self, state):
        cutoff = min(utc(state.as_of).date(), state.event_date)
        eligible = [row for row in self.manifest["snapshots"] if date.fromisoformat(row["available_from"]) <= cutoff]
        return max(eligible, key=lambda row: row["available_from"], default=None)

    def predict(self, state: RaceState, scenario: Scenario | None = None) -> Prediction:
        frame, route, tyres, track = snapshot(state, scenario or Scenario())
        version = self._select(state)
        if not version:
            recent = frame.mean_last_3_lap_time_s.iloc[0]
            point = float(recent) if route == "ordinary" and recent is not None and math.isfinite(recent) else None
            return Prediction(point, None, None, route, self.manifest["version"], "observed_pace", 0,
                              ("Kein trainierter Modellstand vor dem Rennen. Nur Messrunden-Baseline verfügbar.",))
        warnings = []
        if track == "unknown":
            warnings.append("Streckenzustand unbekannt, Prognose gilt für normalen Rennbetrieb.")
        tag = version["tag"]
        if tag not in self._models:
            path = self.release / version["file"]
            if hashlib.sha256(path.read_bytes()).hexdigest() != version["sha256"]:
                raise ValueError("Prüfsumme des Modellartefakts stimmt nicht.")
            self._models[tag] = joblib.load(path)
        archive = self._models[tag]
        regime = str(frame.regulation.iloc[0])
        if regime not in version.get("components", {}).get("new_regime", {}).get("regimes", [regime]):
            warnings.append("Neues Reglement ohne Trainingsdaten, Prognose nutzt die Pace-Baseline.")
        model = archive.component(bool(has_weather(frame).iloc[0]), regime)
        expected, supported = model.predict(frame, pd.Series([route]), conditional=tyres is not None)
        if tyres is not None and not supported[0]:
            warnings.append("Reifeneffekt für diesen Zustand liegt außerhalb der Modellabdeckung.")
        if route == "unsupported" or not math.isfinite(expected[0]):
            warnings.append("Für diese Rennsituation gibt es keine belastbare Rundenzeitprognose.")
            return Prediction(None, None, None, route, f"{self.manifest['version']}/{tag}", model.name, 0,
                              tuple(warnings))
        interval = model.intervals.get("tyre" if supported[0] else route)
        point = float(expected[0])
        if interval is None:
            warnings.append("Zu wenige zeitlich getrennte Kalibrierdaten für ein Intervall.")
        elif interval["races"] < 2:
            warnings.append("Das Intervall beruht auf nur einem Kalibrierrennen.")
        return Prediction(point, max(1., point - interval["radius"]) if interval else None,
                          point + interval["radius"] if interval else None,
                          route, f"{self.manifest['version']}/{tag}", model.name,
                          interval["races"] if interval else 0, tuple(warnings))
