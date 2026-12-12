"""Estimate dry-stint pace changes and project them from the lap-time API."""

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from f1_strategy.processing.race_data import regulation
from .lap_prediction import LapPredictor, RaceState, Scenario, snapshot, utc

SCHEMA = "dry-stint-pace/1"
COMPOUNDS = ("SOFT", "MEDIUM", "HARD")
HORIZONS = (1, 3, 5, 10)
KNOTS = (12, 24)


def age_basis(age, family):
    age = np.asarray(age, dtype=float)
    if family == "linear":
        return (age / 10)[:, None]
    first, second = KNOTS
    return np.column_stack((np.minimum(age, first), np.clip(age - first, 0, second - first),
                            np.maximum(age - second, 0))) / 10


def components(model, compound, age, horizon):
    """Pace changes in seconds from a fixed reference lap, assuming constant weather."""
    fuel = float(model["fuel_per_lap_s"]) * horizon
    current = age_basis(age, model["family"])
    future = age_basis(np.asarray(age, dtype=float) + horizon, model["family"])
    rates = np.asarray([model["curves"][item] for item in compound], dtype=float)
    return fuel, np.sum((future - current) * rates, axis=1)


@dataclass(frozen=True)
class DryStintCurve:
    compound: str
    minimum_age: float
    maximum_age: float
    family: str
    slopes_per_ten_laps: tuple[float, ...]

    def cumulative_penalty(self, age: int) -> float:
        if not 0 <= age <= self.maximum_age:
            raise ValueError(f"{self.compound}: Reifenalter {age} außerhalb der Abdeckung bis {self.maximum_age:g}.")
        # No wear extrapolation during the two warm-up laps. The simulation's
        # pit-out penalty accounts for those conditions separately.
        values = age_basis([max(age, self.minimum_age)], self.family)[0]
        return float(values @ self.slopes_per_ten_laps)


@dataclass(frozen=True)
class DryPaceProfile:
    version: str
    fuel_per_lap_s: float
    curves: tuple[DryStintCurve, ...]
    trained_regulation: bool


@dataclass(frozen=True)
class WearForecast:
    laps_ahead: int
    tyre_delta_s: float
    fuel_proxy_delta_s: float
    pace_delta_s: float
    lower_delta_s: float | None
    upper_delta_s: float | None
    projected_lap_time_s: float | None
    version: str
    notes: tuple[str, ...]


class TyreWearPredictor:
    """Forecast within a single fitted dry stint; optionally anchor to a lap model."""

    def __init__(self, release: str | Path, lap_predictor: LapPredictor | None = None):
        self.release = json.loads((Path(release) / "manifest.json").read_text())
        if self.release["schema"] != SCHEMA:
            raise ValueError("Inkompatibles Reifenmodellformat.")
        self.lap_predictor = lap_predictor

    def _require_available(self, state: RaceState):
        cutoff = min(utc(state.as_of).date(), state.event_date)
        if cutoff < date.fromisoformat(self.release["available_from"]):
            raise ValueError("Der Reifenmodellstand war vor diesem Rennen noch nicht verfügbar.")

    def profile_at(self, state: RaceState) -> DryPaceProfile:
        """Return the available dry-stint curves for an explicit simulation."""
        self._require_available(state)
        model = self.release["model"]
        curves = tuple(DryStintCurve(compound, low, high, model["family"], tuple(model["curves"][compound]))
                       for compound, (low, high) in model["support"].items())
        return DryPaceProfile(self.release["version"], model["fuel_per_lap_s"], curves,
                              regulation(state.season) in self.release["regulations"])

    def predict(self, state: RaceState, laps_ahead: int, *, stint_lap: int,
                scenario: Scenario | None = None) -> WearForecast:
        if not isinstance(laps_ahead, int) or isinstance(laps_ahead, bool) or not 1 <= laps_ahead <= max(HORIZONS):
            raise ValueError("Der Horizont muss zwischen 1 und 10 Runden liegen.")
        if not isinstance(stint_lap, int) or not 3 <= stint_lap <= state.lap_number:
            raise ValueError("Die Prognose beginnt frühestens in der dritten Runde auf dem aktuellen Reifensatz.")
        scenario = scenario or Scenario()
        frame, route, tyres, track = snapshot(state, scenario)
        self._require_available(state)
        if route != "ordinary" or track != "green":
            raise ValueError("Die Stintprognose benötigt einen grünen Rennzustand ohne Boxenein- oder -ausfahrt.")
        rain = frame.rainfall.iloc[0]
        if pd.isna(rain) or float(rain) != 0:
            raise ValueError("Die Stintprognose benötigt einen ausdrücklich trockenen Rennzustand.")
        if tyres is None or tyres.compound not in self.release["model"]["support"]:
            raise ValueError("Keine trainierte Abdeckung für diese Reifenmischung.")
        if tyres.age_laps < stint_lap - 1:
            raise ValueError("Reifenalter ist kleiner als die Zahl der bereits gefahrenen Stintrunden.")
        low, high = self.release["model"]["support"][tyres.compound]
        if not low <= tyres.age_laps <= tyres.age_laps + laps_ahead <= high:
            raise ValueError(f"Prognose benötigt Reifenalter und Zielalter im beobachteten Bereich {low:g}–{high:g}.")
        fuel, wear = components(self.release["model"], [tyres.compound], [tyres.age_laps], laps_ahead)
        delta = float(fuel + wear[0])
        radius = self.release["intervals"].get(str(laps_ahead), {}).get("radius_s")
        notes = []
        if str(frame.regulation.iloc[0]) not in self.release["regulations"]:
            notes.append("Übertragung auf ein Reglement ohne Trainingsdaten.")
        if radius is None:
            notes.append("Für diesen Horizont liegt kein kalibriertes Intervall vor.")
        projected = None
        if self.lap_predictor:
            anchor = self.lap_predictor.predict(state, scenario)
            if anchor.expected_seconds is not None:
                projected = anchor.expected_seconds + delta
            notes.extend(anchor.warnings)
        return WearForecast(laps_ahead, float(wear[0]), float(fuel), delta,
                            delta - radius if radius is not None else None,
                            delta + radius if radius is not None else None,
                            projected, self.release["version"], tuple(notes))
