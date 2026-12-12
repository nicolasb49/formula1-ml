"""Indexed UTC measurements and track geometry derived from a measured lap."""

import numpy as np
import pandas as pd

MS = 1000


def millis(value):
    return int(pd.Timestamp(value).value // 1_000_000)


def utc_from_ms(value):
    return pd.Timestamp(value, unit="ms", tz="UTC").to_pydatetime()


def value_or_none(value):
    if pd.isna(value):
        return None
    if isinstance(value, np.generic):
        return value.item()
    return value


class Timeline:
    """Retain the source timestamps and align with binary search."""

    def __init__(self, rows=None, time_column="date"):
        if rows is None or rows.empty:
            self.data = pd.DataFrame()
            self.times = np.empty(0, dtype=np.int64)
            return
        self.data = rows.dropna(subset=[time_column]).sort_values(time_column, kind="stable").reset_index(drop=True)
        self.times = pd.to_datetime(self.data[time_column], utc=True).dt.as_unit("ms").astype("int64").to_numpy()

    def last(self, timestamp, *, max_age=None, strictly=False):
        index = int(np.searchsorted(self.times, timestamp, side="left" if strictly else "right")) - 1
        if index < 0 or max_age is not None and timestamp - self.times[index] > max_age:
            return None
        return int(self.times[index]), self.data.iloc[index]

    def range(self, first, last, *, bracket=False):
        lo = int(np.searchsorted(self.times, first, side="left"))
        hi = int(np.searchsorted(self.times, last, side="right"))
        if bracket:
            lo, hi = max(0, lo - 1), min(len(self.times), hi + 1)
        return self.times[lo:hi], self.data.iloc[lo:hi]


def location(rows):
    if rows.empty:
        return Timeline()
    xy = rows[["x", "y"]].apply(pd.to_numeric, errors="coerce")
    valid = np.isfinite(xy).all(axis=1) & xy.ne(0).any(axis=1)
    return Timeline(rows.loc[valid, ["date"]].join(xy.loc[valid]))


def track_from_lap(laps, locations):
    """Choose one complete, non-outlap trace and resample by travelled distance."""
    candidates = laps.loc[laps.lap_duration.gt(0) & laps.date_start.notna()]
    candidates = candidates.loc[~candidates.is_pit_out_lap.eq(True)]
    for lap in candidates.sort_values("lap_duration").itertuples():
        stream = locations.get(int(lap.driver_number))
        if stream is None:
            continue
        first = millis(lap.date_start)
        last = first + round(lap.lap_duration * MS)
        times, rows = stream.range(first, last)
        if len(times) < 70 or times[0] - first > 1800 or last - times[-1] > 1800 or np.diff(times).max() > 2000:
            continue
        xy = rows[["x", "y"]].to_numpy(dtype=float)
        steps = np.linalg.norm(np.diff(xy, axis=0), axis=1)
        nonzero = steps > 0
        distance = steps.sum()
        if distance <= 0 or np.linalg.norm(xy[-1] - xy[0]) > distance * .035:
            continue
        if steps.max() > distance * .06:
            continue
        xy = np.vstack((xy[0], xy[1:][nonzero]))
        progress = np.r_[0, steps[nonzero].cumsum()]
        samples = np.linspace(0, distance, 361)
        outline = np.column_stack([np.interp(samples, progress, xy[:, axis]) for axis in (0, 1)])
        return {"points": outline.round(1).tolist(), "driver_number": int(lap.driver_number),
                "lap_number": int(lap.lap_number)}
    raise ValueError("Keine geschlossene Streckenspur. Zuerst mehr Positionsdaten mit fetch-replay laden.")
