# Rundenzeitmodell und Prognosevertrag

Das Modell schätzt die typische volle Fahrerrunde unter dem am Prognosezeitpunkt bekannten oder ausdrücklich angenommenen Rennzustand. Die API eignet sich für Prognosen ab Rundenbeginn und für Szenarien aus einer Replay-Ansicht. Sie liefert keine Restzeit einer bereits begonnenen Runde.

## Trainieren

```sh
source .venv/bin/activate
python -m pip install -e '.[ml]'
f1-strategy train-laps --holdout-year 2026 --holdout-round 3 --holdout-round 14 --holdout-round 20
```

Der Befehl liest den lokalen Datenkatalog, gibt den veröffentlichten Modellordner aus und verwendet bei gleichem Code, Datenbestand und Split dieselbe Version. Ohne `--holdout-round` bildet das gesamte Testjahr den Holdout. Die Modelldateien liegen lokal unter `workspace/models/lap_time/` und sind von Git ausgeschlossen. Das Manifest enthält Eingabepartitionen, Algorithmen, Train-, Kalibrierungs- und Auswahldaten je Snapshot, verwendete Bibliotheksversionen, Prüfsummen und Kennzahlen. Joblib-Artefakte können beim Laden Code ausführen. Die Schnittstelle ist für lokal erzeugte, vertrauenswürdige Releases vorgesehen.

## Modelle und Auswahl

- Die statistische Baseline verwendet die durchschnittliche Pace der bis zu drei letzten rechtzeitig bekannten Messrunden desselben Fahrers. Fehlt diese, kommen eine frühere Qualifying-Referenz mit im Training bestimmtem Umrechnungsfaktor, der Streckenmedian und zuletzt der Trainingsmedian infrage.
- Ridge und histogrammbasiertes Gradient Boosting lernen Abweichungen von der Baseline. Die vierte Variante begrenzt die Boosting-Korrektur und gewichtet sie bei vorhandener Eigenpace schwächer. Die Regressoren verwenden Fahrer, Team, Streckenlayout, Reglement, bekannte historische Form, Rundennummer, vergangene Pace und Wetter. Imputation und Kodierung werden nur in den Trainingsrennen gelernt.
- Die Modellauswahl nutzt den mittleren MAE der früheren Entwicklungsrennen. Jedes Rennen hat dasselbe Gewicht. Mit und ohne beobachtete Wettermerkmale wird getrennt ausgewählt. Für ein Reglement ohne Trainingsbeispiele ist die Baseline der betriebliche Rückfall. Diese Regel wurde nach einem diagnostischen Backtest mit starkem Fehler beim Transfer auf 2026 eingeführt und anschließend auf drei weiteren Rennen geprüft.
- Für Start, geplante Boxenein- oder -ausfahrt, SC und VSC wird ein eigener aus früheren Daten geschätzter medianer Zeitaufschlag genutzt. Der Backtest kennt keinen geplanten Stopp im Voraus. Er berücksichtigt nur frühere Rennkontrollsignale und meldet Fehler auf tatsächlichen Stopprunden separat. Eine spätere Neutralisierung, außergewöhnlich langsame Runden und Wechsel mitten in der Runde verbleiben in den Gesamtmetriken. Bei bekanntem Rennabbruch, Rotphase, außergewöhnlichem Szenario oder kombiniertem Boxenstopp unter SC/VSC gibt die Schnittstelle keine Rundenzeitschätzung aus. Die offene Rennkontrollmeldung „Ende angekündigt“ wird als unklarer Zustand behandelt, bis ein plausibles Freigabesignal vorliegt. Historische Meldungen liefern keine lückenlose Statuschronik.

### Reifen, Tank und Unsicherheit

Der Reifenanteil ist ein regularisiertes Modell für Abweichungen innerhalb desselben Fahrers und Rennens. Es verwendet gemeldete Stintstarts, Mischung und Reifenalter. Stintende und Stintlänge gehen nicht ein. Die Archivangaben dienen als Trainingsannotation für den montierten Reifen und als Schichtungsmerkmal in der Fehleranalyse. Der gewöhnliche Backtest verwendet sie nicht zur Eingabe, da der öffentliche Abruf keinen ursprünglichen Verfügbarkeitszeitpunkt nachweist. Ein separater bedingter Vergleich setzt einen am Rundenbeginn bekannten Zustand voraus. Hypothetische Mischungen und Alter außerhalb des trainierten Bereichs erhalten keine gelernte Reifenkorrektur.

Rundennummer und jüngere Eigenpace sind Proxys für Rennfortschritt und die nicht gemessene Tankfüllung. Reifenalter in Runden ist ein Proxy für physischen Verschleiß. Fahrerreaktion, Kraftstoffverbrauch, Gummiaufbau, Verkehr und Reifenstrategie können dieselbe Pace-Änderung verursachen. Die Szenarioantworten sind bedingte Schätzungen und haben keine kausale Interpretation.

Die Intervalle verwenden die absoluten Fehler aus einem oder zwei kompletten, zeitlich späteren Kalibrierrennen. Pro Rennzustand wird ein empirischer 90-%-Radius verwendet, wenn mindestens 20 Fehler vorliegen. Die API gibt die Kalibrierungsanzahl in Rennen an. Runden innerhalb eines Rennens sind abhängig. Beim Wechsel der Strecke, des Reglements oder der Wetterlage kann die tatsächliche Abdeckung deutlich vom Zielwert von 90 % abweichen. Für nicht ausreichend beobachtete Zustände kann ein Intervall fehlen.

## Schnittstelle für Simulation und Replay

```python
from datetime import date, datetime, timedelta, timezone

from f1_strategy.models.lap_prediction import (
    CompletedLap, LapPredictor, RaceState, Scenario, Tyres, Weather,
)

predictor = LapPredictor("workspace/models/lap_time/<version>")
now = datetime(2026, 3, 8, 4, 45, tzinfo=timezone.utc)
# Zeitangaben und Zustandswerte dienen hier nur als Aufrufbeispiel.
state = RaceState(
    season=2026, round=1, event_date=date(2026, 3, 8),
    circuit_id="albert_park", driver_id="russell", team_id="mercedes",
    lap_number=24, as_of=now,
    previous_laps=(CompletedLap(23, 88.4, now - timedelta(seconds=2)),),
    weather=Weather(track_temperature=32.0, rainfall=False),
    weather_available_at=now - timedelta(seconds=30),
    track_state="green", track_available_at=now - timedelta(seconds=8),
)
observed = predictor.predict(state)
alternative = predictor.predict(state, Scenario(tyres=Tyres("HARD", age_laps=8)))
pit_call = predictor.predict(state, Scenario(pit_phase="pit_in"))
```

Die Schnittstelle ist unabhängig vom Anzeige- oder Datenprovider. Ein Replay-Adapter übergibt den gewählten Zeigerstand als UTC-`as_of`, eine stabile Fahrer-ID, die lokale GP-Runde und verfügbare Rohbeobachtungen mit Zeitstempel. Sie weist Beobachtungen mit Zeitstempel gleich oder nach `as_of` und Runden mit Nummer gleich oder größer als die Zielrunde zurück. Die optionalen Fahrer-, Team- und Streckenprioren müssen vor Beginn des Renntages verfügbar gewesen sein. Ein `Scenario` überschreibt ausschließlich explizit gesetzte Annahmen und ändert den beobachteten Zustand nicht.

Die API wählt einen Modell-Snapshot, dessen Training, Kalibrierung und Familienauswahl mindestens drei UTC-Kalendertage vor Wirksamwerden abgeschlossen waren. Ein später trainiertes Modell kann damit ein früheres Rennen nicht beeinflussen. Vor dem frühesten Snapshot steht während eines Rennens die aus bereits gefahrenen Runden berechnete Baseline ohne kalibriertes Intervall zur Verfügung. Beim ersten Rennstart ohne Historie kann eine Prognose fehlen. Der bitemporale Nachweis bei Archivmeldungen endet an den Quellenzeitstempeln. Revisionen und damalige Empfangsverzögerungen sind im Archiv nicht lückenlos rekonstruierbar.

Das Referenzprojekt stellt Wiedergabezeit, Fahrer-Runde, Startnummer, Reifenmerkmale und Streckenzustand bereit. Der künftige Adapter kann diese Begriffe auf `RaceState` abbilden. Für Feature-Eingaben sind die Rohzeitstempel und die jeweils letzte verfügbare Beobachtung maßgeblich. Eine lineare Anzeigeinterpolation kann den nächsten Messpunkt verwenden. Sie gehört ausschließlich in die Anzeige. Eine laufende SC-/VSC-Markierung lässt sich aus einem bis dahin beobachteten Statuswechsel ableiten. Das Replay selbst bleibt eine spätere Integration. [Referenz-Implementierung](https://github.com/IAmTomShaw/f1-race-replay/blob/main/src/f1_data.py)

## Gemessener Backtest vom 12. Dezember 2026

Der lokale Modellbestand umfasst 25.050 Fahrer-Rundenzeilen aus 23 Grands Prix. Ergänzt wurden die Rennsessions 2023/15 und 2023/22, 2024/12, 2024/21 und 2024/24, 2025/4, 2025/12 und 2025/24 sowie 2026/3, 2026/9, 2026/14, 2026/17 und 2026/20. Die übrigen zehn Detailrennen stammen aus dem EDA-Bestand. Der Entwicklungsvergleich verwendet die zeitlich aufsteigenden Rennen vor 2026. Für jeden Entwicklungsfold werden ganze frühere Rennen für Training und Kalibrierung verwendet. Kalibrierrennen sind von den jeweiligen Fits getrennt. Der eingefrorene Test-Snapshot hat 14 Fit- und zwei Kalibrierrennen bis 2025. Der anschließende Deployment-Snapshot ist eine eigene Version innerhalb desselben Releases und darf nur für künftige Rennen genutzt werden.

| Modell | Entwicklungs-MAE je Rennen ohne Wetter | Entwicklungs-MAE je Rennen mit Wetter | Holdout-MAE | Holdout-RMSE |
| --- | ---: | ---: | ---: | ---: |
| Pace-Baseline | 6,56 s | 7,88 s | 4,33 s | 9,29 s |
| Ridge | 14,16 s | 7,02 s | 17,13 s | 20,37 s |
| Gradient Boosting | 10,50 s | 7,31 s | 4,30 s | 7,74 s |
| Begrenztes Boosting | 7,32 s | 7,87 s | 4,68 s | 9,06 s |
| Ausgewählte Pipeline | Baseline | Ridge bei bekanntem Reglement | **4,33 s** | **9,29 s** |

Der unabhängige Test umfasst Suzuka, Madring und Interlagos 2026 mit **3.646 gemessenen Runden**. Die Auswahl fand vor 2026 statt. Die Pipeline nutzt im Test die Baseline für das neue Reglement. Das unbeschränkte Boosting hatte einen etwas niedrigeren gepoolten Testfehler, die Baseline einen etwas niedrigeren MAE bei gleicher Gewichtung jedes Rennens (4,38 s gegenüber 4,39 s). In als gewöhnlich gekennzeichneten Runden lag der MAE der ausgewählten Pipeline bei 3,08 s. Bei gemeldeten Boxenausfahrten ohne vorab bekannte Strategie lag er bei 22,86 s, bei tatsächlichem SC bei 12,46 s. Die Strecken-MAE lagen zwischen 3,58 s am Madring und 5,62 s in Suzuka. Der Fehler bei den im Archiv als Medium markierten Runden lag bei 3,27 s, bei Hard bei 5,15 s. Die Fahreraufschlüsselung steht in der Exportdatei.

**Unsicherheit und Reifenalternativen.** Das nominelle 90-%-Intervall deckte 93,8 % des Holdouts ab und war im Mittel 37,67 s breit. Ein nachträglicher bedingter Reifentest auf 2.835 geeigneten Runden ergab für dieselben Runden 3,17 s MAE ohne Reifenannotation und 3,67 s mit Reifenannotation. Die Intervalle waren mit Annotation schmaler und erreichten dort 90,6 % Abdeckung. Reifenalternativen sind damit als explorative Szenarien nutzbar. Die vorliegende Stichprobe belegt keine allgemeine Verbesserung durch die Reifenkorrektur.

Der Modellordner enthält `backtest_by_race.csv`, `holdout_slices.csv` mit Fahrer-, Strecken-, Mischungs- und Phasenfehlern, `holdout_predictions.csv` und das Manifest. Artefaktversion dieses Laufs ist `f16b6367f311d668`.
