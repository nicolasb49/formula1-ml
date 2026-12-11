# F1 Race Strategy AI

Python-Projekt für die Analyse, Prognose und Optimierung von Formel-1-Rennstrategien. Das Fundament stellt einen lokalen Arbeitsbereich, ein Laufprotokoll und getrennte Fachpakete bereit. Datenabruf, Modelltraining, Rennsimulation und Weboberfläche folgen in späteren Ausbaustufen.

## Lokal starten

Python ab 3.11 und Git werden benötigt. Unter macOS oder Linux:

```sh
git clone https://github.com/nicolasb49/formula1-ml.git
cd formula1-ml
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
f1-strategy init
python -m unittest discover -s tests -v
```

Unter Windows lässt sich die virtuelle Umgebung in PowerShell mit `.venv\Scripts\Activate.ps1` aktivieren. Der Projektbefehl und die Tests funktionieren anschließend wie oben.

## Fachliche Aufteilung

| Paket in `src/f1_strategy/` | Verantwortung |
| --- | --- |
| `ingestion/` | Externe Datenquellen anbinden und Rohdaten ablegen |
| `processing/` | Daten validieren, vereinheitlichen und Features bilden |
| `models/` | Modelle trainieren, bewerten und für Prognosen laden |
| `simulation/` | Rennverläufe und Strategievarianten mit Modellprognosen vergleichen |
| `frontend/` | Spätere Weboberfläche an die Fachlogik anbinden |

Die Fachpakete sind als modularer Monolith angelegt. Datenaufbereitung und Modelllogik lassen sich so unabhängig von einer Weboberfläche testen und später auch in separaten Prozessen ausführen. Das `src/`-Layout sorgt dafür, dass die Tests das installierte Paket verwenden. `pyproject.toml` verwaltet Paketmetadaten, Build-Abhängigkeiten und CLI-Einstiegspunkt. Für den aktuellen Funktionsumfang genügt zur Laufzeit die Python-Standardbibliothek.

## Lokale Speicherung

`f1-strategy init` legt `workspace/` im aktuellen Verzeichnis an. Der Aufruf kann wiederholt werden. `raw/` ist für unveränderte Quelldaten vorgesehen, `processed/` für aufbereitete Datensätze und `models/` für Modellartefakte. Das Laufprotokoll liegt in `metadata.sqlite3`. SQLite bietet Transaktionen ohne separaten Datenbankdienst. Größere Artefakte bleiben als Dateien einzeln lesbar und austauschbar.

Mit `f1-strategy init --workspace /pfad/zum/arbeitsbereich` lässt sich der Speicherort explizit setzen. Alternativ gilt die Umgebungsvariable `F1_WORKSPACE`. Für zeitgesteuerte Aufrufe empfiehlt sich ein absoluter Pfad, da das Arbeitsverzeichnis des Schedulers abweichen kann. Der Standardarbeitsbereich und die virtuelle Umgebung sind in Git ausgeschlossen.

## Daten- und Modellupdates erweitern

Ein künftiger Update-Befehl kapselt seinen Datenabruf oder sein Training mit `with track_update(root, job_name):` aus `f1_strategy.jobs`. Der Kontextmanager erwartet den Arbeitsbereich als `pathlib.Path` und einen Jobnamen. Jeder Aufruf erzeugt einen eigenen Eintrag in `update_runs` und schreibt Start, Ende (UTC) sowie Ergebnis. Fehler erreichen den Aufrufer und können einen Scheduler über den Exit-Code informieren. Ein hart beendeter Prozess hinterlässt einen offenen Eintrag mit dem Status `running`.

Ein Scheduler kann später dieselben CLI-Befehle wie die lokale Entwicklung ausführen. Zeitpläne und die Wiederholbarkeit fachlicher Schreibvorgänge werden beim Anschluss der jeweiligen Datenquelle oder des Modells festgelegt.
