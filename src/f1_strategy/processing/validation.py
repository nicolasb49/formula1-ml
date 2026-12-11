"""Validate small tabular partitions before publishing them."""

import pandas as pd


def unique_observations(frame: pd.DataFrame, keys, required=()) -> pd.DataFrame:
    missing = set([*keys, *required]) - set(frame.columns)
    if missing:
        raise ValueError(f"Fehlende Spalten: {sorted(missing)}")
    if frame[keys].isna().any().any() or frame[keys].isin([""]).any().any():
        raise ValueError(f"Unvollständiger Schlüssel: {keys}")
    frame = frame.drop_duplicates()
    if frame.duplicated(keys).any():
        raise ValueError(f"Widersprüchliche Zeilen für Schlüssel {keys}")
    return frame


def race_control_signal(row):
    """Classify explicit announcements. End announcements are not end timestamps."""
    message = str(row["message"]).upper()
    known = {
        "SAFETY CAR DEPLOYED": "sc_deployed",
        "SAFETY CAR IN THIS LAP": "sc_in_this_lap",
        "VIRTUAL SAFETY CAR DEPLOYED": "vsc_deployed",
        "VSC DEPLOYED": "vsc_deployed",
        "VIRTUAL SAFETY CAR ENDING": "vsc_ending",
        "VSC ENDING": "vsc_ending",
    }
    if row["flag"] == "RED" and row["scope"] == "Track":
        return "red_flag"
    if message.startswith("SESSION SUSPENDED"):
        return "suspended"
    if message.startswith("SESSION RESUMED"):
        return "resumed"
    return known.get(message)
