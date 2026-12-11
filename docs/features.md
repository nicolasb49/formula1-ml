# Feature Engineering für Rennrunden

Die Prognoseeinheit ist eine Fahrerrunde im Grand Prix. Der Prognosezeitpunkt ist der Beginn dieser Runde. Historische Jolpica-Runden haben nur eine Reihenfolge, Zeitvergleiche innerhalb der Session sind auf OpenF1-Runden mit `date_start` beschränkt.

## Reproduzieren und einlesen

```sh
source .venv/bin/activate
python -m pip install -e '.[analysis]'
f1-strategy eda
f1-strategy features
```

Beide Befehle arbeiten offline mit den bereits publizierten Partitionen. Sie geben das Verzeichnis des Exports aus. Der Export enthält ein Manifest mit den Eingabepfaden und einem Fingerabdruck der Implementierung. Gleiche Eingaben und Implementierung verwenden denselben Export. Der Feature-Export listet außerdem die Modellspalten und die Anzahl nichtleerer Werte je Spalte. Die Pipeline veröffentlicht vollständige Ausgaben atomar und hält die Arbeitsbereichssperre während der Verarbeitung. Features und Targets liegen in getrennten Parquet-Verzeichnissen mit Dateien je Saison und Runde. Der gemeinsame eindeutige Schlüssel ist `season, round, driver_id, lap_number`. `date_start` dient der zeitlichen Prüfung und ist aus der Modellmatrix auszuschließen.

## Feature-Vertrag

| Spalte | Definition und Verfügbarkeit |
| --- | --- |
| `season`, `round`, `lap_number`, `circuit_id`, `circuit_layout`, `regulation` | Rennkalender und laufende Rundennummer. Die technischen Epochen sind 2018–2021, 2022–2025 und ab 2026. Binnenänderungen einer Epoche bleiben möglich. |
| `driver_id`, `team_id` | Identitäten aus der gefahrenen Runde bzw. der bereits abgeschlossenen Qualifying-Teilnehmerliste. OpenF1-Startnummern werden pro Wochenende aufgelöst. Eine unzuordenbare Nummer erhält eine rennlokale ID und ein leeres Team. |
| `driver_recent_finish_fraction`, `team_recent_finish_fraction` | Mittelwert aus bis zu fünf früheren Klassifikationen derselben technischen Epoche. Relative Position `(Position − 1) / (Anzahl Ergebniszeilen − 1)`, 0 steht für den Sieger. Beim Team zählt zuerst der Mittelwert seiner Teilnehmer pro Rennen. Die aktuelle Runde im Kalender und Ereignisse mit weniger als drei UTC-Kalendertagen Abstand sind ausgeschlossen. |
| `driver_recent_starts`, `team_recent_starts` | Zahl der in die jeweilige Formkennzahl eingegangenen Wochenenden, einschließlich klassifizierter DNS, falls in der Quellantwort enthalten. Kein Rückgriff auf das frühere Reglement bei einem Neustart. |
| `circuit_prior_quali_s`, `circuit_prior_visits` | Median und Anzahl der bis zu fünf früheren schnellsten verfügbaren Qualifying-Zeiten an dieser Strecke in derselben Epoche und im selben bekannten Layout. Es gilt dieselbe Kalenderfrist. Sie sind ein grober Pace- und Streckenproxy. |
| `last_lap_time_s`, `mean_last_3_lap_time_s`, `prior_lap_count` | Letzte messbare Rundenzeit, Mittel der bis zu drei letzten und Anzahl der bekannten früheren Runden. Bei OpenF1 muss geschätztes Ende `date_start + lap_duration` strikt vor Rundenstart minus fünf Sekunden liegen. Zusätzlich muss die Rundennummer kleiner sein. Jolpica nutzt Runden bis einschließlich `n−2` nach Reihenfolge. |
| `prior_position`, `prior_position_gain` | Bei Jolpica letzte unter derselben Regel bekannte Position und Gewinn gegenüber der davorliegenden unmittelbar aufeinanderfolgenden Runde. Positive Werte sind Verbesserungen. |
| `crossing_gap_s` | Zeit seit dem Start derselben Rundennummer durch einen anderen Fahrer mit mehr als fünf und höchstens zehn Sekunden Abstand. In der EDA sind auch kürzere Abstände enthalten. Der OpenF1-Rundenstart ist näherungsweise. Der Vergleich eignet sich als Verkehrsnäherung an der Linie und enthält keine Momentaufnahme der Rennposition. |
| `air_temperature`, `track_temperature`, `humidity`, `rainfall`, `wind_speed`, `weather_age_s` | Letzte gemeldete Wettermessung mit mehr als fünf Sekunden und höchstens fünf Minuten Abstand zum Zielrundenstart. Temperaturen sind in °C, bei Wind bleibt die Quelleneinheit erhalten. |
| `last_control_signal`, `control_age_s` | Letzte klassifizierte Rennkontrollmeldung strikt vor Rundenstart minus fünf Sekunden, samt Alter der Meldung in Sekunden. Das Signal beschreibt eine Meldung und kann veraltet sein. |
| `compound`, `tyre_age_at_start`, `stint_lap` | Optionaler Reifenzustand unmittelbar vor der Zielrunde. Ohne unabhängig zeitgestempelten Feed bleiben alle drei Spalten leer. |

Die FIA führte 2022 eine neue Fahrzeuggeneration ein. Ab 2026 ändern sich unter anderem Antrieb, Aerodynamik und Reifendimensionen. Saison und Rundennummer bleiben zusätzlich erhalten, damit Test und Modell Änderungen innerhalb derselben Epoche abbilden können. Der Layoutschlüssel trennt die belegten Umbauten in Albert Park (2022) und Yas Marina (2021). Für weitere Strecken nutzt er den Streckenschlüssel der Quelle. Team-IDs folgen der Quelle. Historien verschiedener Konstrukteur-IDs werden nicht zusammengelegt. [FIA 2022](https://www.fia.com/news/world-motor-sport-council-approves-f1-2026-power-unit-regulations-and-updated-2022-2023) · [FIA 2026](https://www.fia.com/news/f1s-new-era-everything-you-need-know-about-how-fia-making-formula-1-more-competitive-more) · [Albert Park](https://www.formula1.com/en/latest/article/strategy-guide-what-are-the-possible-race-strategies-for-the-2022-australian.4KsNMa36KJ6paJae6d0XFQ) · [Yas Marina](https://www.formula1.com/en/latest/article/onboard-check-out-the-abu-dhabi-track-changes-for-2021.7ofY0q6TmM7Czj2KoHzmdp)

### Reifenzustand und Einsatz in der Simulation

`f1-strategy features --tyre-state feed.parquet` erwartet zusätzlich zum Rundenschlüssel `available_at` mit Zeitzone, `compound`, `tyre_age_at_start` in Runden und `stint_lap` ab 1. Pro Runde gilt der letzte tatsächlich vor Rundenbeginn verfügbare Eintrag. Gleiche und spätere Zeitstempel sind ausgeschlossen. Die Angabe muss den Zeitpunkt der Verfügbarkeit dokumentieren. Eine aus nachträglichen Stintgrenzen abgeleitete Zeit genügt dafür nicht. In einer Simulation kann der bekannte oder gewählte aktuelle Reifen den gleichen Datenvertrag erfüllen.

### Zielwerte und Trennung

| Ziel | Definition |
| --- | --- |
| `lap_time_s` | Veröffentlichte Dauer der Zielrunde in Sekunden, falls positiv und vorhanden. |
| `lap_delta_vs_previous_s` | Differenz zur direkt vorherigen gemessenen Runde desselben Fahrers. |
| `same_stint_lap_delta_s` | Dieselbe Differenz für zwei benachbarte Runden desselben archivierten Stints, die den EDA-Filter für Start-, Boxen- und auffällig langsame Runden bestehen. Das ist eine Netto-Pace-Differenz unter realen Rennbedingungen. Kraftstoff, Verkehr und Reifenaufwärmung sind darin enthalten. |
| `pit_on_lap` | Ob für die Runde ein Stopp gemeldet wurde, sofern eine Stoppquelle mit passendem Fahrerschlüssel verfügbar ist. Eine vollständig fehlende Stoppquelle ergibt Nullwerte. |

Rennresultate des aktuellen Wochenendes, Zielrundenzeit und -sektoren, aktuelle Boxenstoppinformation, Stintlänge, Stintende und zukünftiges Wetter bleiben außerhalb der Modellmatrix. Die retrospektive Auswahl für eines der Ziele verändert weder die Feature-Zeilen noch die Zielrundenzeit. Trainiere und prüfe auf chronologisch getrennten **ganzen Rennwochenenden**. Eine mögliche Aufteilung ist Training bis 2024, Validierung 2025 und ein separater Reglementwechsel-Test 2026. Skalierung, Imputation und kategoriale Kodierung werden jeweils nur am Trainingszeitraum gelernt. Für den Reglementwechsel sind Fehler und verfügbare Feature-Abdeckung separat auszuwerten.

### Nachweisgrenze der historischen Daten

Die Archive speichern nicht für jeden Datensatz den ersten Veröffentlichungszeitpunkt oder frühere Revisionen. Wetter und Rennkontrolle nutzen die Quellzeit mit Puffer, die Abschlusszeit früherer OpenF1-Runden ist geschätzt. Jolpica-Klassifikationen nutzen das Renndatum mit Kalenderfrist. Das verhindert Look-ahead über beobachtete Rennereignisse und bekannte nachträgliche Felder. Spätere Korrekturen und Verzögerungen im damaligen Feed lassen sich mit diesem Bestand nicht auditieren. Für einen Replay exakt nach Empfangszeit werden historische Empfangsprotokolle benötigt.
