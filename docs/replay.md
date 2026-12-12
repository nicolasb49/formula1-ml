# Race Replay

Das lokale Browser-Replay spielt archivierte Grands Prix auf einer gemeinsamen UTC-Zeitachse ab. Die Streckenlinie entsteht aus den gemessenen X/Y-Punkten einer hinreichend vollständigen und schnellen Rennrunde. Ein geometrischer Plausibilitätsfilter verwirft Lücken und offene oder stark springende Spuren. Die Ansicht zeigt die erfassten Fahrzeugpositionen, das OpenF1-Leaderboard, Abstände zur Spitze und zum Vordermann, Reifenalter und Mischung, den zuletzt gemeldeten Boxenstopp, Wetter und Rennkontrolle.

## Starten

```sh
source .venv/bin/activate
python -m pip install -e '.[ml]'
f1-strategy fetch-replay --season 2026 --round 23
f1-strategy replay --season 2026 --round 23 \
  --lap-model workspace/models/lap_time/f16b6367f311d668
```

Der Server lauscht auf [127.0.0.1:8765](http://127.0.0.1:8765/). Mit `--port` kann der lokale Port geändert werden. Die Wiedergabe funktioniert auch ohne `--lap-model`. Der Abruf lädt Positionsänderungen und Abstände für die Session sowie Koordinaten und Fahrzeugkanäle pro Fahrer. Mit `fetch-replay --driver 1` lassen sich die großen Messreihen auf einzelne Startnummern begrenzen. Bereits gespeicherte Partitionen werden weiterverwendet.

Die Anzeige kann pausieren, mit 0,5- bis 32-fachem Tempo abspielen, frei springen und die vorherige oder nächste gewertete Rundenmarke wählen. Über die Fahrerauswahl oder eine Zeile im Leaderboard lassen sich Geschwindigkeit, Gang, Drehzahl, Gas, Bremse, DRS-Quellcode und der letzte Boxenstopp anzeigen. Fehlende oder veraltete Telemetrie und Abstände werden als leer angezeigt. Die Plot-Koordinaten beziehen sich auf das OpenF1-System. Die rekonstruierte Strecke ist eine Rennspur und kein vermessener Streckenplan. [OpenF1-Datenreferenz](https://openf1.org/docs/)

## Webschnittstellen

| Route | Daten |
| --- | --- |
| `GET /api/meta` | Metadaten, UTC-Ursprung, Fahrer, Abdeckung, Streckenspur und Sprungmarken |
| `GET /api/positions?block=0` | Koordinaten je Fahrer in einem 12-Sekunden-Abschnitt mit Randpunkten |
| `GET /api/state?t_ms=1068000` | Leaderboard, Reifen, letzter Stopp, Telemetrie, Wetter und Meldungen am Zeigerstand |
| `GET /api/model-state?t_ms=1068000&driver=63` | Prognosezustand für die nächste volle Runde |
| `GET /api/forecast?t_ms=1068000&driver=63` | Prognosezustand und Rundenzeit mit geladenem LapPredictor |

Die Serverinstanz liest sortierte Zeitreihen aus den lokalen Parquet-Partitionen und verwendet binäre Suche für Zeitabfragen. Ein begrenzter Cache hält Positionsabschnitte. Canvas zeichnet die Fahrer im Browser und interpoliert nur kurze Lücken zwischen benachbarten Messpunkten. Größere Lücken lassen den Marker verschwinden. Leaderboard, Wetter und Telemetrie verwenden den letzten gemeldeten Wert. Das Leaderboard schätzt Rang und Abstände nicht aus der Reihenfolge der sichtbaren Marker.

## Modell- und Simulationsintegration

Die Zeitangabe der Modell-API ist Millisekunden seit Replay-Beginn. `ReplayRace.model_state_at()` erzeugt einen `RaceState` am ausgewählten Zeitpunkt. Wetter und Status erhalten fünf Sekunden Puffer. Eine Runde darf zur Eigenpace beitragen, wenn der nächste Linienübertritt und die aus Startzeit plus Dauer geschätzte Beendigung einschließlich Puffer vor dem Zeigerstand liegen. Der Prognoseadapter liest keine interpolierten Koordinaten, späteren Rennereignisse oder rückblickend annotierten Stints. Vor dem ersten beobachteten Rundenstart des gewählten Fahrers und nach einer bereits bekannten Beendigung der Session kann eine Prognose fehlen. `LapPredictor` prüft zusätzlich die zeitliche Verfügbarkeit des Modellstands.

Der Browser zeigt archivierte Reifendaten basierend auf der gerade gefahrenen Runde. Sie haben keinen unabhängig geprüften Empfangszeitpunkt und werden deshalb nicht an `LapPredictor` oder `RaceSimulator` übergeben. Ein bekannter Reifensatz aus einem eigenen Live-Feed oder ein hypothetischer Satz lässt sich als explizite Szenarioannahme ergänzen.

```python
from pathlib import Path
from f1_strategy.models.lap_prediction import LapPredictor, Scenario, Tyres
from f1_strategy.models.tyre_wear import TyreWearPredictor
from f1_strategy.processing.race_data import RaceData
from f1_strategy.replay.race import ReplayRace
from f1_strategy.simulation.strategy import RaceSimulator, Stop, Strategy

root = Path("workspace")
race = ReplayRace(RaceData(root), 2026, 23)
state = race.model_state_at(1_068_000, driver=63)
lap_model = LapPredictor(root / "models/lap_time/f16b6367f311d668")
tyre_model = TyreWearPredictor(root / "models/tyre_wear/04da63dfa28d536f")
condition = Scenario(tyres=Tyres("SOFT", 10), track_state="green")
prediction = lap_model.predict(state)
simulator = RaceSimulator(lap_model, tyre_model, state, 25, condition)
alternative = simulator.run(Strategy("Hard ab Runde 19", (Stop(18, Tyres("HARD", 0)),)))
```

## Referenz, Lizenz und Abdeckung

Die Referenz trennt Timing-Aufbereitung, gemeinsame Wiedergabezeit, Telemetrie und Darstellung. Diese Aufteilung ist auch hier sinnvoll. Die Referenz verwendet eine Arcade-Desktop-Oberfläche und besitzt einen anderen Datenpfad. Die hier implementierten Zeitreihen, der Webserver und Canvas wurden eigenständig entwickelt. Die README von Tom Shaws Repository nennt MIT. GitHubs Lizenzmetadaten und der Lizenzendpunkt wiesen am 12. Dezember 2026 keine separate Lizenzdatei aus. MIT verlangt bei übernommenen wesentlichen Teilen den Copyright- und Lizenzhinweis. In diesem Projekt wurden weder Code noch Medien oder andere Assets der Referenz übernommen. [Referenz-README](https://github.com/IAmTomShaw/f1-race-replay#-license) · [MIT-Lizenzbedingungen](https://opensource.org/license/mit)

Dieser Replay-Pfad verwendet historische OpenF1-Sessions ab 2023, sobald Zeiten und genügend Koordinaten für eine geschlossene Spur vorliegen. Die bisherigen Ergebnis- und Timingdaten aus früheren Jahren stehen weiterhin in der Datenpipeline zur Verfügung. Am lokalen Bestand wurden Abu Dhabi 2026 mit Koordinaten, Telemetrie und Leaderboard für 22 Fahrer sowie Suzuka 2026 mit Leaderboard und Messreihen für Startnummer 1 geprüft. Historische Meldungen können nachträglich korrigiert sein. Der Zeitpuffer und die Trennung von Anzeige und Modellzustand begrenzen Look-ahead anhand der vorhandenen Zeitstempel. Sie ersetzen keine ursprünglichen Empfangsprotokolle.
