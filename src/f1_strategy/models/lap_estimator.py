"""Statistical pace, residual regressors and condition-specific adjustments."""

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, OrdinalEncoder, StandardScaler

from .lap_data import CATEGORIES, COMPOUNDS, INPUTS, NUMBERS

CANDIDATES = ("baseline", "ridge", "boosting", "adaptive")
CONDITIONS = ("opening", "pit_in", "pit_out", "sc", "vsc")


def model_inputs(frame):
    inputs = frame[INPUTS].copy()
    inputs[CATEGORIES] = inputs[CATEGORIES].astype(object).fillna("unknown")
    inputs[NUMBERS] = inputs[NUMBERS].astype(float)
    return inputs


class PaceBaseline:
    def fit(self, clean):
        self.by_track = clean.groupby("circuit_layout").lap_time_s.median().to_dict()
        self.overall = float(clean.lap_time_s.median())
        ratio = clean.lap_time_s.div(clean.circuit_prior_quali_s.where(clean.circuit_prior_quali_s.gt(0)))
        self.quali_ratio = float(ratio.median()) if ratio.notna().any() else None
        return self

    def predict(self, frame):
        fallback = frame.circuit_layout.map(self.by_track).fillna(self.overall)
        if self.quali_ratio is not None:
            fallback = (frame.circuit_prior_quali_s * self.quali_ratio).fillna(fallback)
        return frame.mean_last_3_lap_time_s.fillna(frame.last_lap_time_s).fillna(fallback).to_numpy(dtype=float, copy=True)


def residual_model(name):
    if name == "ridge":
        prep = ColumnTransformer([
            ("category", OneHotEncoder(handle_unknown="ignore"), CATEGORIES),
            ("number", make_pipeline(SimpleImputer(strategy="median", add_indicator=True,
                                                    keep_empty_features=True), StandardScaler()), NUMBERS),
        ])
        return make_pipeline(prep, Ridge(alpha=35, solver="lsqr"))
    prep = ColumnTransformer([
        ("category", OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=np.nan), CATEGORIES),
        ("number", "passthrough", NUMBERS),
    ])
    return make_pipeline(prep, HistGradientBoostingRegressor(
        categorical_features=list(range(len(CATEGORIES))), max_iter=110, max_leaf_nodes=15,
        min_samples_leaf=40, l2_regularization=8, random_state=11, early_stopping=False,
    ))


def tyre_basis(compounds, ages):
    active = np.column_stack([compounds.eq(compound) for compound in COMPOUNDS]).astype(float)
    scaled = ages.to_numpy(float) / 10
    return np.column_stack([active, active * scaled[:, None]])


class LapEstimator:
    def __init__(self, name):
        self.name = name
        self.residual = None
        self.tyres = None
        self.tyre_support = {}
        self.condition_offsets = {}
        self.intervals = {}
        self.regimes = set()

    def fit(self, frame):
        clean = frame.loc[frame.actual_phase.eq("ordinary") & frame.lap_time_s.notna()].copy()
        self.regimes = set(clean.regulation.dropna().unique())
        self.baseline = PaceBaseline().fit(clean)
        if self.name != "baseline":
            self.residual = residual_model(self.name)
            self.residual.fit(model_inputs(clean), clean.lap_time_s - self.baseline.predict(clean))
        # Residuals are learned by context, with neither lap outcome nor phase used as model input.
        error = frame.lap_time_s - self.pace(frame)
        for condition in CONDITIONS:
            selected = frame.actual_phase.eq(condition)
            if condition in {"sc", "vsc"}:
                selected = frame.status_at_start.eq(condition) & frame.pit_phase_realized.eq("none")
                selected &= ~frame.actual_phase.isin(["suspended", "mixed"])
            selected &= error.notna()
            rows = frame.loc[selected]
            if len(rows) >= 15:
                self.condition_offsets[condition] = {
                    "seconds": float(error.loc[selected].median()), "laps": int(len(rows)),
                    "races": int(rows.event_date.nunique()),
                }
        annotated = clean.loc[clean.compound_eval.isin(COMPOUNDS) & clean.age_eval.ge(0)].copy()
        coverage = annotated.groupby("compound_eval").age_eval.agg(["size", "min", "max"])
        for compound, row in coverage.iterrows():
            races = annotated.loc[annotated.compound_eval.eq(compound), "event_date"].nunique()
            if row["size"] >= 40 and races >= 2:
                self.tyre_support[compound] = [float(row["min"]), float(row["max"])]
        annotated = annotated[annotated.compound_eval.isin(self.tyre_support)]
        if not annotated.empty:
            # Remove driver/race fixed effects before learning tyre adjustments.
            group = [annotated.event_date, annotated.driver_id]
            basis = pd.DataFrame(tyre_basis(annotated.compound_eval, annotated.age_eval), index=annotated.index)
            centred = basis - basis.groupby(group).transform("mean")
            target = error.loc[annotated.index]
            target = target.clip(-8, 8)
            self.tyres = Ridge(alpha=60, fit_intercept=False).fit(
                centred.to_numpy(), target - target.groupby(group).transform("mean")
            )
            self.tyre_centre = basis.mean().to_numpy()
        return self

    def pace(self, frame):
        point = self.baseline.predict(frame)
        if self.residual is not None:
            correction = self.residual.predict(model_inputs(frame))
            if self.name == "adaptive":
                # Keep the observed pace anchor under venue and regulation shifts.
                correction = np.clip(correction, -4, 4)
                correction *= np.where(frame.mean_last_3_lap_time_s.notna(), .65, 1)
            point += correction
        return point

    def tyre_adjustment(self, compounds, ages):
        out = np.zeros(len(compounds))
        supported = np.zeros(len(compounds), dtype=bool)
        if self.tyres is None:
            return out, supported
        for tyre, (lower, upper) in self.tyre_support.items():
            supported |= compounds.eq(tyre).fillna(False).to_numpy(bool) & ages.between(lower, upper).to_numpy(bool)
        if supported.any():
            basis = tyre_basis(compounds.loc[supported], ages.loc[supported])
            out[supported] = self.tyres.predict(basis - self.tyre_centre)
        return out, supported

    def predict(self, frame, route, *, conditional=False):
        point = self.pace(frame)
        supported = np.zeros(len(frame), dtype=bool)
        routes = route.to_numpy()
        if conditional:
            adjustment, supported = self.tyre_adjustment(frame.compound_eval, frame.age_eval)
            supported &= routes == "ordinary"
            point += np.where(supported, adjustment, 0)
        for condition in CONDITIONS:
            offset = self.condition_offsets.get(condition)
            point[routes == condition] += offset["seconds"] if offset else np.nan
        point[routes == "unsupported"] = np.nan
        return np.maximum(point, 1), supported


def route_for_frame(frame):
    """Backtest routing uses only messages available at lap start and lap number."""
    route = frame.status_at_start.map({"green": "ordinary", "unknown": "ordinary",
                                      "sc": "sc", "vsc": "vsc", "suspended": "unsupported"})
    return route.mask(route.eq("ordinary") & frame.lap_number.eq(1), "opening")


def error_radius(errors, level=.9):
    absolute = np.sort(np.abs(np.asarray(errors, dtype=float)))
    n = len(absolute)
    rank = int(np.ceil((n + 1) * level))
    if n < 20 or rank > n:
        return None
    return float(absolute[rank - 1])


def calibrate(model, frame):
    route = route_for_frame(frame)
    point, _ = model.predict(frame, route)
    errors = frame.lap_time_s - point
    for condition in ("ordinary", *CONDITIONS):
        # Known-at-start phase for standard replay. Explicit pit scenarios
        # can only be checked conditionally on the archived recorded phase.
        values = errors.loc[route.eq(condition)].dropna()
        if condition.startswith("pit_"):
            subset = frame.loc[frame.actual_phase.eq(condition)]
            if not subset.empty:
                simulated, _ = model.predict(subset, pd.Series(condition, index=subset.index))
                values = (subset.lap_time_s - simulated).dropna()
        if (radius := error_radius(values)) is not None:
            model.intervals[condition] = {"radius": radius, "laps": len(values),
                                          "races": frame.loc[values.index].event_date.nunique()}
    conditional, possible = model.predict(frame, route, conditional=True)
    mask = possible & frame.actual_phase.eq("ordinary")
    values = (frame.lap_time_s.loc[mask] - conditional[mask]).dropna()
    if (radius := error_radius(values)) is not None:
        model.intervals["tyre"] = {"radius": radius, "laps": len(values),
                                   "races": frame.loc[values.index].event_date.nunique()}


def has_weather(frame):
    return frame[["track_temperature", "air_temperature", "rainfall"]].notna().any(axis=1)


class SelectedPace:
    """Choose one of two prevalidated components by input availability."""

    def __init__(self, with_weather, without_weather, fallback):
        self.with_weather = with_weather
        self.without_weather = without_weather
        self.fallback = fallback

    @property
    def name(self):
        return f"{self.without_weather.name}/{self.with_weather.name}"

    def component(self, weather_available, regulation=None):
        if regulation not in self.fallback.regimes:
            return self.fallback
        return self.with_weather if weather_available else self.without_weather
