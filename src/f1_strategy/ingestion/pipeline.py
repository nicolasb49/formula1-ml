"""Plan incrementally from the season calendar to individual session datasets."""

from contextlib import closing
from datetime import datetime, timezone
from functools import partial

import pandas as pd
from filelock import FileLock

from f1_strategy.jobs import track_update
from . import jolpica, openf1
from .catalog import Catalog
from .fastf1_archive import ArchiveSession
from .http import PublicAPI

DAY = 86400
ARCHIVE_KEYS = {"lap_detail": ["DriverNumber", "LapNumber"], "weather_data": ["Time"],
                "track_status": ["Time", "Status"], "session_status": ["Time", "Status"],
                "car_data": ["driver_number", "Date"]}


def race_fallback(store, api, year, race_round, dataset, ttl):
    name = f"jolpica/{year}/{race_round}/R/{dataset}"
    return store.fetch(name, jolpica.ROW_KEYS[dataset],
                       partial(jolpica.fetch, api, year, dataset, race_round), ttl)


def modern_session(store, api, year, race_round, kind, key, ttl, telemetry, drivers, replay=False):
    prefix = f"openf1/{year}/{race_round}/{kind}"
    for dataset in ("laps", "stints", "pit", "weather", "race_control"):
        path = store.fetch(f"{prefix}/{dataset}", openf1.KEYS[dataset],
                           partial(openf1.measurements, api, dataset, key), ttl)
        if kind == "R" and dataset in ("laps", "pit"):
            fallback = "pitstops" if dataset == "pit" else "laps"
            if path:
                store.retire_fallback(f"jolpica/{year}/{race_round}/R/{fallback}")
            else:
                race_fallback(store, api, year, race_round, fallback, ttl)
    if replay:
        for dataset in ("position", "intervals"):
            store.fetch(f"{prefix}/{dataset}", openf1.KEYS[dataset],
                        partial(openf1.measurements, api, dataset, key), ttl)
    if not telemetry and not replay:
        return
    if replay or not drivers:
        roster = store.fetch(f"{prefix}/drivers", ["driver_number"],
                             partial(openf1.measurements, api, "drivers", key), ttl)
        if not drivers:
            if not roster:
                return
            drivers = pd.read_parquet(roster, columns=["driver_number"]).driver_number
    streams = ("location", "car_data") if replay else ("car_data",)
    for driver in dict.fromkeys(drivers):
        for dataset in streams:
            store.fetch(f"{prefix}/{dataset}/{driver}", openf1.KEYS[dataset],
                        partial(openf1.measurements, api, dataset, key, driver), ttl)


def season(store, api, root, year, args, now):
    ttl = DAY if year == now.year else 90 * DAY
    base = f"jolpica/{year}"
    calendar = store.fetch(f"{base}/calendar", ["round"],
                           partial(jolpica.fetch, api, year, "calendar"), ttl)
    for dataset in ("results", "qualifying"):
        name = f"{base}/{dataset}"
        previous = store.current(name)
        if args.refresh or year != now.year or not previous or not calendar:
            load = partial(jolpica.fetch, api, year, dataset)
        else:
            load = partial(jolpica.update_classification, api, year, dataset, previous, calendar, now)
        store.fetch(name, ["round", "driver_id"], load, ttl)
    if args.level == "results" or not calendar:
        return
    races = pd.read_parquet(calendar)
    if args.race_round:
        races = races[races["round"] == args.race_round]
        if races.empty:
            raise ValueError(f"Runde {args.race_round} fehlt im Kalender {year}")
    sessions = None
    if year >= 2023:
        path = store.fetch(f"openf1/{year}/sessions", ["session_key"],
                           partial(openf1.sessions, api, year), ttl)
        if not path:
            if args.session != "Q":
                for event in races.to_dict("records"):
                    if pd.Timestamp(event["date"]).date() < now.date():
                        for dataset in ("laps", "pitstops"):
                            race_fallback(store, api, year, event["round"], dataset, DAY)
            return
        sessions = pd.read_parquet(path)
        sessions["date_start"] = pd.to_datetime(sessions.date_start, utc=True, format="mixed")
        sessions["date_end"] = pd.to_datetime(sessions.date_end, utc=True, format="mixed")

    for event in races.to_dict("records"):
        race_round = event["round"]
        date = pd.Timestamp(event["date"], tz="UTC")
        # Qualifying can already be complete before race day.
        if date > now + pd.Timedelta(days=3):
            continue
        recent = DAY if (now - date).days < 14 else None
        if sessions is not None:
            open_weekend(store, api, sessions, year, race_round, date, recent, args, now)
        elif date.date() < now.date():
            archive_weekend(store, api, root, year, race_round, recent, args)


def open_weekend(store, api, sessions, year, race_round, date, ttl, args, now):
    prefix = f"openf1/{year}/{race_round}"
    races = sessions[(sessions.session_name == "Race") & (sessions.date_start.dt.date == date.date())]
    if len(races) != 1:
        if date.date() < now.date():
            store.record(f"{prefix}/meeting", "empty", "Keine eindeutige Race-Session am UTC-Renndatum.")
            if args.session != "Q":
                for dataset in ("laps", "pitstops"):
                    race_fallback(store, api, year, race_round, dataset, ttl)
        return
    store.clear_gap(f"{prefix}/meeting")
    meeting = sessions[sessions.meeting_key == races.iloc[0].meeting_key]
    for kind, label in (("R", "Race"), ("Q", "Qualifying")):
        if args.session and kind != args.session:
            continue
        selected = meeting[meeting.session_name == label]
        gap = f"{prefix}/{kind}/session"
        if len(selected) != 1:
            if date.date() < now.date():
                store.record(gap, "empty", "Session fehlt oder ist mehrdeutig.")
            continue
        entry = selected.iloc[0]
        if entry.get("is_cancelled", False):
            store.record(gap, "empty", "Session laut Quelle abgesagt.")
        elif pd.isna(entry.date_end):
            store.record(gap, "empty", "Sessionende unbekannt.")
        elif entry.date_end <= now:
            store.clear_gap(gap)
            modern_session(store, api, year, race_round, kind, entry.session_key, ttl,
                           args.telemetry, args.driver, replay=getattr(args, "replay", False))


def archive_weekend(store, api, root, year, race_round, ttl, args):
    if args.session != "Q":
        for dataset in ("laps", "pitstops"):
            race_fallback(store, api, year, race_round, dataset, ttl)
    if args.fastf1:
        for kind in ([args.session] if args.session else ["R", "Q"]):
            archive = ArchiveSession(year, race_round, kind, root / "raw" / "fastf1",
                                     args.telemetry, args.refresh)
            for dataset, keys in ARCHIVE_KEYS.items():
                if dataset == "car_data" and not args.telemetry:
                    continue
                store.fetch(f"fastf1/{year}/{race_round}/{kind}/{dataset}", keys,
                            partial(archive.data, dataset), ttl)



def sync(root, args):
    root.mkdir(exist_ok=True, parents=True)
    with FileLock(root / ".sync.lock", timeout=0), track_update(root, "data-sync"):
        with closing(Catalog(root, args.refresh)) as store, closing(PublicAPI(store.db)) as api:
            now = datetime.now(timezone.utc)
            if args.level == "timing" and args.start_year < 2023 and not args.fastf1:
                print("2018–2022: öffentliche Rennrunden und Boxenstopps über Jolpica. "
                      "Sektoren, Reifen, Wetter, Status und Telemetrie benötigen --fastf1.", flush=True)
            for year in range(args.start_year, args.end_year + 1):
                print(f"Saison {year}", flush=True)
                season(store, api, root, year, args, now)
            if store.errors:
                raise RuntimeError(f"{store.errors} Partition(en) fehlgeschlagen. Details: f1-strategy coverage")
