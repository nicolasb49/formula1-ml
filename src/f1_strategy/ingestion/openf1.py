"""Public OpenF1 sessions and historical measurements (since 2023)."""

import pandas as pd
import requests

from f1_strategy.processing.validation import race_control_signal

BASE = "https://api.openf1.org/v1"
KEYS = {
    "laps": ["driver_number", "lap_number"],
    "stints": ["driver_number", "stint_number"],
    "pit": ["driver_number", "date"],
    "weather": ["date"],
    "race_control": ["date", "message"],
    "car_data": ["driver_number", "date"],
    "drivers": ["driver_number"],
    "location": ["driver_number", "date"],
    "position": ["driver_number", "date"],
    "intervals": ["driver_number", "date"],
}
FIELDS = {
    "laps": ["driver_number", "lap_number", "date_start", "lap_duration",
             "duration_sector_1", "duration_sector_2", "duration_sector_3", "is_pit_out_lap"],
    "stints": ["driver_number", "stint_number", "lap_start", "lap_end", "compound", "tyre_age_at_start"],
    "pit": ["driver_number", "date", "lap_number", "pit_duration", "lane_duration", "stop_duration"],
    "weather": ["date", "air_temperature", "track_temperature", "humidity", "pressure",
                "rainfall", "wind_direction", "wind_speed"],
    "race_control": ["date", "message", "category", "flag", "scope", "sector", "driver_number", "lap_number"],
    "car_data": ["driver_number", "date", "speed", "rpm", "n_gear", "throttle", "brake", "drs"],
    "drivers": ["driver_number", "full_name", "team_name", "name_acronym", "team_colour"],
    "location": ["driver_number", "date", "x", "y", "z"],
    "position": ["driver_number", "date", "position"],
    "intervals": ["driver_number", "date", "gap_to_leader", "interval"],
}


def records(api, endpoint, **params):
    try:
        data = api.get(f"{BASE}/{endpoint}", **params)
    except requests.HTTPError as exc:
        response = exc.response
        if response is not None and response.status_code == 404:
            if response.json().get("detail") == "No results found.":
                return pd.DataFrame()
        raise
    if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
        raise ValueError(f"Unerwartete OpenF1-Antwort für {endpoint}")
    frame = pd.DataFrame(data)
    for field, value in params.items():
        if not frame.empty and not frame[field].eq(value).all():
            raise ValueError(f"OpenF1 lieferte abweichenden Filter {field}")
    return frame


def sessions(api, year):
    frame = records(api, "sessions", year=year)
    if frame.empty:
        return frame
    frame = frame[frame.session_name.isin(["Race", "Qualifying"])]
    columns = ["session_key", "meeting_key", "session_name", "date_start", "date_end",
               "circuit_short_name", "country_name"]
    if "is_cancelled" in frame:
        columns.append("is_cancelled")
    return frame[columns]


def measurements(api, dataset, session_key, driver=None):
    params = {"session_key": int(session_key)}
    if driver is not None:
        params["driver_number"] = int(driver)
    frame = records(api, dataset, **params)
    if frame.empty:
        return frame
    fields = FIELDS[dataset]
    # Optional channels differ by year. Keep their missing values nullable.
    payload = set(fields) - set(KEYS[dataset])
    if not set(KEYS[dataset]) <= set(frame) or not payload.intersection(frame):
        raise ValueError(f"Unvollständiges OpenF1-Schema für {dataset}")
    frame = frame.reindex(columns=["session_key", "meeting_key", *fields])
    if dataset == "intervals":
        # OpenF1 mixes numeric seconds and text such as +1 LAP in these fields.
        frame[["gap_to_leader", "interval"]] = frame[["gap_to_leader", "interval"]].astype("string")
    if dataset == "race_control":
        frame["signal"] = frame.apply(race_control_signal, axis=1)
    for field in ("date", "date_start"):
        if field in frame:
            frame[field] = pd.to_datetime(frame[field], utc=True, format="mixed")
    if dataset == "stints":
        invalid = frame.lap_end < frame.lap_start
        if invalid.any():
            detail = frame.loc[invalid, ["driver_number", "stint_number", "lap_start", "lap_end"]]
            note = f"{len(detail)} Stint(s) mit Ende vor Beginn ausgeschlossen: {detail.to_dict('records')}"
            frame = frame.loc[~invalid].copy()
            if frame.empty:
                raise ValueError(note)
            frame.attrs["validation_note"] = note
    for field in ("lap_duration", "duration_sector_1", "duration_sector_2",
                  "duration_sector_3", "tyre_age_at_start", "speed", "rpm"):
        if field in frame and (frame[field].dropna() < 0).any():
            raise ValueError(f"Negative Messung in {field}")
    return frame
