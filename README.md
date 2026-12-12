# F1 Race Strategy AI

Python-Projekt für die Analyse, Prognose und Simulation von Formel-1-Rennstrategien. Die Datenpipeline lädt reale Renn- und Qualifying-Daten ab 2018 bis einschließlich der laufenden Saison. Modelltraining, Simulation und Weboberfläche sind als eigene Pakete vorbereitet.

## Lokal starten

Python ab 3.11 und Git werden benötigt. Unter macOS oder Linux:

```sh
git clone https://github.com/nicolasb49/formula1-ml.git
cd formula1-ml
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
f1-strategy init
f1-strategy sync --level results
f1-strategy coverage --prefix jolpica/2018
python -m unittest discover -s tests -v
```

Unter Windows lässt sich die virtuelle Umgebung in PowerShell mit `.venv\Scripts\Activate.ps1` aktivieren. Der erste Import lädt Kalender und Klassifikationen saisonweise. Fahrer, Teams und Strecken kommen aus diesen Antworten. Sie benötigen keine zusätzlichen Stammdatenabfragen.

## Detaildaten abrufen

| Zweck | Befehl |
| --- | --- |
| Öffentliches Timing für historische und aktuelle Rennen und Qualifyings nachladen | `f1-strategy sync` |
| Rennrunden und Boxenstopps für Melbourne 2018 | `f1-strategy sync --start-year 2018 --end-year 2018 --round 1 --session R` |
| Timing und Fahrzeugtelemetrie einer Startnummer für ein Wochenende | `f1-strategy sync --start-year 2026 --end-year 2026 --round 1 --session R --telemetry --driver 1` |
| Vorhandene und fehlende Werte je Spalte einer Partition zählen | `f1-strategy coverage --prefix openf1/2026/1/R/laps --fields` |
| Kalender und Ergebnisse einer Saison vollständig neu prüfen | `f1-strategy sync --level results --start-year 2026 --end-year 2026 --refresh` |

`--round` und `--session` begrenzen den Detailabruf. Kalender und Ergebnisse stehen jeweils für die ganze Saison zur Verfügung. Saisonangaben beziehen sich auf das Meisterschaftsjahr, Rundennummern auf den jeweiligen Jolpica-Kalender. `--telemetry` aktiviert den größeren Download. Ab 2023 lässt sich `--driver` mehrfach angeben. Ohne Fahrerauswahl lädt die Pipeline Telemetrie für die gemeldeten Sessionteilnehmer.

Das zusätzliche FastF1-Archiv für 2018–2022 setzt berechtigten Zugriff auf die F1-Timingdaten voraus. Die Anmeldung und Tokenverwaltung übernimmt FastF1. Nach der Einrichtung lässt sich eine einzelne Session so abrufen. [FastF1-Anmeldung](https://github.com/theOehrly/Fast-F1/blob/main/docs/api_reference/accounts_auth.rst)

```sh
python -m pip install -e '.[archive]'
python -m fastf1 auth f1tv --status
f1-strategy sync --start-year 2018 --end-year 2018 --round 1 --session R --fastf1 --telemetry
```

## Welche Daten liegen vor?

Die [Quellen- und Abdeckungsdokumentation](docs/datenquellen.md) beschreibt Messgrößen, Zugriffsbeschränkungen, die geprüften Rennen und bekannte Lücken. Der Befehl `coverage` zeigt den Bestand des gewählten Arbeitsbereichs. Ein frischer Clone beginnt mit einem leeren Bestand.

Jeder Befehl akzeptiert `--workspace /pfad/zum/arbeitsbereich`. Alternativ gilt `F1_WORKSPACE`, sonst `./workspace`. Verarbeitete Daten liegen als komprimierte Parquet-Dateien unter `processed/`. SQLite hält das Jobprotokoll und den Partitionskatalog mit dem relativen Pfad der veröffentlichten Datei. Der optionale FastF1-Cache liegt in `raw/fastf1/`. Lokale Daten und die virtuelle Umgebung sind in Git ausgeschlossen.

Ein Beispiel liest die Rennergebnisse von 2018 aus dem Standardarbeitsbereich:

```python
import sqlite3
from contextlib import closing
from pathlib import Path

import pandas as pd

root = Path("workspace")
with closing(sqlite3.connect(root / "metadata.sqlite3")) as db:
    path, = db.execute(
        "SELECT path FROM partitions WHERE name = ? AND path IS NOT NULL",
        ("jolpica/2018/results",),
    ).fetchone()
results = pd.read_parquet(root / "processed" / path)
print(results.loc[results["position"] == 1, ["round", "family_name", "team"]])
```

## Inkrementelle Updates und Betrieb

- Beim Erstimport lädt Jolpica Klassifikationen in Seiten von bis zu 100 Zeilen. Die Pipeline prüft Saison, Runde, Offset und Gesamtzahl einschließlich über Seitengrenzen verteilter Rundenzeiten. Im laufenden Jahr prüft sie nach 24 Stunden fehlende und höchstens 14 Tage alte Rennwochenenden erneut. Bei größerem Rückstand bündelt sie die Abfragen wieder saisonweise. Ältere Saisonübersichten haben eine Cachefrist von 90 Tagen.
- Timingdaten werden pro Session und Datensatz gespeichert, OpenF1-Telemetrie zusätzlich pro Fahrer. Bei frischen Rennwochenenden gilt eine Cachefrist von 24 Stunden. Ab einem Rennalter von 14 Tagen wird eine vorhandene Detailpartition wiederverwendet. `--refresh` erlaubt gezielte Korrekturläufe. Leere Antworten und teilweise gültige Stintdaten werden nach 24 Stunden erneut geprüft. Fehlen OpenF1-Rennrunden oder Rennboxenstopps, fragt die Pipeline den entsprechenden Jolpica-Endpunkt ab. Sobald die primäre Partition vorliegt, räumt sie die Ersatzdatei auf.
- Jede Partition wird vor der Veröffentlichung auf Schlüssel, identische und widersprüchliche Zeilen geprüft. Erst nach erfolgreichem Schreiben wechselt der Katalog in einer SQLite-Transaktion zur neuen Datei. Ein Fehler oder eine leere Aktualisierung erhält den letzten lesbaren Bestand. Eine Dateisperre verhindert gleichzeitige Schreiber im selben Arbeitsbereich.
- Der HTTP-Client begrenzt die Abfragefrequenz je Host und wiederholt vorübergehende Netzwerk- und Serverfehler bis zu dreimal. Er berücksichtigt `Retry-After` und speichert Drosselungsfristen für den nächsten Lauf in SQLite. Bei Wartezeiten über einer Minute meldet er die verbleibende Sperrfrist und bearbeitet andere verfügbare Quellen weiter. Fehlerhafte Partitionen sind beim nächsten Lauf wieder fällig. Laufstatus und Exit-Code eignen sich für Cron oder einen anderen Scheduler.

## Fachliche Aufteilung

| Paket in `src/f1_strategy/` | Verantwortung |
| --- | --- |
| `ingestion/` | Quellenadapter, Kalenderabgleich, Abrufplanung, Cache und Veröffentlichung |
| `processing/` | Validierung und Kennzeichnung von Rennkontrollsignalen |
| `models/` | Modelle trainieren, bewerten und für Prognosen laden |
| `simulation/` | Rennverläufe und Strategievarianten vergleichen |
| `frontend/` | Spätere Weboberfläche an die Fachlogik anbinden |

Der modulare Monolith lässt Datenaufbereitung und Modelllogik unabhängig von der Oberfläche testen. SQLite bietet transaktionale Metadaten ohne Datenbankdienst. Parquet hält auch hochfrequente Messreihen kompakt und erlaubt die gezielte Auswahl von Spalten. `pyproject.toml` verwaltet Paketmetadaten, Abhängigkeiten und CLI-Einstiegspunkt.

## Exploratory Data Analysis und Features

```sh
python -m pip install -e '.[analysis]'
f1-strategy eda
f1-strategy features
```

Beide Befehle arbeiten offline mit den vorhandenen Partitionen. Die EDA exportiert CSV-Tabellen und Grafiken. Der Feature-Export trennt die am Rundenbeginn verfügbaren Eingaben von retrospektiven Zielwerten und speichert sie als Parquet je Rennwochenende. [EDA-Ergebnisse](docs/eda.md) · [Feature-Vertrag und Prognosezeitpunkt](docs/features.md)

## Rundenzeitmodell

```sh
python -m pip install -e '.[ml]'
f1-strategy train-laps --holdout-year 2026
```

Das Training veröffentlicht versionierte Modell-Snapshots und Backtest-Berichte im lokalen Arbeitsbereich. `LapPredictor` verarbeitet beobachtete und hypothetische Rennzustände für Simulation und ein späteres Replay. [Modellvergleich, Prognosevertrag und Aufrufbeispiel](docs/rundenzeitmodell.md)

## Reifenalter und Pace

```sh
f1-strategy train-tyres --holdout-year 2026
```

Der Trainer schätzt die Pace-Änderung im Trockenstint aus mehreren Stints desselben Fahrers und prüft sie auf vollständigen späteren Rennen. `TyreWearPredictor` lässt sich für Szenarien mit `LapPredictor` kombinieren. [Methodik, Backtest und Python-Aufruf](docs/reifenverschleiss.md)

## Rennsimulation

`f1-strategy simulate-race` vergleicht Boxenstoppzeitpunkte und Reifenpläne ab einem bekannten Fahrerzustand. `f1-strategy validate-strategies` prüft die Zeitprognosen an gemeldeten historischen Plänen und exportiert die Fehler je Fahrer und Runde. [CLI-Beispiele, Annahmen und historische Ergebnisse](docs/rennsimulation.md)

## Interaktives Race Replay

```sh
f1-strategy fetch-replay --season 2026 --round 23
f1-strategy replay --season 2026 --round 23
```

Das Replay öffnet eine lokale Schnittstelle für den Browser und liefert einen zeitgebundenen Zustand für Prognosen und Strategievergleiche. [Startanleitung, Datenabdeckung und API](docs/replay.md)

## Webanwendung

```sh
f1-strategy dashboard
```

Der lokale F1-Kommandostand vereint Race Overview, Race Replay, Driver Analytics, Tyre Analytics, Race Predictions und Strategy Lab. Er zeigt die tatsächlich verfügbaren Daten und lädt Messreihen über die bestehende Pipeline nach. [Startanleitung und Datenfluss](docs/dashboard.md)
