"""Retrospective lap context for labels and descriptive analysis."""

import numpy as np
import pandas as pd


def archived_tyres(race):
    """Retrospective lap context for EDA and targets, never for predictors."""
    laps = race.laps
    out = pd.DataFrame(index=laps.index)
    out["compound"] = pd.Series(pd.NA, index=laps.index, dtype="string")
    for field in ("stint_number", "tyre_age", "stint_lap"):
        out[field] = np.nan
    data = race.read("stints")
    if data.empty or race.source != "openf1":
        return out
    assigned = pd.Series(False, index=laps.index)
    for driver, stints in data.groupby("driver_number"):
        for stint in stints.itertuples():
            mask = laps.driver_number.eq(driver) & laps.lap_number.between(stint.lap_start, stint.lap_end)
            overlap = mask & assigned
            assigned |= mask
            lap_offset = laps.loc[mask, "lap_number"] - stint.lap_start
            out.loc[mask, "compound"] = stint.compound
            out.loc[mask, "stint_number"] = stint.stint_number
            out.loc[mask, "tyre_age"] = stint.tyre_age_at_start + lap_offset
            out.loc[mask, "stint_lap"] = lap_offset + 1
            out.loc[overlap, :] = pd.NA
    return out


def descriptive_laps(race):
    laps = race.laps.join(archived_tyres(race))
    pit = race.pits()
    in_or_out = pd.Series(False, index=laps.index)
    if not pit.empty:
        driver = "driver_number" if "driver_number" in pit else "driver_id"
        if driver in laps:
            next_lap = pit.assign(lap_number=pit.lap_number + 1)
            keys = pd.MultiIndex.from_frame(pd.concat([pit, next_lap])[[driver, "lap_number"]])
            in_or_out |= pd.MultiIndex.from_frame(laps[[driver, "lap_number"]]).isin(keys)
    if "is_pit_out_lap" in laps:
        in_or_out |= laps.is_pit_out_lap.eq(True)
    laps["clean_candidate"] = laps.lap_number.gt(1) & ~in_or_out & laps.lap_duration.gt(0)
    # Retrospective outlier screen for descriptive plots and the wear label.
    # A slow lap can survive this screen. It is not a verified green-flag lap.
    best = laps.lap_duration.where(laps.clean_candidate).groupby(laps.driver_id).transform("median")
    laps["clean_candidate"] &= laps.lap_duration.le(1.12 * best)
    return laps
