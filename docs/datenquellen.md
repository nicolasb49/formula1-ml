# Datenquellen und Abdeckung

Die Pipeline unterscheidet den vom Anbieter dokumentierten Zeitraum, die Antwort einer konkreten Session und den lokal veröffentlichten Bestand. Die aktuellen lokalen Angaben liefert `f1-strategy coverage --fields`. Der Bericht liest dafür die Parquet-Statistik offline und zählt Spalten ohne Statistik direkt in der Datei. `ok` bezeichnet einen erfolgreich geprüften Datensatz. Einzelne Messkanäle können trotzdem fehlen. `empty` bedeutet, dass die Quelle keine Beobachtungen geliefert hat oder die Session nicht zugeordnet werden konnte. `partial` nennt die ausgeschlossenen ungültigen Stints samt Fahrer, Stintnummer und Rundenbereich. Die übrigen Beobachtungen sind nutzbar. Bei `error` steht der Grund im Bericht. Wenn weiterhin Zeilen lokal vorhanden sind, stammen sie aus dem vorherigen erfolgreichen Abruf.

| Quelle und Einsatz | Erfasste Daten | Abdeckung und Grenzen |
| --- | --- | --- |
| Jolpica, alle Jahre ab 2018 | Kalender, Strecke mit Ort und Koordinaten, Fahrer, Teams, Rennergebnis mit Status, Startplatz, Punkten und Ergebniszeit sowie Qualifying mit Q1–Q3 | Autoritative Zuordnung im Projekt über Saison, Runde, Fahrer-ID und Konstrukteur-ID. Ausgeschiedene Fahrer und nicht erreichte Qualifying-Segmente können Zeitlücken haben. Die Ergebniszeit kann bei Verfolgern ein Rückstand sein. [API-Dokumentation](https://github.com/jolpica/jolpica-f1/blob/main/docs/README.md) |
| Jolpica, Rennrunden 2018–2022 und Ersatzquelle ab 2023 | Rundenzeit in Sekunden, Position, Stopnummer, Runde, lokale Stoppzeit und originale Dauerangabe | Der Rundenendpunkt zählt Fahrerbeobachtungen und kann eine Runde auf zwei Seiten aufteilen. Boxenstopps benötigen Saison und Runde. Sektorzeiten, Wetter, Reifen und Fahrzeugkanäle fehlen hier. [Runden](https://github.com/jolpica/jolpica-f1/blob/main/docs/endpoints/laps.md) · [Boxenstopps](https://github.com/jolpica/jolpica-f1/blob/main/docs/endpoints/pitstops.md) |
| OpenF1, abgeschlossene Rennen und Qualifyings ab 2023 | Runden- und Sektorzeiten in Sekunden, Reifenmischung, Reifenalter zu Stintbeginn, Start- und Endrunde, Boxenstopps, Wetter und Race Control | Öffentliches historisches API. Echtzeitdaten erfordern ein Bezahlabo. Rennen werden über das UTC-Renndatum und Qualifyings über den gemeinsamen `meeting_key` zugeordnet. Bei mehrdeutiger Zuordnung wird die Lücke protokolliert. Der Umfang hängt von Session und Jahr ab. [OpenF1-Endpunkte und Zugang](https://openf1.org/docs/) |
| OpenF1, optionale Fahrzeugtelemetrie | Originale zeitgestempelte `car_data`-Samples mit Startnummer, Geschwindigkeit, Drehzahl, Gang, Gas, Bremse und DRS, soweit gemeldet | Eine Abfrage je Session und Fahrer. Zeitstempel in UTC, Geschwindigkeit in km/h. Unterschiedliche Abtastraten und Nullwerte bleiben erhalten. [OpenF1-Fahrzeugkanäle](https://openf1.org/docs/#car-data) |
| FastF1, optionales Archiv 2018–2022 | Sektorzeiten, Reifenmischung, Reifenalter und Stint pro Runde, Qualifying-Rundenzeiten, Wetter, Strecken- und Sessionstatus sowie optionale Fahrzeugtelemetrie | Timingdaten sind ab 2018 dokumentiert. FastF1 3.10 benötigt für die meisten Archivdaten einen aktiven F1-TV-Zugang. Der Abruf in Melbourne 2018 lieferte ohne Anmeldung den Kalender und die Teilnehmer, aber keine verwertbaren Timing-, Wetter- oder Telemetriedaten. Der öffentliche Import nutzt für die Rennrunden dieser Jahre Jolpica. [Datenreferenz](https://github.com/theOehrly/Fast-F1/blob/main/docs/data_reference/index.rst) · [Zugangsbedingungen](https://github.com/theOehrly/Fast-F1/blob/main/docs/api_reference/accounts_auth.rst) |

## Interpretation und bekannte Lücken

- Die Sessiontypen sind Grand-Prix-Rennen und reguläres Qualifying. Trainings, Tests, Sprint und Sprint-Qualifying liegen außerhalb dieses Imports.
- Für 2018–2022 sind Fahrer in den öffentlichen Runden über `driver_id` mit der Klassifikation verknüpft. Bei FastF1 und OpenF1 gilt die Startnummer **innerhalb der Session**. Die passende Startnummer findet sich in der Klassifikation der betreffenden Saison und Runde. Teamwechsel werden pro Ergebnis gespeichert. Die Parquet-Kompression nutzt wiederholte Zeichenfolgen innerhalb einer Datei.
- OpenF1 liefert das Reifenalter zu Stintbeginn in Runden. FastF1 liefert `TyreLife` pro Runde nach der Aufbereitung der Bibliothek. Für FastF1 bleiben nicht identifizierte Mischungen und zugehörige Stint-/Altersangaben leer. Von FastF1 erzeugte Ersatzrunden werden verworfen. Fahrzeugtelemetrie verwendet ausschließlich als `car` gekennzeichnete Samples ohne eigenes Resampling. Archivzeiten in `Sector*Time` und `Time` bleiben Zeitdifferenzen gemäß FastF1-Schema.
- Race-Control-Meldungen enthalten Originaltext, UTC-Zeit und gegebenenfalls Flagge, Geltungsbereich, Fahrer und Runde. `signal` markiert explizite SC-/VSC-Einsätze, Endankündigungen, streckenweite rote Flaggen und gemeldete Unterbrechungen oder Wiederaufnahmen. Eine Meldung wie „SAFETY CAR IN THIS LAP“ kündigt das Ende an. Der genaue Freigabezeitpunkt kann fehlen und bleibt offen. FastF1 liefert bei Zugriff die gemeldeten Statuswechsel auf der Session-Zeitachse.
- Eine Boxengassendurchfahrt und der stationäre Reifenwechsel haben unterschiedliche Dauern. OpenF1-Felder `lane_duration`, `stop_duration` und das ältere `pit_duration` bleiben getrennt. Bei Jolpica wird die Dauer im Quellformat gespeichert.
- HTTP 401/403, Netzwerkfehler und inkonsistente Antworten erscheinen als Fehler. Die bestätigte OpenF1-Antwort „No results found.“ wird als leere Partition behandelt. HTTP 429 kam bei der Prüfung beider öffentlichen APIs vor. Jolpica veröffentlicht sowohl ein kurzfristiges als auch ein stündliches Abruflimit. [Jolpica-Abrufgrenzen](https://github.com/jolpica/jolpica-f1/blob/main/docs/rate_limits.md)

## Gemessener lokaler Bestand am 11. Dezember 2026

Der Erstimport hat für jedes der 196 im Jolpica-Kalender enthaltenen Rennwochenenden beide Klassifikationen gefunden. Die Zahlen sind Ergebniszeilen je Fahrer. DNS, Rückzüge und Disqualifikationen können in der Klassifikation enthalten sein.

| Saison | Rennwochenenden | Renn-Ergebniszeilen | Qualifying-Ergebniszeilen |
| --- | ---: | ---: | ---: |
| 2018 | 21 | 420 | 420 |
| 2019 | 21 | 420 | 418 |
| 2020 | 17 | 340 | 340 |
| 2021 | 22 | 440 | 439 |
| 2022 | 22 | 440 | 440 |
| 2023 | 22 | 440 | 440 |
| 2024 | 24 | 479 | 479 |
| 2025 | 24 | 479 | 479 |
| 2026 | 23 | 506 | 501 |
| **Gesamt** | **196** | **3.964** | **3.956** |

In Melbourne 2018 lieferte Jolpica 937 Fahrer-Rundenzeiten und 20 Boxenstopps. In Abu Dhabi 2026 lieferte OpenF1 für das Rennen 1.157 Rundenzeilen, 58 Stints, 36 Boxenstopps, 151 Wettermessungen und 163 Rennkontrollmeldungen. Vier Meldungen kennzeichnen zwei VSC-Einsätze und ihre Endankündigungen. Für Startnummer 1 liegen 33.424 Telemetrie-Samples im Rennen und 18.084 im Qualifying vor.

Die Abdeckung innerhalb einer Partition variiert. Von den 1.157 Rennrunden in Abu Dhabi haben 1.154 eine Rundenzeit und 1.149 einen ersten Sektor. Der DRS-Kanal enthält für Startnummer 1 im Rennen null beobachtete Werte. Es werden ausschließlich gemeldete Werte gespeichert.

Der lokale Detailimport umfasst die Saisonauftakte 2018–2026 und zusätzlich das Finale 2026. Für weitere Wochenenden lassen sich die Details mit `f1-strategy sync` nachladen. Folgende Zahlen beziehen sich jeweils auf das erste Rennen der Saison:

| Saison | Rundenzeilen | Gemeldete Boxenstopps | Gültige OpenF1-Stints | Wettermessungen |
| --- | ---: | ---: | ---: | ---: |
| 2018 | 937 | 20 | – | – |
| 2019 | 1.038 | 22 | – | – |
| 2020 | 1.140 | 38 | – | – |
| 2021 | 1.026 | 40 | – | – |
| 2022 | 1.123 | 58 | – | – |
| 2023 | 1.058 | 50 | 70 | 161 |
| 2024 | 1.129 | 43 | 63 | 157 |
| 2025 | 928 | 82 | 101 | 178 |
| 2026 | 1.008 | 26 | 53 | 148 |

Die Striche kennzeichnen fehlende lokale Abdeckung. Für Bahrain 2023 meldete OpenF1 keine Boxenstopps, Jolpica lieferte 50 für das Rennen. Für das Qualifying in Bahrain 2023 und Melbourne 2026 blieb die OpenF1-Boxenstoppabfrage leer. In Melbourne 2025 hatten fünf gemeldete Rennstints eine Endrunde vor der Startrunde. Die 101 gültigen Stints sind veröffentlicht, die fünf Ausschlüsse mit ihren Originalrunden im lokalen Katalog dokumentiert.
