"""Flatten the paginated Ergast-compatible Jolpica race tables."""

import pandas as pd

BASE = "https://api.jolpi.ca/ergast/f1"

ROW_KEYS = {
    "calendar": ["round"],
    "results": ["round", "driver_id"],
    "qualifying": ["round", "driver_id"],
    "laps": ["round", "driver_id", "lap_number"],
    "pitstops": ["round", "driver_id", "stop"],
}


def fetch(api, year, dataset, race_round=None):
    child = {"calendar": None, "results": "Results", "qualifying": "QualifyingResults",
             "pitstops": "PitStops", "laps": "Laps"}[dataset]
    parts = [str(year)]
    if race_round is not None:
        parts.append(str(race_round))
    if child:
        parts.append(dataset)
    url = f"{BASE}/{'/'.join(parts)}/"
    offset = 0
    expected = None
    rows = []
    while True:
        page = api.get(url, limit=100, offset=offset)["MRData"]
        total = int(page["total"])
        if int(page["offset"]) != offset or total < 0 or expected not in (None, total):
            raise ValueError("Inkonsistente Jolpica-Paginierung")
        expected = total
        for race in page["RaceTable"]["Races"]:
            number = int(race["round"])
            if int(race["season"]) != year or (race_round is not None and number != race_round):
                raise ValueError("Antwort für falsches Rennen")
            for row in _rows(race, dataset, child):
                rows.append(dict(season=year, round=number, **row))
        if len(rows) > min(total, offset + int(page["limit"])):
            raise ValueError("Zu viele Zeilen auf Jolpica-Seite")
        if len(rows) == total:
            frame = pd.DataFrame(rows)
            if total and frame.duplicated(ROW_KEYS[dataset]).any():
                raise ValueError("Überlappende Jolpica-Zeilen trotz vollständiger Seitenzahl")
            return frame
        if len(rows) == offset:
            raise ValueError("Unvollständige Jolpica-Seite")
        offset = len(rows)


def _rows(race, dataset, child):
    if dataset == "calendar":
        circuit = race["Circuit"]
        yield dict(race_name=race["raceName"], date=race["date"], circuit_id=circuit["circuitId"],
                   circuit=circuit["circuitName"], **circuit["Location"])
        return
    for item in race[child]:
        if dataset == "laps":
            for entry in item["Timings"]:
                minutes, seconds = entry["time"].split(":")
                duration = int(minutes) * 60 + float(seconds)
                if duration <= 0:
                    raise ValueError("Ungültige Rundenzeit")
                yield dict(driver_id=entry["driverId"], lap_number=int(item["number"]),
                           lap_duration=duration, position=int(entry["position"]))
        elif dataset == "pitstops":
            yield dict(driver_id=item["driverId"], stop=int(item["stop"]), lap_number=int(item["lap"]),
                       local_time=item.get("time"), duration=item.get("duration"))
        else:
            driver, team = item["Driver"], item["Constructor"]
            row = dict(driver_id=driver["driverId"], driver_number=item.get("number"),
                       given_name=driver["givenName"], family_name=driver["familyName"],
                       team_id=team["constructorId"], team=team["name"],
                       position=int(item["position"]))
            if dataset == "results":
                row.update(grid=int(item["grid"]), points=float(item["points"]), laps=int(item["laps"]),
                           status=item["status"], time=item.get("Time", {}).get("time"))
            else:
                row.update({field: item.get(field) for field in ("Q1", "Q2", "Q3")})
            yield row


def update_classification(api, year, dataset, previous, calendar, now):
    """Refresh recent or missing rounds, retaining the validated earlier results."""
    old = pd.read_parquet(previous)
    schedule = pd.read_parquet(calendar)
    race_dates = pd.to_datetime(schedule.date, utc=True)
    # The qualifying date can precede race day. Only consider that window for Q.
    lead = pd.Timedelta(days=2 if dataset == "qualifying" else 0)
    due = (race_dates <= now + lead) & (
        (race_dates >= now - pd.Timedelta(days=14)) | ~schedule["round"].isin(old["round"])
    )
    rounds = schedule.loc[due, "round"]
    if len(rounds) > 4:
        return fetch(api, year, dataset)
    for race_round in rounds:
        fresh = fetch(api, year, dataset, race_round)
        if fresh.empty:
            if old["round"].eq(race_round).any():
                raise ValueError(f"Zuvor vorhandenes Ergebnis für Runde {race_round} jetzt leer")
            continue
        old = pd.concat([old[old["round"] != race_round], fresh], ignore_index=True)
    return old.sort_values(["round", "position"], ignore_index=True)
