"""Whole-race training, interval calibration and holdout for dry tyre stints."""

import hashlib
import json
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
import scipy
from filelock import FileLock
from scipy.optimize import lsq_linear

from f1_strategy.processing import features, outcomes, race_data
from . import lap_data, tyre_wear
from .lap_estimator import error_radius
from .lap_training import EMBARGO_DAYS
from .tyre_wear import COMPOUNDS, HORIZONS, SCHEMA, age_basis, components

FAMILIES = ("linear", "piecewise")
KEY = race_data.KEY
DRIVER_RACE = ["event_date", "driver_id"]


def dry_laps(data):
    """Reuse point-in-time lap features, attaching stint membership for offline masks and labels."""
    laps = lap_data.load_races(data)
    memberships = []
    for season, number in laps.groupby(["season", "round"]).groups:
        race = data.race(season, number)
        if race.source != "openf1":
            continue
        stint = outcomes.archived_tyres(race)
        members = race.laps[KEY].join(stint)
        memberships.append(members)
    if not memberships:
        raise ValueError("Keine Rennstints im lokalen Bestand vorhanden.")
    laps = laps.merge(pd.concat(memberships, ignore_index=True), on=KEY, how="left", validate="one_to_one")
    laps["eligible"] = (
        laps.actual_phase.eq("ordinary") & laps.status_at_start.isin(["green", "unknown"])
        & laps.rainfall.eq(0) & np.isfinite(laps.track_temperature)
        & laps.compound.isin(COMPOUNDS) & laps.tyre_age.ge(2)
        & laps.stint_lap.ge(3) & laps.lap_time_s.gt(0) & np.isfinite(laps.lap_time_s)
    )
    return laps


def same_stint_pairs(laps):
    """Predict under a stay-out plan, scoring only observed uninterrupted dry runs."""
    columns = [*KEY, "event_date", "circuit_id", "regulation", "compound", "tyre_age",
               "stint_number", "lap_time_s"]
    usable = laps.loc[laps.eligible, columns].sort_values([*DRIVER_RACE, "lap_number"]).copy()
    group = usable.groupby(DRIVER_RACE)
    gap = group.lap_number.diff().ne(1)
    switched = usable.stint_number.ne(group.stint_number.shift())
    usable["run"] = (gap | switched).cumsum()
    # Grouping by contiguous runs also rejects forecasts crossing an unobserved neutralisation or pit lap.
    batches = []
    for horizon in HORIZONS:
        tail = usable.groupby("run")[["lap_time_s", "lap_number", "tyre_age"]].shift(-horizon)
        matching = tail.lap_number.eq(usable.lap_number + horizon) & tail.tyre_age.eq(usable.tyre_age + horizon)
        out = usable.loc[matching, columns].copy()
        out["horizon"] = horizon
        out["target_delta_s"] = tail.loc[matching, "lap_time_s"] - out.lap_time_s
        batches.append(out)
    return pd.concat(batches, ignore_index=True)


def robust_fit(design, target, weights, lower, upper):
    """Huber IRLS with a ridge penalty and sign constraints."""
    robust = np.ones(len(target))
    ridge = np.eye(design.shape[1]) * np.sqrt(12)
    for _ in range(10):
        w = np.sqrt(robust * weights)
        result = lsq_linear(np.vstack((design * w[:, None], ridge)),
                            np.r_[target * w, np.zeros(design.shape[1])],
                            bounds=(lower, upper))
        if not result.success:
            raise ValueError("Reifenmodell konvergierte nicht.")
        error = np.abs(target - design @ result.x)
        robust = 1.25 / np.maximum(error, 1.25)
    return result.x


def fit(laps, family):
    clean = laps.loc[laps.eligible].copy()
    # Staggered stops separate race lap from tyre age. Discard driver-races
    # without an observed age reset from the joint fit.
    group = clean.groupby(DRIVER_RACE)
    clean = clean.loc[group.stint_number.transform("nunique").ge(2)].copy()
    coverage = clean.groupby("compound").agg(n=("tyre_age", "size"), races=("event_date", "nunique"),
                                             low=("tyre_age", "min"), high=("tyre_age", "max"))
    coverage = coverage.loc[coverage.index.isin(COMPOUNDS) & coverage.n.ge(40) & coverage.races.ge(2)]
    if not len(coverage):
        raise ValueError("Zu wenige trockene Mehrstint-Verläufe zur Trennung von Reifenalter und Rennfortschritt.")
    clean = clean.loc[clean.compound.isin(coverage.index)]
    control = pd.DataFrame({
        "race_progress": clean.lap_number / 10,
        "track_temperature": clean.track_temperature / 10,
    }, index=clean.index)
    levels = pd.get_dummies(clean.compound, dtype=float)
    control = control.join(levels.drop(columns=levels.columns[-1]))
    basis = age_basis(clean.tyre_age, family)
    if family == "linear":
        wear = basis
    else:
        wear = np.column_stack([basis * clean.compound.eq(compound).to_numpy()[:, None]
                                for compound in coverage.index])
    design = control.join(pd.DataFrame(wear, index=clean.index).add_prefix("wear_"))
    groups = [clean[field] for field in DRIVER_RACE]
    design -= design.groupby(groups).transform("mean")
    target = clean.lap_time_s - clean.lap_time_s.groupby(groups).transform("mean")
    size = clean.groupby(DRIVER_RACE).lap_number.transform("size")
    weights = size.mean() / size.to_numpy()
    lower = np.r_[np.full(len(control.columns), -np.inf), np.zeros(wear.shape[1])]
    upper = np.full(design.shape[1], np.inf)
    upper[0] = 0  # declining fuel load is modelled as a non-increasing pace penalty
    coef = robust_fit(design.to_numpy(), target.to_numpy(), weights, lower, upper)
    # Identical design without tyre age is the progression-only comparator.
    fuel_only = robust_fit(design[control.columns].to_numpy(), target.to_numpy(),
                           weights, lower[:len(control.columns)], upper[:len(control.columns)])
    rates = coef[len(control.columns):]
    curves = {compound: (rates.tolist() if family == "linear" else rates[i*3:(i+1)*3].tolist())
              for i, compound in enumerate(coverage.index)}
    within_age = clean.tyre_age - clean.tyre_age.groupby(groups).transform("mean")
    return dict(family=family, fuel_per_lap_s=float(coef[0] / 10), fuel_only_per_lap_s=float(fuel_only[0] / 10),
                curves=curves, support={key: [float(row.low), float(row.high)] for key, row in coverage.iterrows()},
                training_laps=len(clean), driver_races=int(clean.groupby(DRIVER_RACE).ngroups),
                training_races=int(clean.event_date.nunique()),
                within_driver_race_age_progress_correlation=float(within_age.corr(design.race_progress)))


def predict_pairs(model, pairs):
    rows = pairs.copy()
    rows["wear_delta_s"] = np.nan
    rows["fuel_proxy_delta_s"] = np.nan
    for (compound, horizon), group in rows.groupby(["compound", "horizon"]):
        if compound not in model["support"]:
            continue
        low, high = model["support"][compound]
        supported = group.tyre_age.ge(low) & (group.tyre_age + horizon).le(high)
        ages = group.loc[supported, "tyre_age"]
        if ages.empty:
            continue
        fuel, wear = components(model, [compound] * len(ages), ages, horizon)
        rows.loc[ages.index, "wear_delta_s"] = wear
        rows.loc[ages.index, "fuel_proxy_delta_s"] = fuel
    rows["estimate_delta_s"] = rows.wear_delta_s + rows.fuel_proxy_delta_s
    rows["no_change_s"] = rows.estimate_delta_s * 0
    rows["fuel_only_s"] = rows.no_change_s + rows.horizon * model["fuel_only_per_lap_s"]
    return rows


def summary(rows, field):
    errors = rows[field] - rows.target_delta_s
    measure = errors.dropna()
    covered = rows.radius_s.notna() & errors.notna() if field == "estimate_delta_s" and "radius_s" in rows else None
    return dict(pairs=len(rows), scored=len(measure), mae_s=float(measure.abs().mean()) if len(measure) else None,
                rmse_s=float(np.sqrt(measure.pow(2).mean())) if len(measure) else None,
                bias_s=float(measure.mean()) if len(measure) else None,
                coverage=float(errors[covered].abs().le(rows.radius_s[covered]).mean())
                if covered is not None and covered.any() else None)


def evaluate(laps, holdout_year, out, manifest):
    pairs = same_stint_pairs(laps)
    eligible_dates = sorted(laps.loc[laps.eligible, "event_date"].unique())
    held = sorted(laps.loc[laps.season.eq(holdout_year), "event_date"].unique())
    prior = [day for day in eligible_dates if held and day + timedelta(days=EMBARGO_DAYS) <= held[0]
             and day.year < holdout_year]
    if len(prior) < 7 or not held:
        raise ValueError("Mindestens sieben frühere Trockenrennen und ein Testjahr mit Runden werden benötigt.")
    selection, calibration = prior[-4:-2], prior[-2:]
    leaderboard = []
    agreed_rows = []
    for day in selection:
        previous = [d for d in prior if d + timedelta(days=EMBARGO_DAYS) <= day]
        candidates = [fit(laps[laps.event_date.isin(previous)], family) for family in FAMILIES]
        predictions = [predict_pairs(model, pairs[pairs.event_date.eq(day)]) for model in candidates]
        matched = predictions[0].estimate_delta_s.notna() & predictions[1].estimate_delta_s.notna()
        for family, frame in zip(FAMILIES, predictions):
            stats = summary(frame.loc[matched], "estimate_delta_s")
            leaderboard.append(dict(race=day.isoformat(), family=family, **stats))
            if stats["scored"]:
                agreed_rows.append((family, stats["mae_s"]))
    if not agreed_rows:
        raise ValueError("Keine vergleichbaren Stintpaare in den Entwicklungsrennen.")
    ranking = pd.DataFrame(agreed_rows, columns=["family", "mae_s"]).groupby("family").mae_s.mean()
    family = min(FAMILIES, key=lambda value: ranking.get(value, np.inf))
    fitted = prior[:-2]
    selected = fit(laps[laps.event_date.isin(fitted)], family)
    cal = predict_pairs(selected, pairs[pairs.event_date.isin(calibration)])
    intervals = {}
    for horizon, rows in cal.groupby("horizon"):
        if (radius := error_radius((rows.target_delta_s - rows.estimate_delta_s).dropna())) is not None:
            intervals[str(horizon)] = dict(radius_s=radius, races=int(rows.loc[rows.estimate_delta_s.notna(),
                                                                             "event_date"].nunique()))
    test = predict_pairs(selected, pairs[pairs.event_date.isin(held)])
    if not test.estimate_delta_s.notna().any():
        raise ValueError("Keine auswertbaren Stintpaare im Testjahr in der trainierten Abdeckung.")
    test["radius_s"] = test.horizon.astype(str).map({key: value["radius_s"] for key, value in intervals.items()})
    splits = []
    for group in ("event_date", "compound", "circuit_id", "horizon"):
        for value, rows in test.groupby(group):
            for field in ("estimate_delta_s", "no_change_s", "fuel_only_s"):
                splits.append(dict(group=group, value=str(value), model=field, **summary(rows, field)))
    race_coverage = (laps[laps.event_date.isin(held)].groupby("event_date")
                     .agg(rows=("lap_number", "size"), eligible=("eligible", "sum")))
    race_coverage["pairs"] = test.groupby("event_date").size().reindex(race_coverage.index, fill_value=0)
    race_coverage["scored"] = (test.groupby("event_date").estimate_delta_s.count()
                               .reindex(race_coverage.index, fill_value=0))
    race_coverage.to_csv(out / "holdout_coverage.csv")
    test.to_csv(out / "holdout_predictions.csv", index=False)
    pd.DataFrame(splits).to_csv(out / "holdout_slices.csv", index=False)
    pd.DataFrame(leaderboard).to_csv(out / "development.csv", index=False)
    sensitivity = []
    for excluded in fitted:
        remaining = laps[laps.event_date.isin(fitted) & laps.event_date.ne(excluded)]
        model = fit(remaining, family)
        sensitivity.append(dict(excluded=excluded.isoformat(), fuel_per_lap_s=model["fuel_per_lap_s"],
                                **{f"{compound.lower()}_s_per_lap_at_age_10": rates[0] / 10
                                   for compound, rates in model["curves"].items()}))
    sensitivity = pd.DataFrame(sensitivity)
    sensitivity.to_csv(out / "leave_one_race_out.csv", index=False)
    result = {field: summary(test, field) for field in ("estimate_delta_s", "no_change_s", "fuel_only_s")}
    manifest.update(model=selected, intervals=intervals,
                    available_from=(max(prior) + timedelta(days=EMBARGO_DAYS)).isoformat(),
                    regulations=sorted(laps.loc[laps.event_date.isin(fitted) & laps.eligible, "regulation"].unique()),
                    fitting_dates=[day.isoformat() for day in fitted], selection_dates=[day.isoformat() for day in selection],
                    calibration_dates=[day.isoformat() for day in calibration], holdout_dates=[day.isoformat() for day in held],
                    selection_mae_s=ranking.to_dict(), holdout=result,
                    fuel_leave_one_race_out_s_per_lap=[float(sensitivity.fuel_per_lap_s.min()),
                                                       float(sensitivity.fuel_per_lap_s.max())])
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n")


def train(root: Path, holdout_year=None):
    with FileLock(root / ".sync.lock", timeout=0):
        data = race_data.RaceData(root)
        laps = dry_laps(data)
    year = holdout_year if holdout_year is not None else int(laps.season.max())
    modules = [Path(__file__), *[Path(module.__file__) for module in
                                (tyre_wear, lap_data, features, outcomes, race_data)]]
    code = hashlib.sha256(b"".join(module.read_bytes() for module in modules)).hexdigest()
    manifest = dict(schema=SCHEMA, implementation_sha256=code, numpy=np.__version__, scipy=scipy.__version__,
                    pandas=pd.__version__, inputs=data.paths, holdout_year=year)
    token = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:16]
    manifest["version"] = token
    base = root / "models" / "tyre_wear"
    base.mkdir(parents=True, exist_ok=True)
    release = base / token
    with FileLock(base / ".train.lock", timeout=0):
        if not release.exists():
            with TemporaryDirectory(dir=base) as staging:
                out = Path(staging) / "output"
                out.mkdir()
                evaluate(laps, year, out, manifest)
                out.rename(release)
    return release
