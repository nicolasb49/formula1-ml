"""Build model inputs and retrospective evaluation annotations from whole races."""

import numpy as np
import pandas as pd

from f1_strategy.processing.features import LAG, event_history, race_features
from f1_strategy.processing.outcomes import descriptive_laps
from f1_strategy.processing.race_data import KEY

CATEGORIES = ["driver_id", "team_id", "circuit_layout", "regulation"]
NUMBERS = ["lap_number", "driver_recent_finish_fraction", "team_recent_finish_fraction",
           "circuit_prior_quali_s", "last_lap_time_s", "mean_last_3_lap_time_s",
           "air_temperature", "track_temperature", "humidity", "rainfall", "wind_speed"]
INPUTS = CATEGORIES + NUMBERS
COMPOUNDS = ("SOFT", "MEDIUM", "HARD", "INTERMEDIATE", "WET")


def track_transitions(messages):
    """Use only dated control announcements. End announcements leave status unknown."""
    if messages.empty:
        return pd.Series(dtype=str, index=pd.DatetimeIndex([], tz="UTC"))
    mapping = {"sc_deployed": "sc", "vsc_deployed": "vsc", "red_flag": "suspended",
               "suspended": "suspended", "resumed": "green",
               "sc_in_this_lap": "unknown", "vsc_ending": "unknown"}
    status = messages.signal.map(mapping)
    started = messages.message.isin(["SESSION STARTED", "SESSION RESUMED", "DRS ENABLED"])
    green = messages.flag.eq("GREEN") & messages.scope.eq("Track") & ~messages.message.str.contains(
        "PIT EXIT", na=False
    )
    status = status.mask(started | green, "green")
    timeline = pd.Series(status.to_numpy(), index=pd.to_datetime(messages.date, utc=True)).dropna().sort_index()
    return timeline.loc[timeline.ne(timeline.shift())]


def session_status(starts, ends, transitions):
    """Separate what was known at prediction from observed changes during a lap."""
    known, observed = [], []
    for start, end in zip(starts, ends):
        if pd.isna(start) or transitions.empty:
            known.append("unknown")
            observed.append("unknown")
            continue
        index = transitions.index
        before = index.searchsorted(start - LAG, side="left")
        at_start = index.searchsorted(start, side="right")
        state = transitions.iloc[at_start - 1] if at_start else "unknown"
        known.append(transitions.iloc[before - 1] if before else "unknown")
        if pd.notna(end) and index.searchsorted(end, side="left") > at_start:
            state = "transition"
        observed.append(state)
    return known, observed


def stint_annotations(race):
    """Archived labels of the fitted tyre set. Never used to reconstruct replay state.

    Only recorded stint starts are used, so length/end cannot inform a covariate.
    """
    stints = race.read("stints")
    annotations = pd.DataFrame(index=race.laps.index, columns=["compound_eval", "age_eval"])
    if stints.empty or race.source != "openf1":
        return annotations
    for driver, laps in race.laps.groupby("driver_number"):
        starts = stints.loc[stints.driver_number.eq(driver)].sort_values("lap_start")
        # A conflicting start has no identifiable compound.
        for start, group in starts.groupby("lap_start"):
            selected = laps.loc[laps.lap_number.ge(start)]
            if len(group) != 1:
                annotations.loc[selected.index, :] = None
                continue
            row = group.iloc[0]
            annotations.loc[selected.index, "compound_eval"] = row.compound
            annotations.loc[selected.index, "age_eval"] = row.tyre_age_at_start + selected.lap_number - start
    return annotations


def pit_phases(race):
    laps = race.laps
    phases = pd.Series("none", index=laps.index)
    pits = race.pits()
    if not pits.empty:
        driver = "driver_number" if "driver_number" in pits else "driver_id"
        keys = pd.MultiIndex.from_frame(laps[[driver, "lap_number"]])
        reported = pd.MultiIndex.from_frame(pits[[driver, "lap_number"]])
        following = pd.MultiIndex.from_frame(pits.assign(lap_number=pits.lap_number + 1)[[driver, "lap_number"]])
        phases[keys.isin(following)] = "pit_out"
        phases[keys.isin(reported)] = "pit_in"
    if "is_pit_out_lap" in laps:
        phases.loc[laps.is_pit_out_lap.eq(True) & phases.eq("none")] = "pit_out"
    return phases


def load_races(data):
    batches = []
    for (year, number), event, drivers, teams, circuits in event_history(data):
        race = data.race(year, number)
        if race.laps.empty:
            continue
        x = race_features(race, event, drivers, teams, circuits, tyre_state=None)
        x = x[list(dict.fromkeys([*KEY, *INPUTS, "date_start"]))].join(stint_annotations(race))
        laps = descriptive_laps(race)
        x["lap_time_s"] = laps.lap_duration.where(laps.lap_duration.gt(0))
        end = x.date_start + pd.to_timedelta(x.lap_time_s, unit="s")
        x["status_at_start"], x["status_realized"] = session_status(
            x.date_start, end, track_transitions(race.read("race_control"))
        )
        x["pit_phase_realized"] = pit_phases(race)
        phase = x.status_realized.replace({"green": "ordinary", "unknown": "ordinary"})
        ordinary = phase.eq("ordinary")
        phase.loc[ordinary & x.lap_number.eq(1)] = "opening"
        phase.loc[ordinary & x.pit_phase_realized.ne("none")] = x.pit_phase_realized
        phase.loc[phase.eq("ordinary") & ~laps.clean_candidate] = "unusual"
        phase.loc[~ordinary & x.pit_phase_realized.ne("none")] = "mixed"
        x["actual_phase"] = phase
        x["event_date"] = event.date.date()
        x["circuit_id"] = event.circuit_id
        for field in NUMBERS + ["age_eval"]:
            x[field] = pd.to_numeric(x[field], errors="coerce").astype(float)
        batches.append(x)
    if not batches:
        raise ValueError("Keine Rennrunden im lokalen Datenbestand.")
    return pd.concat(batches, ignore_index=True)
