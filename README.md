# PetriKlar Sensordaten

Dieses öffentliche Repository aktualisiert die von PetriKlar verwendeten
amtlichen Wasser- und Pegeldaten. Es enthält keine Nutzer-, Fang- oder
Angelplatzdaten und keine Zugangsdaten.

## Öffentliche Datendateien

- `wasserwerte.json` – aktueller konsolidierter Stationsstand
- `wassertemperatur_verlauf.json` – ausgedünnter Temperaturverlauf
- `temperatur_zusatz.json` – ergänzende Temperaturen für die Kartenflüsse

Die Herkunft und der Messzeitpunkt werden an den jeweiligen Datensätzen
ausgewiesen. Die Werte werden unverändert beziehungsweise technisch
vereinheitlicht bereitgestellt; Aktualität und Vollständigkeit sind nicht
garantiert.


## Temperaturkarte (ab 26.08.2026)

`temperatur_zusatz.json` ergänzt PEGELONLINE-, LUBW-NIZ- und HLNUG-Temperaturen für die Kartenflüsse. `temperature_sources.py` lädt sie mit Zeitlimits und höchstens vier parallelen Abrufen. Das 4-Stunden-Archiv (Schema 2) behält die tatsächliche Messzeit in `t` und die Slotzeit getrennt in `slot`; ältere ungenaue Zeitstempel werden als `legacy_4h` gekennzeichnet. Keine Werte ohne ursprüngliche Messzeit künstlich aktualisieren.

Tests: `python -m unittest discover -s tests -v`

## Meeresbojen (04.12.2026)

`marine_public_buoys.py` ergänzt die BSH-MARNET-Stationen um die offenen
Meerwassertemperaturen des [Irish Marine Institute](https://erddap.marine.ie/erddap/info/IWBNetwork/index.html)
(ERDDAP, CC BY 4.0), des [Finnish Meteorological Institute](https://en.ilmatieteenlaitos.fi/open-data-manual-wfs-examples-and-guidelines)
(WFS, CC BY 4.0) und des [SMHI](https://opendata.smhi.se/ocobs/resources/parameter)
(Ocean Observations API). Der stündliche Messwerte-Lauf fragt jede Quelle einmal
ab und bewahrt die Original-Messzeit. Nur Werte aus den letzten 24 Stunden
werden aufgenommen; Archivstandorte, Fähren, Hafen- und Fjordstationen sowie
SMHI-Qualitätskennzeichen Y bleiben ausgeschlossen. Ungeprüfte SMHI-Werte (O)
werden als vorläufig markiert. Irische und finnische Daten sind offiziell als
Oberflächentemperatur beschrieben; weil keine exakte Messtiefe vorliegt, wird
keine erfunden. Die Meereskarte verwendet für diese Quellen einen erweiterten
Natural-Earth-Ozean-/Landmaskenausschnitt über Europa und färbt niemals Land.

### Weitere Messnetze (06.12.2026)

- [NOAA/NDBC – Met Office](https://www.ndbc.noaa.gov/data/latest_obs/latest_obs.txt):
  aktuelles Bulletin für verifizierte verankerte Bojen und Feuerschiffe im
  Nordostatlantik, Ärmelkanal und an der südlichen Nordsee. WTMP,
  Originalzeit in UTC, keine mobilen Plattformen. Vorläufige Daten.
- [OGS ERDDAP](https://nodc.ogs.it/erddap/info/index.html):
  E2M3A in der Südadria (CTD SBE37O, 2 m) und MAMBO 2–4 bei frischen
  oberflächennahen Messungen. Nur gemessene Temperatur und QC 1/2.
  MALO 1–4 sind Lagunenbojen und färben die Adria nicht.
- [Arpae Emilia-Romagna](https://www.arpae.it/it/temi-ambientali/mare/dati-e-indicatori/rete-di-monitoraggio-meteo-marina):
  Calipso und Nausicaa 2 (letztere bei Veröffentlichung neuer Werte).
  Nur die explizite 30-minütige Wasseroberflächentemperatur der beiden
  Offshore-Bojen; keine Hafen-, Lagunen- oder Flusswerte.
- [Copernicus Marine In Situ (DOI 10.48670/moi-00044)](https://doi.org/10.48670/moi-00044):
  Canal de Ibiza (SOCIB), Heraklion (HCMR/POSEIDON) und Vida (NIB).
  Ausschließlich feste Bojen mit festen oberflächennahen Messhorizonten und
  Originalzeit; keine Modelle, Satellitendaten oder Hafenstationen. Der
  optionale NetCDF-Leser wird im Messwerte-Workflow eingerichtet.

Nicht veröffentlicht: Für [Portus/POEM](https://poem.puertos.es/) ist der
Echtzeitabruf technisch bestätigt (z. B. Dragonera), die Weiterveröffentlichung
in PetriKlar aber nicht geklärt. [Meetnet Vlaamse Banken](https://api.meetnetvlaamsebanken.be/V2-help/)
und [CANDHIS](https://candhis.cerema.fr/doc/04_Candhis_API_v1_Utilisateur.pdf)
benötigen Zugangsdaten beziehungsweise einen API-Schlüssel. Die frei
abrufbare E-SURFMAR-Übersicht lieferte bei Prüfung kein frisches Ersatzpaket
für die französischen und spanischen Mittelmeerstationen.

## Nachbarländer (26.08.2026)

`international_temperature_sources.py` ergänzt die vorhandenen Adapter:

- **ČHMÚ, Tschechien:** TH/0C-Reihen an Labe und Odra. Im Prüfabruf neun
  Temperaturstationen (sechs Elbe, drei Oder), nicht alle Wasserstands-Pegel.
  Quelle: [ČHMÚ Open Data](https://opendata.chmi.cz/hydrology/now/),
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
  Namensnennung: Český hydrometeorologický ústav (ČHMÚ).
- **Rijkswaterstaat, Niederlande:** Middelharnis, Haringvliet Kier2 und Stellendam
  binnen, auf dem dargestellten Rhein/Waal/Haringvliet-Mündungsarm. Nicht Hoek van
  Holland auf einem anderen Arm. [Neue WaterWebservices](https://rijkswaterstaatdata.nl/waterdata/),
  [Open-Data-Bedingungen](https://www.rijkswaterstaat.nl/zakelijk/open-data).
  Nur Oberflächenwasser (OW), Temperatur T/oC, Prozess meting, Qualitätscode 00;
  derselbe obere Messhorizont −200/WATSGL je Standort. Noch ungeprüfte operative
  Messungen, keine Mischung mit Lufttemperatur oder tieferen Messhorizonten.

15 Sekunden Timeout je Anfrage, höchstens vier parallele ČHMÚ-Anfragen.
Ein ausgefallener Standort verwirft nicht die anderen erfolgreichen Abrufe.
Vorhandene Cachewerte behalten ihre ursprüngliche Messzeit. Der Collector sammelt
stündlich; acht Tage Stundenverlauf und das bestehende 366-Tage-/4-h-Archiv
behalten Quelle, Originalzeit, Land und Lizenzangaben. Fehlende ältere Historie
wird nicht rückwärts erfunden. Keine zusätzlichen Zugangsschlüssel erforderlich.

Frankreich: geprüfte Hub’Eau-Reihen an Rhein/Mosel nur historisch; keine
Live-Aktivierung. Polen/Slowakei: aktuelle Messstellen gefunden, aber kostenlose
kommerzielle Weiterverwendung bzw. stabile automatische Einbindung noch offen.
Insbesondere ist „noch nicht aktiviert“ **kein** pauschales rechtliches Verbot
öffentlicher oder hochwertiger Daten. Bestehende AT-/CH-Feeds bleiben unverändert.

Die geografische 50-km-Ausblendung und die Plausibilitätsprüfung finden im
Frontend statt. Sie löschen keine Originaldaten im Archiv. Für diese Erweiterung
genügt Commit/Push dieses Repositories und der nächste stündliche Workflow;
ein manueller Start von `messwerte.yml` beschleunigt den ersten Datenabruf.
