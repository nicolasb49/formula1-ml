"""Generate race-lap predictors and isolated labels from an offline replay."""

from collections import defaultdict, deque

import numpy as np
import pandas as pd

from .outcomes import descriptive_laps
from .race_data import EVENT, KEY, circuit_layout, qualifying_best

LAG = pd.Timedelta(seconds=5)
WEATHER_FIELDS = ["air_temperature", "track_temperature", "humidity", "rainfall", "wind_speed"]
TYRE_FIELDS = ["compound", "tyre_age_at_start", "stint_lap"]
LABELS = ["lap_time_s", "lap_delta_vs_previous_s", "same_stint_lap_delta_s", "pit_on_lap"]
FEATURES = [
    "circuit_id", "circuit_layout", "season", "round", "regulation", "driver_id", "team_id", "lap_number",
    "driver_recent_finish_fraction", "driver_recent_starts", "team_recent_finish_fraction",
    "team_recent_starts", "circuit_prior_quali_s", "circuit_prior_visits",
    "last_lap_time_s", "mean_last_3_lap_time_s", "prior_lap_count",
    "prior_position", "prior_position_gain", "crossing_gap_s",
    *WEATHER_FIELDS, "weather_age_s", "last_control_signal", "control_age_s", *TYRE_FIELDS,
]


def lookup_before(rows, events, time_col, columns, *, by=None, max_age=None, delay=LAG):
    """Align UTC events strictly before a conservative decision cutoff."""
    aligned = pd.DataFrame(index=rows.index, columns=[*columns, time_col])
    if events.empty:
        return aligned
    left = rows[["date_start", *([by] if by else [])]].dropna().copy()
    if left.empty:
        return aligned
    left["cutoff"] = left.date_start - delay
    left["_row"] = left.index
    right = events[[time_col, *columns, *([by] if by else [])]].copy()
    right[time_col] = pd.to_datetime(right[time_col], utc=True).astype(left.cutoff.dtype)
    match = pd.merge_asof(left.sort_values("cutoff"), right.dropna(subset=[time_col]).sort_values(time_col),
                          left_on="cutoff", right_on=time_col, by=by, allow_exact_matches=False,
                          tolerance=max_age)
    return match.set_index("_row")[[*columns, time_col]].reindex(rows.index)


def validate_tyre_state(frame):
    """Accept an independent feed of actually available per-lap strategy state."""
    needed = KEY + ["available_at", *TYRE_FIELDS]
    if set(needed) - set(frame):
        raise ValueError("Reifenzustand benötigt: " + ", ".join(needed))
    frame = frame[needed].copy()
    stamps = [pd.Timestamp(value) for value in frame.available_at]
    if any(pd.isna(value) or value.tzinfo is None for value in stamps):
        raise ValueError("available_at benötigt Zeitstempel mit Zeitzone.")
    frame["available_at"] = pd.to_datetime(stamps, utc=True)
    if frame[KEY].isna().any().any() or frame.duplicated(KEY + ["available_at"]).any():
        raise ValueError("Fehlende oder doppelte Schlüssel im Reifenzustand.")
    if (frame.tyre_age_at_start.dropna() < 0).any() or (frame.stint_lap.dropna() < 1).any():
        raise ValueError("Ungültiges Reifenalter oder Stintrundenindex.")
    return frame


def previous_laps(laps, source):
    result = pd.DataFrame(index=laps.index, columns=[
        "last_lap_time_s", "mean_last_3_lap_time_s", "prior_lap_count",
        "prior_position", "prior_position_gain",
    ], dtype=float)
    for _, driver in laps.groupby("driver_id", sort=False):
        observations = driver.loc[driver.lap_duration.gt(0)].copy()
        if source == "openf1":
            observed = observations.date_start + pd.to_timedelta(observations.lap_duration, unit="s")
        else:
            observed = observations.lap_number
        for lap in driver.itertuples():
            if source == "openf1" and pd.isna(lap.date_start):
                continue
            cutoff = lap.date_start - LAG if source == "openf1" else lap.lap_number - 1
            safe = observations.loc[(observed < cutoff) & observations.lap_number.lt(lap.lap_number)]
            result.at[lap.Index, "prior_lap_count"] = len(safe)
            if safe.empty:
                continue
            result.at[lap.Index, "last_lap_time_s"] = safe.lap_duration.iloc[-1]
            result.at[lap.Index, "mean_last_3_lap_time_s"] = safe.lap_duration.tail(3).mean()
            if source == "jolpica":
                result.at[lap.Index, "prior_position"] = safe.position.iloc[-1]
                if len(safe) > 1 and safe.lap_number.iloc[-2] + 1 == safe.lap_number.iloc[-1]:
                    result.at[lap.Index, "prior_position_gain"] = safe.position.iloc[-2] - safe.position.iloc[-1]
    return result


def event_history(data):
    """Prior same-regulation events only, with at least two UTC dates of embargo."""
    q = data.qualifying.copy()
    q["best_s"] = qualifying_best(q)
    q_best = q.groupby(EVENT).best_s.min().to_dict()
    results = {key: race for key, race in data.results.groupby(EVENT)}
    drivers = defaultdict(lambda: deque(maxlen=5))
    teams = defaultdict(lambda: deque(maxlen=5))
    circuits = defaultdict(lambda: deque(maxlen=5))
    pending = deque()
    for event in data.calendar.sort_values(["date", *EVENT]).itertuples(index=False):
        key = event.season, event.round
        while pending and pending[0].date + pd.Timedelta(days=2) < event.date:
            prior = pending.popleft()
            prior_key = prior.season, prior.round
            if pd.notna(time := q_best.get(prior_key)):
                layout = circuit_layout(prior.circuit_id, prior.season)
                circuits[prior.regulation, layout].append(time)
            rows = results.get(prior_key)
            if rows is not None and len(rows) > 1:
                relative = rows.assign(fraction=(rows.position - 1) / (len(rows) - 1))
                for row in relative.itertuples():
                    drivers[prior.regulation, row.driver_id].append(row.fraction)
                for team, fraction in relative.groupby("team_id").fraction.mean().items():
                    teams[prior.regulation, team].append(fraction)
        yield key, event, drivers, teams, circuits
        pending.append(event)


def _mean(values):
    return float(np.mean(values)) if values else np.nan



def crossing_gap(laps, delay=LAG):
    starts = laps[["lap_number", "date_start"]].rename(columns={"date_start": "crossing"})
    crossing = lookup_before(laps, starts, "crossing", [], by="lap_number", delay=delay,
                             max_age=pd.Timedelta(seconds=10) - delay)
    if crossing.crossing.notna().any():
        return (laps.date_start - crossing.crossing).dt.total_seconds()
    return pd.Series(np.nan, index=laps.index)

def race_features(race, event, drivers, teams, circuits, tyre_state):
    laps = race.laps
    x = laps[KEY + ["team_id", "date_start"]].copy()
    x["circuit_id"], x["regulation"] = event.circuit_id, event.regulation
    for name, field, history in (("driver", "driver_id", drivers), ("team", "team_id", teams)):
        series = x[field].map(lambda identity: list(history.get((event.regulation, identity), ())))
        x[f"{name}_recent_finish_fraction"] = series.map(_mean)
        x[f"{name}_recent_starts"] = series.map(len)
    x["circuit_layout"] = circuit_layout(event.circuit_id, int(x.season.iloc[0]))
    prior = circuits.get((event.regulation, x.circuit_layout.iloc[0]), ())
    x["circuit_prior_quali_s"] = float(np.median(prior)) if prior else np.nan
    x["circuit_prior_visits"] = len(prior)
    x = x.join(previous_laps(laps, race.source))
    if race.source == "openf1":
        weather = lookup_before(laps, race.read("weather"), "date", WEATHER_FIELDS,
                                max_age=pd.Timedelta(minutes=5) - LAG)
        x[WEATHER_FIELDS] = weather[WEATHER_FIELDS].apply(pd.to_numeric)
        if weather.date.notna().any():
            x["weather_age_s"] = (x.date_start - weather.date).dt.total_seconds()
        control = race.read("race_control")
        if not control.empty:
            control = lookup_before(laps, control.dropna(subset=["signal"]), "date", ["signal"])
            x["last_control_signal"] = control.signal
            if control.date.notna().any():
                x["control_age_s"] = (x.date_start - control.date).dt.total_seconds()
        x["crossing_gap_s"] = crossing_gap(laps)
        if tyre_state is not None:
            states = x[KEY + ["date_start"]].merge(tyre_state, on=KEY)
            states = states[states.available_at < states.date_start].sort_values("available_at")
            x = x.join(states.drop_duplicates(KEY, keep="last").set_index(KEY)[TYRE_FIELDS], on=KEY)
    return x.reindex(columns=[*FEATURES, "date_start"])


def race_labels(race):
    laps = race.laps
    labels = laps[KEY].copy()
    labels["lap_time_s"] = laps.lap_duration.where(laps.lap_duration.gt(0))
    previous_lap = laps.groupby("driver_id").lap_number.shift()
    previous_time = labels.groupby("driver_id").lap_time_s.shift()
    labels["lap_delta_vs_previous_s"] = (labels.lap_time_s - previous_time).where(
        laps.lap_number.eq(previous_lap + 1)
    )
    retrospective = descriptive_laps(race)
    group = retrospective.groupby("driver_id")
    same_stint = retrospective.stint_number.eq(group.stint_number.shift()).fillna(False)
    eligible = retrospective.clean_candidate & group.clean_candidate.shift(fill_value=False)
    labels["same_stint_lap_delta_s"] = labels.lap_delta_vs_previous_s.where(same_stint & eligible)
    pits = race.pits()
    labels["pit_on_lap"] = pd.Series(pd.NA, index=laps.index, dtype="boolean")
    if not pits.empty:
        driver = "driver_number" if "driver_number" in pits else "driver_id"
        if driver in laps:
            observed = pd.MultiIndex.from_frame(laps[[driver, "lap_number"]]).isin(
                pd.MultiIndex.from_frame(pits[[driver, "lap_number"]])
            )
            labels["pit_on_lap"] = pd.Series(observed, index=laps.index, dtype="boolean")
            if driver == "driver_id":
                labels.loc[laps.driver_id.str.startswith("unmapped:"), "pit_on_lap"] = pd.NA
    return labels[KEY + LABELS]


def build_features(data, tyre_state=None):
    if tyre_state is not None:
        tyre_state = validate_tyre_state(tyre_state)
    for (season, number), event, drivers, teams, circuits in event_history(data):
        race = data.race(season, number)
        if not race.laps.empty:
            yield race_features(race, event, drivers, teams, circuits, tyre_state), race_labels(race)
