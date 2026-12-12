# Reifenalter und Pace im Trockenstint

Das Modell schätzt, um wie viele Sekunden sich die Rundenzeit ab einer Referenzrunde verändert, wenn der Fahrer auf demselben Reifensatz bleibt. Die Ausgabe trennt den geschätzten Alterseffekt des Reifens vom Rennfortschrittseffekt. Reifenoberfläche, Profildicke, Temperatur im Reifen und Tankfüllung werden in den vorliegenden Daten nicht direkt gemessen.

## Schätzung und Kontrolle gegen Leakage

- Der Trainer verwendet die bestehende Rundenzeitpipeline für Fahrerrunden, Rennkontrolle und Wetter zum Rundenbeginn. Die archivierten Stintgrenzen ordnen gemessene Runden einem Reifensatz zu und prüfen die Zielbeobachtungen im Backtest. Die Laufzeitprognose erhält ihre Reifenmischung, ihr Alter und die laufende Stintrunde vom Aufrufer. Sie verwendet keine später bekannte Stintlänge, Boxenstopprunde oder Zielrundenzeit.
- In einer einzelnen Stintsequenz steigen Rennrunde und Reifenalter gleichzeitig. Deshalb vergleicht der Fit mehrere Stints desselben Fahrers im selben Rennen. Nach unterschiedlich frühen Reifenwechseln liegt nahezu derselbe Reifenalterbereich bei unterschiedlichen Rennrunden. Feste Fahrer-Renn-Effekte absorbieren konstante Unterschiede in Auto und Fahrerpace. Mischungsniveau und Streckentemperatur gehen als Kontrollgrößen ein.
- Die robuste, regularisierte Regression verlangt einen nichtpositiven Rennfortschrittseffekt und nichtnegative Alterungsraten. Die lineare Variante nutzt eine gemeinsame Alterungsrate. Die stückweise Variante lernt getrennte Raten für Soft, Medium und Hard in den Bereichen bis 12, 12–24 und ab 24 Reifenrunden. Für beide Varianten ist der Kraftstoffproxy die Rennrundennummer, ohne Skalierung an einer später beobachteten Renndistanz.
- Verwertet werden trockene Slick-Stints ab der dritten Stintrunde. Ausgeschlossen werden unter anderem Boxenrunden, deutliche Ausreißer und bekannte Neutralisierungen. Ein nicht ausdrücklich neutralisierter Archivzustand kann in den Trainingsdaten trotzdem unklar sein. Der Vergleich verwendet nur zusammenhängende Folgen beobachteter Runden auf demselben Satz. Zeitweise nasse oder nicht vermessene Phasen, abbrechende Stints sowie Reifenalter außerhalb des trainierten Bereichs begrenzen die Testabdeckung.

Der geschätzte Rennfortschrittseffekt beträgt **−0,063 Sekunden pro Rennrunde**. Beim Weglassen jeweils eines Trainingsrennens lag er zwischen **−0,0644 und −0,0601 s**. Die frühe Alterungsrate beträgt für Soft **+0,106 s pro Reifenrunde**, für Medium **+0,073 s** und für Hard **+0,081 s**. Diese Werte zeigen die Aufteilung unter den Modellannahmen. Zeitabhängige Faktoren wie Streckenentwicklung, Reifenmanagement, Verkehr und Betriebsmodi können in beiden Komponenten stecken. Auch der Zeitpunkt eines Reifenwechsels hängt von der Strategie und der tatsächlichen Pace ab.

## Backtest

Trainings-, Auswahl-, Kalibrierungs- und Testgrenzen liegen zwischen vollständigen Rennwochenenden. Die Modellauswahl verwendete zwei frühere Rennwochenenden im chronologischen Entwicklungsvergleich. Der finale Fit enthält 5.958 geeignete Runden von sieben Rennen. Zwei weitere Rennen von 2025 kalibrierten die Intervalle. Der Holdout enthält alle sieben lokal vorhandenen Detailrennen von 2026 mit insgesamt 8.173 Rundenzeilen. Darunter waren 6.315 für die Auswahl der trockenen Abschnitte geeignet. Auf **16.583 von 17.533** möglichen Stintpaaren lagen Alter und Horizont in der trainierten Abdeckung. Dasselbe Paarinventar gilt für die Modellvergleiche.

Der Zielwert ist die gemessene Differenz zwischen späterer Runde und Referenzrunde. Das 90-%-Intervall wird je Horizont aus den absoluten Fehlern der Kalibrierrennen geschätzt. Die Testabdeckung lag insgesamt bei **82,6 %**. Mehrere Paare können dieselben Runden enthalten.

| Modell | MAE | RMSE |
| --- | ---: | ---: |
| Konstante Pace | **0,648 s** | **1,099 s** |
| Nur Rennfortschritt | 0,672 s | 1,110 s |
| Geschätzter Verschleiß und Rennfortschritt | 0,658 s | 1,115 s |

Beim gemeinsamen Modell liegen die MAEs bei **0,486 s** nach einer Runde, **0,656 s** nach drei, **0,746 s** nach fünf und **0,932 s** nach zehn Runden. Die prognostizierte Alterung verbessert den MAE gegenüber dem Rennfortschritt allein. Die konstante Pace bleibt in diesem Test die stärkere allgemeine Referenz. Die Reifenprognose ist deshalb eine ausdrücklich aufrufbare Szenariorechnung. Die vorhandene Rundenzeitpipeline bleibt der Standard für Einzelrundenprognosen.

Die Holdout-Rennen fallen in das Reglement 2026, während die trainierten Verläufe aus 2023–2025 stammen. Eingeschränkte Übertragbarkeit und die gemessene Unterabdeckung der Intervalle sind für Strategieentscheidungen relevant.

## Reproduzieren und in der Simulation verwenden

```sh
python -m pip install -e '.[ml]'
f1-strategy train-tyres --holdout-year 2026
```

Der lokale Release enthält das JSON-Manifest, Auswahlmetriken, Holdout-Prognosen, Fehler nach Horizont, Strecke und Mischung, Abdeckung je Rennen und die Sensitivitätsanalyse. Die Artefaktversion dieses Laufs ist `04da63dfa28d536f`.

```python
from f1_strategy.models.lap_prediction import LapPredictor, Scenario, Tyres, Weather
from f1_strategy.models.tyre_wear import TyreWearPredictor

lap_model = LapPredictor("workspace/models/lap_time/f16b6367f311d668")
wear_model = TyreWearPredictor("workspace/models/tyre_wear/04da63dfa28d536f", lap_model)
# state ist ein RaceState vom Referenzrundenbeginn.
scenario = Scenario(tyres=Tyres("HARD", age_laps=8), weather=Weather(rainfall=False),
                    track_state="green")
result = wear_model.predict(state, laps_ahead=5, stint_lap=6, scenario=scenario)
```

Die optionale Rundenzeitreferenz wird einmal am Start des Szenarios abgefragt. Für die spätere Runde wird die geschätzte Pace-Änderung addiert. Die Grenzen `lower_delta_s` und `upper_delta_s` gehören zur Änderung in Sekunden. Sie enthalten keine kombinierte Unsicherheit für die absolute Rundenzeit. Der Modellstand muss vor dem Rennwochenende verfügbar sein. Grüne, trockene Bedingungen und ein gleichbleibender Reifensatz werden für den Horizont vorausgesetzt. [Rundenzeitvertrag](rundenzeitmodell.md)
