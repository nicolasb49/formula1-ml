"""Read the published race partitions without contacting upstream APIs."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pandas as pd

EVENT = ["season", "round"]
KEY = ["season", "round", "driver_id", "lap_number"]


def regulation(season):
    if season < 2022:
        return "2018–2021"
    if season < 2026:
        return "2022–2025"
    return "2026+"



def circuit_layout(circuit_id, season):
    revised = {"albert_park": 2022, "yas_marina": 2021}
    change_year = revised.get(circuit_id)
    if change_year is None:
        return circuit_id
    era = f"since-{change_year}" if season >= change_year else f"before-{change_year}"
    return f"{circuit_id}:{era}"

def qualifying_best(frame):
    times = frame[["Q1", "Q2", "Q3"]].apply(
        lambda col: pd.to_timedelta("0:" + col.astype("string").replace("", pd.NA),
                                   errors="coerce").dt.total_seconds()
    )
    return times.min(axis=1)


class RaceData:
    """One view of the SQLite catalogue, held under the workspace writer lock."""

    def __init__(self, root: Path):
        db_path = root / "metadata.sqlite3"
        if not db_path.is_file():
            raise ValueError("Kein lokaler Datenkatalog. Zuerst f1-strategy sync ausführen.")
        with closing(sqlite3.connect(db_path)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='partitions'").fetchone():
                raise ValueError("Der Datenkatalog ist leer. Zuerst f1-strategy sync ausführen.")
            self.paths = dict(db.execute("SELECT name, path FROM partitions WHERE path IS NOT NULL"))
        self.base = root / "processed"
        self.calendar = self._seasons("calendar")
        self.results = self._seasons("results")
        self.qualifying = self._seasons("qualifying")
        if self.calendar.empty:
            raise ValueError("Kein publizierter Rennkalender vorhanden.")
        self.calendar["regulation"] = self.calendar.season.map(regulation)
        self.calendar["date"] = pd.to_datetime(self.calendar.date, utc=True)
        self.entries = self.qualifying[EVENT + ["driver_number", "driver_id", "team_id"]].copy()

    def read(self, partition):
        if partition in self.paths:
            return pd.read_parquet(self.base / self.paths[partition])
        return pd.DataFrame()

    def _seasons(self, dataset):
        parts = [self.read(path) for path in sorted(self.paths)
                 if path.startswith("jolpica/") and path.count("/") == 2 and path.endswith("/" + dataset)]
        if parts:
            return pd.concat(parts, ignore_index=True)
        return pd.DataFrame(columns=EVENT + (
            ["driver_number", "driver_id", "team_id", "position", "Q1", "Q2", "Q3"]
            if dataset == "qualifying" else ["driver_id", "team_id", "position", "grid", "points"]
        ))

    def race(self, season, round_number):
        return Race(self, season, round_number)


class Race:
    def __init__(self, data, season, round_number):
        self.data = data
        self.open = f"openf1/{season}/{round_number}/R"
        self.jolpica = f"jolpica/{season}/{round_number}/R"
        self.laps = self.read("laps")
        self.source = "openf1"
        if self.laps.empty:
            self.laps = data.read(f"{self.jolpica}/laps")
            self.source = "jolpica"
        if self.laps.empty:
            return
        entries = data.entries.query("season == @season and round == @round_number")
        if self.source == "openf1":
            # Use the qualifying roster to identify race participants. A driver
            # without a qualifying match still gets a race-local identifier.
            roster = entries.dropna(subset=["driver_number"]).copy()
            roster["driver_number"] = pd.to_numeric(roster.driver_number, errors="coerce")
            roster = roster.dropna(subset=["driver_number"]).drop_duplicates("driver_number", keep=False)
            self.laps = self.laps.merge(roster[["driver_number", "driver_id", "team_id"]],
                                       on="driver_number", how="left", validate="many_to_one")
            self.laps["driver_id"] = self.laps.driver_id.fillna(
                self.laps.driver_number.map(lambda n: f"unmapped:{season}:{round_number}:{n}")
            )
        else:
            self.laps = self.laps.merge(entries[["driver_id", "team_id"]], on="driver_id",
                                       how="left", validate="many_to_one")
            self.laps["date_start"] = pd.NaT
        self.laps["date_start"] = pd.to_datetime(self.laps.date_start, utc=True)
        self.laps["season"] = season
        self.laps["round"] = round_number
        self.laps = self.laps.sort_values(["driver_id", "lap_number"], ignore_index=True)

    def read(self, dataset):
        return self.data.read(f"{self.open}/{dataset}")

    def pits(self):
        stops = self.read("pit")
        if not stops.empty:
            stops["lane_s"] = stops.lane_duration.combine_first(stops.pit_duration)
            stops["stationary_s"] = stops.stop_duration
            stops["source"] = "OpenF1"
            return stops
        stops = self.data.read(f"{self.jolpica}/pitstops")
        if not stops.empty:
            # Jolpica sometimes represents a long duration as m:ss.mmm.
            numeric = pd.to_numeric(stops.duration, errors="coerce")
            duration = pd.to_timedelta("0:" + stops.duration.astype("string"), errors="coerce")
            stops["lane_s"] = numeric.fillna(duration.dt.total_seconds())
            stops["stationary_s"] = float("nan")
            stops["source"] = "Jolpica"
        return stops
