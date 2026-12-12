# Rennsimulation und Boxenstrategien

Die Simulation vergleicht die Zeit eines Fahrers von einer gewählten Rennrunde bis zu einer vorgegebenen Zielrunde. Sie unterstützt freie Mehrstopp-Pläne und einen Suchlauf über alle Ein-Stopp-Kombinationen eines Rundenfensters. Jeder Vergleich verwendet denselben Startzustand und dieselben Modellversionen.

## Strategien vergleichen

```sh
f1-strategy simulate-race \
  --lap-model workspace/models/lap_time/f16b6367f311d668 \
  --tyre-model workspace/models/tyre_wear/04da63dfa28d536f \
  --season 2026 --round 3 --driver russell --start-lap 6 --finish-lap 53 \
  --strategy 'gemeldet=21:HARD' --strategy 'zwei=16:HARD,36:MEDIUM' \
  --one-stop 17:26:HARD,MEDIUM,SOFT --include-laps
```

`21:HARD` setzt den Stopp ans Ende von Runde 21. Der alte Satz fährt die Einfahrtsrunde, der Hard beginnt Runde 22 mit Alter null. Ein optionales drittes Feld setzt das Alter eines benutzten Satzes. Mehrere Stopps stehen in aufsteigender Reihenfolge. Die Ausgabe enthält Restzeit, Abstand zur schnellsten Variante, Boxenverlust sowie auf Wunsch die Zeit- und Reifenentwicklung jeder Runde. Abgelehnte Varianten nennen den Grund, etwa eine zu lange Soft-Nutzung.

Optionale Neutralisierungen sind gemeinsame Szenarioannahmen. `--neutralization 21:22:SC:0.6` setzt SC für Runden 21 und 22 und reduziert den modellierten Boxenverlustanteil auf den betroffenen Runden auf 60 %. Der Faktor ist eine Eingabe für die Sensitivitätsanalyse. Die Simulation berechnet keine Eintrittswahrscheinlichkeit für SC oder VSC. Wetter bleibt im Szenario konstant trocken.

| Suzuka 2026, George Russell, ab Runde 6 | Schnellste geprüfte Variante | Gemeldeter Stopp Runde 21 | Zwei Stopps in Runde 16 und 36 |
| --- | --- | ---: | ---: |
| Grün durchgehend | Runde 22 auf Hard | +0,05 s | +5,43 s |
| Angenommener SC in Runde 21–22, Boxenfaktor 0,6 | Runde 21 auf Hard | +0,00 s | +14,37 s |

Die Ränge beziehen sich auf die gewählten Pläne und Annahmen. Der Grüneffekt von 0,05 s liegt weit unter dem im Backtest beobachteten Rundenfehler.

## Modelle und Prognosezeitpunkt

`f1_strategy.simulation.strategy.RaceSimulator` nimmt einen `RaceState` und einen Modellstand je Modell entgegen. Wiederholte `.run(Strategy(...))`-Aufrufe vergleichen Pläne ohne Änderung des Startzustands. In Runde 1 kann in der Python-Schnittstelle auch der Startsatz variiert werden. Ab Runde 2 ist der montierte Satz vorgegeben.

- Das Rundenzeitmodell liefert die Ausgangspace, einen Mischungsunterschied bei gleichem Referenzalter und die Zuschläge für Start, Ein- und Ausfahrt. Die Boxenverluste werden genau einmal je Ein- und Ausfahrtsrunde addiert. Die gemeldete Boxengassendauer kommt nicht zusätzlich hinzu.
- Das Reifenmodell liefert die Alterungskurve und den Rennfortschrittseffekt als Kraftstoffproxy. Die Simulation verwendet Änderungen relativ zum Startsatz. Das Reifenalter läuft mit jeder gefahrenen Runde weiter und wird beim Reifenwechsel auf das Alter des neuen Satzes gesetzt. Unterhalb des trainierten Mindestalters bleibt die Kurve konstant. Bei einem Alter über der Modellabdeckung wird die Strategie abgelehnt.
- Die Rennzustandsabfrage und die Modellwahl erfolgen zum Startzeitpunkt. Für den historischen Startzustand werden früher abgeschlossene Runden und Wettermessungen mit Zeitpuffer verwendet. Der montierte Reifensatz ist eine ausdrücklich bedingte Eingabe aus dem Archiv. Die Quelle bewahrt dessen ersten Empfangszeitpunkt nicht auf. Spätere Stintgrenzen, Rundenzeiten oder Rennkontrollmeldungen fließen nicht in die Modellabfrage ein.
- Die Ausgabe enthält Zeiten für einen Fahrer. Rennposition, Gegnerreaktionen, Verkehr, zwingende Reifenregeln, Wechselaufwärmung im Detail, Regen und rote Flaggen liegen außerhalb der Modellabdeckung. Die Simulation liefert deterministische Szenariopunkte, da die zugrunde liegenden Rundenintervalle keine kalibrierten Rennzeitintervalle ergeben.

## Historische Validierung

```sh
f1-strategy validate-strategies \
  --lap-model workspace/models/lap_time/f16b6367f311d668 \
  --tyre-model workspace/models/tyre_wear/04da63dfa28d536f \
  --season 2026 --start-lap 6 \
  --event 1:58 --event 3:53 --event 9:52 \
  --event 14:57 --event 17:62 --event 23:58
```

Der Befehl nimmt die angesetzte Renndistanz ausdrücklich entgegen. Zur Prüfung ab dem Start dient derselbe Befehl mit `--start-lap 1`. Für jedes Fahrerfenster wird der gemeldete Reifen- und Boxenplan als fest vorgegebenes Szenario nachgerechnet. Eine gemessene Zeit existiert nur für diesen Plan. Deshalb werden für alternative Stopprunden keine historischen Zielzeiten oder Erfolgsquoten abgeleitet. Unvollständige Fahrerfenster, Abweichungen zwischen Boxenliste und Stintwechseln und zu alte Reifensätze erscheinen mit Ausschlussgrund im Manifest. Australien lieferte in dieser Auswahl kein vollständiges, mit dem Stintplan konsistentes Fenster. [Offizielle Distanzen: Australien](https://www.formula1.com/en/racing/2026/australia) · [Japan](https://www.formula1.com/en/racing/2026/japan) · [Großbritannien](https://www.formula1.com/en/racing/2026/great-britain) · [Spanien](https://www.formula1.com/en/racing/2026/spain) · [Singapur](https://www.formula1.com/en/racing/2026/singapore) · [Abu Dhabi](https://www.formula1.com/en/racing/2026/united-arab-emirates)

Beide Läufe nutzten vor 2026 verfügbare Modellstände und jeweils 52 Fahrerfenster aus fünf Rennen. Die trockene Grünannahme bleibt im historischen Nachlauf für den gesamten Prognosehorizont bestehen. Die tatsächliche Rennkontrolle dient zur nachträglichen Schichtung der Fehler. Die Vergleichsbaseline hält die Pace ohne Mischungs-, Reifenalter- und Kraftstoffänderungen konstant und behält dieselben Start- und Boxenzuschläge.

| Historischer Nachlauf | Ab Start | Ab Runde 6 |
| --- | ---: | ---: |
| Ausgewertete Runden | 2.834 | 2.574 |
| MAE pro Runde, alle Phasen | 6,56 s | 5,21 s |
| MAE pro Runde, bestätigte trockene Grünphase | 3,83 s | 1,04 s |
| MAE der konstanten Pace, bestätigte Grünphase | 3,80 s | 0,97 s |
| MAE der Boxenrunden in bestätigter Grünphase | 5,09 s (20 Runden) | 1,71 s (18 Runden) |
| MAE der gesamten beobachteten Zeit ab Prognosestart | 348,72 s | 213,45 s |
| MAE der konstanten Pace über dieselbe Distanz | 305,70 s | 200,26 s |

Über die gesamte Distanz schlagen unter anderem nicht angenommene Neutralisierungen und Fehler in der Ausgangspace zu Buche. Der Nachlauf zeigt bislang keinen Vorteil der dynamischen Pace gegenüber der konstanten Vergleichsbasis. Die Simulation eignet sich damit zum Vergleich von Annahmen und zur Sensitivitätsanalyse. Die vorhergesagten Abstände sind keine belastbaren Zeitgewinne.

Die CSVs und Modellversionen der beiden Läufe liegen lokal unter `workspace/simulation/validation/d41f62330f41fe70` und `workspace/simulation/validation/d4d5e1192f8c2016`.
