"""Chronological race-block evaluation and immutable local model releases."""

import hashlib
import json
import platform
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import joblib
import numpy as np
import pandas as pd
import sklearn
from filelock import FileLock
from threadpoolctl import threadpool_limits

from f1_strategy.processing.race_data import RaceData
from .lap_data import INPUTS, load_races
from .lap_estimator import CANDIDATES, LapEstimator, SelectedPace, calibrate, has_weather, route_for_frame

SCHEMA = "lap-pace/2"
EMBARGO_DAYS = 3


def describe(frame, estimate, radius):
    error = frame.lap_time_s - estimate
    scored = error.dropna()
    interval = radius.notna() & error.notna()
    return dict(rows=len(frame), measured=int(frame.lap_time_s.count()), scored=len(scored),
                mae_s=float(scored.abs().mean()) if len(scored) else None,
                bias_s=float(-scored.mean()) if len(scored) else None,
                rmse_s=float(np.sqrt(scored.pow(2).mean())) if len(scored) else None,
                intervals=int(interval.sum()),
                coverage=float(error.loc[interval].abs().le(radius[interval]).mean()) if interval.any() else None,
                mean_interval_width_s=float(2 * radius[interval].mean()) if interval.any() else None)


def evaluate(model, frame):
    if isinstance(model, SelectedPace):
        weather = has_weather(frame)
        subsets = [
            evaluate(model.component(available, regime), frame.loc[indices])
            for (regime, available), indices in frame.groupby([frame.regulation, weather]).groups.items()
        ]
        return pd.concat(subsets).reindex(frame.index)
    route = route_for_frame(frame)
    point, _ = model.predict(frame, route)
    conditional, possible = model.predict(frame, route, conditional=True)
    actual = frame[["season", "round", "driver_id", "lap_number", "circuit_id", "event_date",
                    "compound_eval", "lap_time_s", "actual_phase"]].copy()
    actual["route"] = route
    actual["weather_available"] = has_weather(frame)
    actual["prediction_s"] = point
    actual["radius_s"] = route.map({key: value["radius"] for key, value in model.intervals.items()})
    tyre_radius = model.intervals.get("tyre", {}).get("radius", np.nan)
    actual["conditional_s"] = np.where(possible & frame.actual_phase.eq("ordinary"), conditional, np.nan)
    actual["conditional_radius_s"] = np.where(actual.conditional_s.notna(), tyre_radius, np.nan)
    return actual


def metrics(rows):
    return describe(rows, rows.prediction_s, rows.radius_s)


def conditional_metrics(rows):
    subset = rows[rows.conditional_s.notna()]
    return {"without_tyre": metrics(subset), "with_tyre": describe(
        subset, subset.conditional_s, subset.conditional_radius_s
    )}


def log_version(directory, model, tag, fit_dates, cal_dates, selection_dates):
    known = max([*fit_dates, *cal_dates, *selection_dates])
    artifact = f"{tag}.joblib"
    joblib.dump(model, directory / artifact, compress=3)
    digest = hashlib.sha256((directory / artifact).read_bytes()).hexdigest()
    return dict(tag=tag, file=artifact, sha256=digest, model=model.name,
                available_from=(known + timedelta(days=EMBARGO_DAYS)).isoformat(),
                fit=[x.isoformat() for x in fit_dates], calibration=[x.isoformat() for x in cal_dates],
                selection=[x.isoformat() for x in selection_dates],
                components={
                    name: dict(model=component.name, regimes=sorted(component.regimes),
                               tyre_support=component.tyre_support,
                               conditions=component.condition_offsets, intervals=component.intervals)
                    for name, component in (("with_weather", model.with_weather),
                                            ("without_weather", model.without_weather), ("new_regime", model.fallback))
                })


def split_until(dates):
    if len(dates) < 2:
        raise ValueError("Für Training und Kalibrierung werden mindestens zwei frühere Rennen benötigt.")
    n_cal = 2 if len(dates) >= 5 else 1
    return dates[:-n_cal], dates[-n_cal:]


def fit_fold(data, dates):
    fit, cal = split_until(dates)
    train = data[data.event_date.isin(fit)]
    calibration = data[data.event_date.isin(cal)]
    models = {}
    for name in CANDIDATES:
        model = LapEstimator(name).fit(train)
        calibrate(model, calibration)
        models[name] = model
    return models, fit, cal


def choose(history):
    def winner(group):
        scores = [row[group] for _, row in history if group in row]
        if len(scores) < 2:
            return "baseline"
        return min(CANDIDATES, key=lambda name: np.mean([mae[name] for mae in scores]))

    return {"without_weather": winner("without_weather"), "with_weather": winner("with_weather")}


def selected(candidates, winners):
    return SelectedPace(**{group: candidates[name] for group, name in winners.items()}, fallback=candidates["baseline"])


def report_tables(out, results, metrics_by_race):
    pd.DataFrame(metrics_by_race).to_csv(out / "backtest_by_race.csv", index=False)
    results.to_csv(out / "holdout_predictions.csv", index=False)
    slices = []
    for group in ("driver_id", "circuit_id", "compound_eval", "actual_phase", "route", "weather_available"):
        for (model, name), rows in results.groupby(["model", group], dropna=False):
            slices.append(dict(model=model, group=group, value=name, **metrics(rows)))
    pd.DataFrame(slices).to_csv(out / "holdout_slices.csv", index=False)


def fit_release(data, out, holdout_year, holdout_rounds, manifest):
    if data.groupby("event_date")[["season", "round"]].nunique().gt(1).any().any():
        raise ValueError("An einem Datum wurden mehrere Rennwochenenden gefunden.")
    dates = sorted(data.event_date.unique())
    dev = [day for day in dates if day.year < holdout_year]
    target = data[data.season.eq(holdout_year)]
    if holdout_rounds:
        if set(holdout_rounds) - set(target["round"]):
            raise ValueError("Für mindestens eine angegebene Holdout-Runde fehlen Rennrunden.")
        target = target[target["round"].isin(holdout_rounds)]
    holdout = sorted(target.event_date.unique())
    if len(dev) < 4 or not holdout:
        raise ValueError("Mindestens vier Rennen vor dem Holdout-Jahr und ein Rennen im Holdout-Jahr benötigt.")
    eligible_dev = [day for day in dev if day + timedelta(days=EMBARGO_DAYS) <= holdout[0]]
    history, snapshots, race_reports = [], [], []
    for day in dev:
        known = [previous for previous in dev if previous + timedelta(days=EMBARGO_DAYS) <= day]
        if len(known) < 2:
            continue
        scores = [item for item in history if item[0] in known]
        winner = choose(scores)
        candidates, fit, cal = fit_fold(data, known)
        snapshots.append(log_version(out, selected(candidates, winner), f"before-{day}", fit, cal,
                                     [item[0] for item in scores]))
        test = data[data.event_date.eq(day)]
        scores_by_weather = {}
        for name, model in candidates.items():
            predictions = evaluate(model, test)
            race_reports.append(dict(date=day, split="development", model=name, **metrics(predictions)))
            for available, rows in predictions.groupby("weather_available"):
                group = "with_weather" if available else "without_weather"
                score = metrics(rows)["mae_s"]
                if score is not None:
                    scores_by_weather.setdefault(group, {})[name] = score
        history.append((day, {group: scores for group, scores in scores_by_weather.items()
                             if set(scores) == set(CANDIDATES)}))
    selection = [item for item in history if item[0] in eligible_dev]
    winner = choose(selection)
    candidates, fit, cal = fit_fold(data, eligible_dev)
    selection_dates = [item[0] for item in selection]
    frozen = selected(candidates, winner)
    snapshots.append(log_version(out, frozen, "frozen-holdout", fit, cal, selection_dates))
    candidates["selected"] = frozen
    comparisons, held = {}, []
    for name, model in candidates.items():
        scored = evaluate(model, data[data.event_date.isin(holdout)]).assign(model=name)
        held.append(scored)
        checks = {}
        for day, rows in scored.groupby("event_date"):
            checks[day.isoformat()] = metrics(rows)
            race_reports.append(dict(date=day, split="holdout", model=name, **checks[day.isoformat()]))
        comparisons[name] = dict(pooled=metrics(scored), races=checks,
                                 race_macro_mae_s=float(np.mean([row["mae_s"] for row in checks.values()])),
                                 tyre_scenario=conditional_metrics(scored))
    report_tables(out, pd.concat(held, ignore_index=True), race_reports)
    # The deployment model can learn from the holdout only after the frozen report.
    # Its family was selected exclusively using development errors.
    available = [day for day in dates if day.year <= holdout_year]
    fit, cal = split_until(available)
    release_candidates = {}
    for name in sorted(set(winner.values()) | {"baseline"}):
        model = LapEstimator(name).fit(data[data.event_date.isin(fit)])
        calibrate(model, data[data.event_date.isin(cal)])
        release_candidates[name] = model
    release = selected(release_candidates, winner)
    snapshots.append(log_version(out, release, "deployment", fit, cal, selection_dates))
    dev_scores = {}
    for group in winner:
        scores = [row[group] for _, row in selection if group in row]
        dev_scores[group] = {name: float(np.mean([row[name] for row in scores]))
                             for name in CANDIDATES} if scores else {}
    manifest.update(champion=winner, inputs=INPUTS, snapshots=snapshots, holdout=comparisons,
                    development_macro_mae_s=dev_scores,
                    races=len(available), rows=int(data.event_date.isin(available).sum()))
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n")


def train(root: Path, holdout_year: int | None, holdout_rounds=()):
    with FileLock(root / ".sync.lock", timeout=0):
        source = RaceData(root)
        data = load_races(source)
    chosen_year = holdout_year if holdout_year is not None else int(data.season.max())
    relevant = {name: path for name, path in source.paths.items()
                if int(name.split("/")[1]) <= chosen_year}
    from f1_strategy.processing import features, outcomes, race_data
    modules = [Path(__file__), *Path(__file__).parent.glob("lap_*.py"),
               *[Path(module.__file__) for module in (features, outcomes, race_data)]]
    code = hashlib.sha256(b"".join(path.read_bytes() for path in sorted(set(modules)))).hexdigest()
    manifest = dict(schema=SCHEMA, implementation_sha256=code, feature_sources=relevant,
                    holdout_year=chosen_year, holdout_rounds=sorted(set(holdout_rounds or ())), sklearn=sklearn.__version__,
                    python=platform.python_version(), numpy=np.__version__, pandas=pd.__version__)
    token = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:16]
    manifest["version"] = token
    base = root / "models" / "lap_time"
    base.mkdir(parents=True, exist_ok=True)
    path = base / token
    with FileLock(base / ".train.lock", timeout=0):
        if not path.exists():
            with TemporaryDirectory(dir=base) as staging, threadpool_limits(limits=2):
                out = Path(staging) / "output"
                out.mkdir()
                fit_release(data, out, chosen_year, holdout_rounds, manifest)
                out.rename(path)
    return path
