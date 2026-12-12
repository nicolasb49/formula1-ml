# F1 Strategy · Race Control

```sh
source .venv/bin/activate
python -m pip install -e '.[ml]'
f1-strategy dashboard
```

Der lokale Server stellt die Webanwendung auf [127.0.0.1:8800](http://127.0.0.1:8800/) bereit. `--port` setzt den Port, `--workspace` den Datenpfad. `--lap-model` und `--tyre-model` wählen konkrete Modellordner. Ohne diese Angaben lädt der Server die jüngsten lokal vorhandenen Releases mit kompatiblem Manifest. Übersicht, Zeitreihen und Replay sind auch ohne die optionalen ML-Abhängigkeiten nutzbar.

## Arbeitsablauf

- **Race Overview** hält Saison, Grand Prix und Fahrer beim Seitenwechsel fest. Die Übersicht zeigt archivierte Resultate, die schnellste erfasste Runde, gemeldete Stopps und die Datenabdeckung. Bei fehlenden Messreihen startet der Importknopf die bestehende Datenpipeline für genau das ausgewählte Rennen.
- **Race Replay** verwendet die vorhandene Streckenrekonstruktion und dieselben Zeitreihen wie das eigenständige Replay. Die Positionen werden in Zeitabschnitten geladen. Zeiger, Rundenmarken, Tempo, Abstände und Telemetrie verwenden denselben Rennzeitpunkt.
- **Driver Analytics** vergleicht Rundenzeiten zweier Fahrer und stellt aufgezeichnete Fahrzeugkanäle für eine gewählte Runde dar. Ist keine Runde angegeben, wird je Fahrer die schnellste erfasste Runde angezeigt und mit ihrer Rundennummer beschriftet.
- **Tyre Analytics** zeigt gemessene Zeiten je beobachtetem Stint und davon getrennt den modellierten Pace-Verlust nach Reifenalter. Ausgewiesen werden die trainierten Altersbereiche und die Übertragung auf ein neues Reglement, falls sie nötig ist.
- **Race Predictions** verwendet den aktuellen Replay-Zeiger für die nächste volle Runde. Die Oberfläche zeigt den Erwartungswert und die empirischen Intervallgrenzen, sobald der Modellstand sie liefert. Fahrerhistorie und Wetter liegen zeitlich vor dem Prognosepunkt. Reifen aus dem historischen Anzeige-Archiv werden nicht als Modellinput behandelt. Eine manuell gewählte Mischung und ihr Alter sind als Szenario gekennzeichnet.
- **Strategy Lab** verbindet denselben zeitgebundenen Zustand mit dem vorhandenen Simulator. Zwei bis acht Pläne mit je bis zu fünf Stopps können verglichen werden. Startsatz, Zielrunde und die Annahme einer grünen Rennphase sind explizite Eingaben. Die geschätzte Zeit bis zur Zielrunde, Boxenverlust und Gründe für abgelehnte Pläne stehen im Ergebnis.

## Architektur und Daten

`f1_strategy/frontend/dashboard` enthält die eigenständige HTML-, CSS- und Canvas-Oberfläche. `f1_strategy/dashboard` liefert JSON, koordiniert Datenimporte und adaptiert die vorhandenen Replay-, ML- und Simulations-Schnittstellen. Die Trainingslogik bleibt in den bisherigen Modulen. Der Server liest SQLite und Parquet aus dem lokalen Arbeitsbereich. Beim Import nutzt er dieselbe Sperre und dieselben Partitionen wie die CLI. Es werden nur Randdaten und Messungen für die ausgewählte Ansicht an den Browser übertragen.

Der lokale Kalender enthält 196 Rennwochenenden von 2018 bis 2026. Abdeckung für Replay, Reifen und Telemetrie hängt vom jeweiligen Rennen und Fahrer ab. Getestet wurden unter anderem Abu Dhabi 2026 mit Messreihen aller Fahrer und eine Klassifikation aus 2018 ohne Positionsdaten. Modellstände, Parquet-Dateien und API-Zugänge werden getrennt vom Quellcode verwaltet. Der Server ist für Loopback-Betrieb eingerichtet.

Siehe [Datenquellen](datenquellen.md), [Replay-Zeitvertrag](replay.md), [Rundenzeitmodell](rundenzeitmodell.md), [Reifenmodell](reifenverschleiss.md) und [Grenzen der Strategievergleiche](rennsimulation.md).
