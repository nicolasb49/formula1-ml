"""Kommandozeilenzugriff auf Arbeitsbereich, Datenpipeline und Abdeckung."""

import argparse
import os
from importlib.util import find_spec
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .storage import initialize_workspace


def main() -> None:
    parser = argparse.ArgumentParser(prog="f1-strategy")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Lokalen Arbeitsbereich initialisieren")
    sync = commands.add_parser("sync", help="Reale historische Daten inkrementell abrufen")
    report = commands.add_parser("coverage", help="Lokale Abdeckung ohne API-Zugriff anzeigen")
    eda = commands.add_parser("eda", help="Lokale Renn-EDA als Tabellen und Grafiken exportieren")
    features = commands.add_parser("features", help="Rundenfeatures und separate Zielwerte erzeugen")
    features.add_argument("--tyre-state", type=Path, help="Optionaler zeitgestempelter Reifenzustand (Parquet)")
    train_laps = commands.add_parser("train-laps", help="Rundenzeitmodelle trainieren und zeitlich validieren")
    train_laps.add_argument("--holdout-year", type=int, help="Testjahr, Standard ist das jüngste vorhandene Jahr")
    train_laps.add_argument("--holdout-round", type=int, action="append", help="Test auf ganze ausgewählte GP-Runden begrenzen")
    train_tyres = commands.add_parser("train-tyres", help="Trockenstints und Reifenalter modellieren")
    train_tyres.add_argument("--holdout-year", type=int, help="Testjahr, Standard ist das jüngste vorhandene Jahr")
    simulate = commands.add_parser("simulate-race", help="Trockene Boxen- und Reifenstrategien vergleichen")
    simulate.add_argument("--round", dest="race_round", type=int, required=True)
    simulate.add_argument("--driver", required=True)
    simulate.add_argument("--finish-lap", type=int, required=True)
    simulate.add_argument("--strategy", action="append", default=[], metavar="NAME=RUNDE:MISCHUNG[:ALTER],…")
    simulate.add_argument("--one-stop", metavar="VON:BIS:MISCHUNG,MISCHUNG")
    simulate.add_argument("--neutralization", action="append", default=[], metavar="VON:BIS:SC|VSC:BOXENFAKTOR")
    simulate.add_argument("--include-laps", action="store_true")
    validate = commands.add_parser("validate-strategies", help="Gemeldete historische Strategien nachrechnen")
    validate.add_argument("--event", action="append", required=True, metavar="RUNDE:DISTANZ")
    for command in (simulate, validate):
        command.add_argument("--season", type=int, required=True)
        command.add_argument("--start-lap", type=int, default=6)
        command.add_argument("--lap-model", type=Path, required=True)
        command.add_argument("--tyre-model", type=Path, required=True)
    fetch_replay = commands.add_parser("fetch-replay", help="Positions- und Telemetriedaten eines Grand Prix laden")
    fetch_replay.add_argument("--season", type=int, required=True)
    fetch_replay.add_argument("--round", dest="race_round", type=int, required=True)
    fetch_replay.add_argument("--driver", type=int, action="append", help="Messreihen auf Startnummern begrenzen")
    fetch_replay.add_argument("--refresh", action="store_true")
    replay = commands.add_parser("replay", help="Interaktives Replay im lokalen Browser bereitstellen")
    replay.add_argument("--season", type=int, required=True)
    replay.add_argument("--round", dest="race_round", type=int, required=True)
    replay.add_argument("--port", type=int, default=8765)
    replay.add_argument("--lap-model", type=Path, help="Optionales Rundenzeitmodell für die Vorschau")
    dashboard = commands.add_parser("dashboard", help="F1-Kommandostand im Browser starten")
    dashboard.add_argument("--port", type=int, default=8800)
    dashboard.add_argument("--lap-model", type=Path)
    dashboard.add_argument("--tyre-model", type=Path)
    for command in (init, sync, report, eda, features, train_laps, train_tyres, simulate, validate, fetch_replay, replay, dashboard):
        command.add_argument("--workspace", type=Path, default=os.environ.get("F1_WORKSPACE") or "workspace")
    year = datetime.now(timezone.utc).year
    sync.add_argument("--start-year", type=int, default=2018)
    sync.add_argument("--end-year", type=int, default=year)
    sync.add_argument("--round", dest="race_round", type=int, help="Detailabruf auf diese Runde begrenzen")
    sync.add_argument("--session", choices=["R", "Q"], help="Rennen oder Qualifying für den Detailabruf")
    sync.add_argument("--level", choices=["results", "timing"], default="timing")
    sync.add_argument("--telemetry", action="store_true", help="Zusätzlich Fahrzeugtelemetrie herunterladen")
    sync.add_argument("--driver", type=int, action="append", help="OpenF1-Telemetrie auf Startnummer begrenzen")
    sync.add_argument("--fastf1", action="store_true", help="Autorisierte FastF1-Archivdaten vor 2023 ergänzen")
    sync.add_argument("--refresh", action="store_true", help="Gewählte Partitionen erneut abrufen")
    report.add_argument("--prefix", default="", help="Nur Partitionen mit diesem Präfix")
    report.add_argument("--fields", action="store_true", help="Anzahl vorhandener Werte je Spalte ausgeben")
    args = parser.parse_args()
    root = args.workspace.expanduser().resolve()
    if args.command == "init":
        print(f"Arbeitsbereich bereit: {initialize_workspace(root).parent}")
    elif args.command == "coverage":
        from .ingestion.catalog import Catalog, field_coverage
        with closing(Catalog(root)) as store:
            print("Partition\tLetzter Versuch (UTC)\tStatus\tZeilen lokal\tDatei / Hinweis")
            for row in store.db.execute("SELECT * FROM partitions ORDER BY name"):
                if row["name"].startswith(args.prefix):
                    timestamp = datetime.fromtimestamp(row["attempted"], timezone.utc).isoformat(timespec="seconds")
                    print(row["name"], timestamp, row["status"], row["rows"], row["path"] or "",
                          row["detail"], sep="\t")
                    if args.fields and row["path"]:
                        path = store.base / row["path"]
                        if path.is_file():
                            print("  " + ", ".join(f"{key}={count}/{row['rows']}"
                                                  for key, count in field_coverage(path)))
    elif args.command == "dashboard":
        try:
            from .dashboard.server import serve
            serve(root, args.port, args.lap_model, args.tyre_model)
        except (OSError, ValueError) as exc:
            parser.exit(1, f"F1 Strategy: {exc}\n")
    elif args.command in {"fetch-replay", "replay"}:
        from filelock import Timeout
        try:
            if not 2023 <= args.season <= year or args.race_round < 1:
                raise ValueError(f"OpenF1-Replays benötigen eine positive GP-Runde und eine Saison 2023–{year}.")
            if args.command == "fetch-replay":
                from .ingestion.pipeline import sync as run_sync
                args.start_year = args.end_year = args.season
                args.level, args.session = "timing", "R"
                args.telemetry, args.fastf1, args.replay = True, False, True
                run_sync(root, args)
            else:
                from .replay.server import serve
                serve(root, args.season, args.race_round, args.port, args.lap_model)
        except (OSError, RuntimeError, ValueError, Timeout) as exc:
            parser.exit(1, f"Race Replay: {exc}\n")
    elif args.command in {"simulate-race", "validate-strategies"}:
        from filelock import Timeout
        try:
            from .simulation.commands import run_command
            print(run_command(root, args))
        except ModuleNotFoundError as exc:
            if exc.name not in {"sklearn", "joblib", "scipy", "threadpoolctl"}:
                raise
            parser.exit(1, "Installation: python -m pip install -e '.[ml]'\n")
        except (OSError, RuntimeError, ValueError, Timeout) as exc:
            parser.exit(1, f"Rennsimulation: {exc}\n")
    elif args.command in {"train-laps", "train-tyres"}:
        from filelock import Timeout
        try:
            if args.command == "train-laps":
                from .models.lap_training import train
                print(train(root, args.holdout_year, args.holdout_round))
            else:
                from .models.tyre_training import train
                print(train(root, args.holdout_year))
        except ModuleNotFoundError as exc:
            if exc.name not in {"sklearn", "joblib", "scipy", "threadpoolctl"}:
                raise
            parser.exit(1, "Installation: python -m pip install -e '.[ml]'\n")
        except (OSError, RuntimeError, ValueError, Timeout) as exc:
            parser.exit(1, f"Modelltraining: {exc}\n")
    elif args.command in {"eda", "features"}:
        from filelock import Timeout
        from .processing.export import export
        try:
            print(export(root, args.command, getattr(args, "tyre_state", None)))
        except ModuleNotFoundError as exc:
            if exc.name != "matplotlib":
                raise
            parser.exit(1, "EDA benötigt Matplotlib. Installation: python -m pip install -e '.[analysis]'\n")
        except (OSError, RuntimeError, ValueError, Timeout) as exc:
            parser.exit(1, f"Auswertung: {exc}\n")
    else:
        if not 2018 <= args.start_year <= args.end_year <= year:
            parser.error(f"Zeitraum muss zwischen 2018 und {year} liegen.")
        if args.race_round is not None and args.race_round < 1:
            parser.error("--round muss positiv sein.")
        if args.level == "results" and (args.telemetry or args.fastf1 or args.session or args.race_round):
            parser.error("Detailoptionen benötigen --level timing.")
        if args.driver and (not args.telemetry or args.start_year < 2023):
            parser.error("--driver benötigt --telemetry und eine Startsaison ab 2023.")
        if args.fastf1 and args.start_year >= 2023:
            parser.error("--fastf1 ergänzt die Archivjahre 2018–2022.")
        if args.fastf1 and find_spec("fastf1") is None:
            parser.error("FastF1 fehlt. Installation: python -m pip install -e '.[archive]'")
        from .ingestion.pipeline import sync as run_sync
        from filelock import Timeout
        try:
            run_sync(root, args)
        except (OSError, RuntimeError, ValueError, Timeout) as exc:
            parser.exit(1, f"Datenabruf: {exc}\n")


if __name__ == "__main__":
    main()
