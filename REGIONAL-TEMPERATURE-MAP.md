# Regionale Temperaturkarte – Polen und USA

Eigene kleine Pakete unter packets/regional-temperature-map: Index, je Gewässer aktuelle Daten mit Geometrie, Verlauf separat unter history/. Keine Beimischung der USA in den europäischen Erstlade-Feed. Auf der Karte lädt der Client nur sichtbare Gewässer bei aktiver Temperaturebene. Amtliche Abrufe erfolgen zentral stündlich, nicht vom Nutzerbrowser.

Polnische Küste: IMGW-PIB einschließlich Ustka. Flüsse: Wisła/Weichsel, Odra/Oder, Warta/Warthe (Gesamtlänge). Seen nach Fläche: Śniardwy, Mamry (Seegruppe; gezeigter OSM-Umriss des benannten Hauptbeckens), Łebsko. Aktuelle, einzelne Messzeitpunkte bleiben UTC wie im öffentlichen IMGW-Hydrofeed; Originalwerte werden nicht auf die Abrufzeit datiert. Bei saisonaler Pause erscheinen bekannte Messpunkte grau. Die große polnische Wasserqualitätseinbindung bleibt getrennt; Bałtyk ist Küste, kein Fluss.

USA: Missouri, Mississippi, Yukon, Rio Grande, Arkansas (große benannte Hauptläufe nach US-Länge; keine Vermischung von Nebenflüssen oder Puerto-Rico-Flüssen gleichen Namens). Bestehender USGS-Import liefert Temperatursensoren. Fünf Große Seen: Superior, Michigan, Huron, Erie, Ontario, mit NOAA-CO-OPS-Küsten-/Hafenmesspunkten. Keine pauschale Temperatur eines gesamten Sees aus einer Ufermessung. Winterbedingt können Stationen pausieren; keine Satelliten-/Modellwerte als Sensormessung ausgeben.

Flussfarben nutzen dieselbe begrenzte Übersichtsmethode wie Europa (räumliche Näherung am selben Hauptlauf, Messpunkte separat, Alters-/Distanzgrenzen). Seeumrisse bleiben als Orientierung neutral; ihre echten Messpunkte zeigen verfügbare Temperaturen. Alte oder fehlende Werte färben keine aktuellen Flächen. Historien beginnen erst mit tatsächlich gesammelten Beobachtungen. Einheiten im USA-Popup mit °F und °C-Bezug für die gemeinsame Farbskala.

Workflow: USGS-App-Import, danach regional_temperature_map.py, danach bestehender vollständiger Pages-Publisher. Historische Daten und andere Länder nicht löschen. NOAA-Ausfälle bewahren nur den letzten echten Messzeitpunkt, keinen neu erfundenen Zeitstempel.

Quellen: https://danepubliczne.imgw.pl/apiinfo (IMGW-PIB, Wiederverwendung/Attribution wie open_water_networks.py); https://api.waterdata.usgs.gov/ogcapi/v1/ (USGS); https://api.tidesandcurrents.noaa.gov/api/prod/ (NOAA CO-OPS); https://www.naturalearthdata.com/about/terms-of-use/ (Public Domain); OSM-Seeumrisse mit ODbL-Attribution und Original-Objektlinks in regional-temperature-geometries.json.
