# USGS-Binnengewässer – ausschließlich App

## Datenweg

`usgs_app_sources.py` verwendet die amtliche USGS OGC API **v1**. Zugelassen sind aktuelle kontinuierliche Beobachtungen (Statistikcode 00011) aus USGS-Messorten in den USA mit den Standorttypen ST, LK, ST-CA und ST-DCH. Grundwasser, Labormessungen/Tagesstatistiken, Meeres- und ausdrücklich als Tidegewässer klassifizierte Standorte werden nicht als neue Binnengewässer-Sensoren übernommen.

Parameter: 00010/00011 Wassertemperatur, 00060 Durchfluss, 00065 Pegelhöhe; 00300 gelöster Sauerstoff (mg/l), 00301 Sättigung (%), 63680 Trübung (FNU), 00076/63675 (NTU), 63676 (NTRU). Trübungsmethoden bleiben mit Originaleinheit und Serien-ID erhalten und werden nicht ineinander umgerechnet. Metadaten stammen aus `combined-metadata`, Beobachtungen aus `latest-continuous`. Alle Seiten werden vollständig gelesen; unvollständige Antworten ersetzen keinen letzten gültigen Stand. Neue Messreihen werden über ihre amtliche Serien-ID nachgeladen. Sublocations bleiben getrennt; ansonsten wird die primäre Messreihe bevorzugt. Namen/Koordinaten allein sind kein Beleg für identische Instrumente.

## Eigene Dateien – keine Beimischung in öffentliche Karten

- `assets/data/usgs-app-current.json`: nachvollziehbarer aktueller Import.
- `packets/app-usgs-current.json`: eigener App-Feed.
- `packets/app-usgs/archive/{temperature,level,quality}/…json`: eigene stations-/kanalbezogene Verlaufsdateien.

Die bestehenden `wasserwerte.json`, `pegelkarte.json`, Europa-Dateien und `packets/app-water-current.json` werden vom Importer **nicht** verändert. Der bestehende öffentliche Kartenbau liest die neue USGS-Datei nicht ein. Die App lädt den neuen Feed zusätzlich; die Homepage tut das nicht.

Der unabhängige Workflow `USGS App Binnengewaesser` läuft stündlich, standardmäßig Minute 17. Er testet und sammelt nur diesen Import und speichert nur die separaten App-Dateien. Der bestehende Pages-Publisher kopiert sie mit dem vollständigen Datenangebot; ein fehlgeschlagener USGS-Lauf löst keine zusätzliche Veröffentlichung aus. Kein separater Pages-Deploy nur mit US-Dateien: Der würde das vorhandene Datenangebot entfernen.

## Einheiten, Zeit und Herkunft

Originaleinheiten bleiben im Datenfeed erhalten: `degC`/`degF` werden als °C/°F, `ft` als ft und USGS `ft^3/s` als ft³/s bezeichnet. Die Quelldarstellung steht zusätzlich in `source_unit`; das ist keine Umrechnung. Ein Temperaturwert in °C wird erst in der App für US-Messwerte als °F dargestellt.

Originalmesszeitpunkte werden als dasselbe Zeitinstant mit expliziter UTC-Zeitzone gespeichert. `fetched_at` ist getrennt und wird nicht zum Messzeitpunkt umgedeutet. Vorläufigkeitsstatus, Qualifier und Serien-ID bleiben erhalten. Pegelwerte in ft beziehen sich auf den lokalen Pegelnullpunkt: Das Höhendatum der Geländehöhe wird ausdrücklich **nicht** als Bezug der Pegelbeobachtung ausgegeben. Keine erfundenen Mittel-/Hochwassermarken oder Wassertiefen.

Das neue Archiv beginnt mit den tatsächlich abgefragten Beobachtungen. Stündliche Snapshot-Sammlung ist keine vollständige 15-Minuten-Zeitreihe; es wird kein rückwirkender 30-Tage-Verlauf erfunden. Für die App-Zeiträume reichen **30 Tage**: die ersten sieben Tage höchstens ein echter Messpunkt pro Stunde, ältere Punkte vierstündlich. Das begrenzt Datenvolumen und Speicherbedarf für das große zusätzliche Messnetz. Ein Wechsel von Instrument oder Einheit setzt den betroffenen Verlauf zurück, statt inkompatible Reihen zu mischen. Die bisherigen europäischen Archive werden nicht geändert.

## Betrieb

```sh
python -m unittest discover -s tests -p test_usgs_app.py -v
python usgs_app_sources.py
```

Optional kann `USGS_API_KEY` als GitHub-Actions-Secret für höhere offizielle Abruflimits gesetzt werden. Er wird nur als X-Api-Key-Header an `api.waterdata.usgs.gov` geschickt, niemals in App-Dateien, URLs oder Logs. Ohne Schlüssel ist der Import möglich, soweit das anonyme Kontingent genügt. Bei 429/Serverfehlern wird begrenzt gewartet; bei anhaltenden Fehlern bleibt der letzte Stand erhalten.

Quelle/Nutzung: Die [USGS-API](https://api.waterdata.usgs.gov/ogcapi/v1/) kennzeichnet ihre Daten als Public Domain (US Government work). USGS wird pro Station genannt und verlinkt; keine Zugehörigkeit oder exklusive Eigentümerschaft behaupten. [API-Dokumentation](https://api.waterdata.usgs.gov/docs/ogcapi/), [Abruflimits/API-Key](https://api.waterdata.usgs.gov/docs/ogcapi/keys/).

Die Qualitäts-Verlaufsdatei enthält alle Kanäle gemeinsam; ein neu gespeicherter Parameter darf Durchfluss, Sauerstoff oder Trübung nicht gegenseitig überschreiben. Bei Instrument-/Einheitenwechsel wird nur der betroffene Verlauf neu begonnen. Amtliche Parameterdefinitionen: https://api.waterdata.usgs.gov/ogcapi/v1/collections/parameter-codes
