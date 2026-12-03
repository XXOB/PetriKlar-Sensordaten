"""Hub'Eau catalogue stations are not necessarily live thermometers."""
import unittest
import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import build_sensor_packets
import fetch_river_sensor_additions as module


NOW = datetime(2026, 10, 31, 8, 0, tzinfo=timezone.utc).timestamp()
GEOJSON = {'features': [
    {'properties': {'name': 'Maas'},
     'geometry': {'type': 'LineString', 'coordinates': [[5.0, 49.0], [5.2, 49.0]]}},
    {'properties': {'name': 'Mosel'},
     'geometry': {'type': 'LineString', 'coordinates': [[6.0, 49.0], [6.2, 49.0]]}},
    {'properties': {'name': 'Seine'},
     'geometry': {'type': 'LineString', 'coordinates': [[2.0, 48.9], [2.5, 48.9]]}},
]}
CATALOGUE = {'data': [
    {'code_station': 'meuse', 'libelle_station': 'La Meuse test',
     'libelle_cours_eau': 'La Meuse', 'longitude': 5.1, 'latitude': 49.0},
    {'code_station': 'moselle', 'libelle_station': 'La Moselle test',
     'libelle_cours_eau': 'La Moselle', 'longitude': 6.1, 'latitude': 49.0},
    {'code_station': 'tributary', 'libelle_cours_eau': 'La Meuse',
     'longitude': 5.1, 'latitude': 49.1},
]}


class FrenchTemperatureTests(unittest.TestCase):
    def test_current_measured_values_only_and_correct_river(self):
        readings = {'data': [
            {'code_station': 'meuse', 'date_mesure_temp': '2026-10-31',
             'heure_mesure_temp': '08:30:00', 'resultat': 12.3, 'symbole_unite': '°C'},
            {'code_station': 'moselle', 'date_mesure_temp': '2026-10-31',
             'heure_mesure_temp': '09:00:00', 'resultat': 13.4, 'symbole_unite': '°C'},
            {'code_station': 'meuse', 'date_mesure_temp': '2025-10-31',
             'heure_mesure_temp': '09:00:00', 'resultat': 30, 'symbole_unite': '°C'},
            {'code_station': 'moselle', 'date_mesure_temp': '2026-10-31',
             'heure_mesure_temp': '09:10:00', 'resultat': 99, 'symbole_unite': '°C'},
        ]}
        with patch.object(module, 'fetch_json', side_effect=[CATALOGUE, readings]) as fetch:
            stations, candidates = module.france_temperatures(GEOJSON, NOW)
        self.assertEqual(candidates, 2)
        self.assertEqual({row['river'] for row in stations}, {'Maas', 'Mosel'})
        self.assertEqual({row['river']: row['items'][0]['value'] for row in stations},
                         {'Maas': 12.3, 'Mosel': 13.4})
        self.assertEqual(stations[0]['items'][0]['time'], '2026-10-31T08:30:00+01:00')
        self.assertIn('date_debut_mesure=', fetch.call_args_list[1].args[0])

    def test_dormant_catalogue_is_removed_from_current_sensor_list(self):
        with patch.object(module, 'fetch_json', side_effect=[CATALOGUE, {'data': []}]):
            stations, candidates = module.france_temperatures(GEOJSON, NOW)
        self.assertEqual(candidates, 2)
        self.assertEqual(stations, [])

    def test_recently_interrupted_station_remains_and_recovers_automatically(self):
        readings = {'data': [{'code_station': 'meuse',
                              'date_mesure_temp': '2026-10-29',
                              'heure_mesure_temp': '08:30:00',
                              'resultat': 11.4, 'symbole_unite': '°C'}]}
        with patch.object(module, 'fetch_json', side_effect=[CATALOGUE, readings]):
            stations, candidates = module.france_temperatures(GEOJSON, NOW)
        self.assertEqual(candidates, 2)
        self.assertEqual([s['river'] for s in stations], ['Maas'])
        self.assertEqual(stations[0]['items'][0]['value'], 11.4)
        self.assertTrue(module.has_recent_temperature(stations[0], NOW))

    def test_seine_historical_catalogue_is_not_presented_as_live_network(self):
        catalogue = {'data': [
            {'code_station': 'paris', 'libelle_station': 'La Seine à Paris',
             'libelle_cours_eau': 'La Seine', 'longitude': 2.25, 'latitude': 48.9},
            {'code_station': 'tributary', 'libelle_cours_eau': 'La Seine',
             'longitude': 2.25, 'latitude': 48.95},
        ]}
        with patch.object(module, 'fetch_json', side_effect=[catalogue, {'data': []}]):
            stations, count = module.france_temperatures(GEOJSON, NOW)
        self.assertEqual(count, 1)
        self.assertEqual(stations, [])

    def test_incomplete_observation_page_is_not_silently_accepted(self):
        with patch.object(module, 'fetch_json', side_effect=[CATALOGUE,
                {'data': [], 'next': 'https://example.test/page2'}]):
            with self.assertRaisesRegex(RuntimeError, 'official endpoint'):
                module.france_temperatures(GEOJSON, NOW)

    def test_loire_garonne_dordogne_and_rhone_catalogue_stations(self):
        geometry = {'features': [
            {'properties': {'name': name},
             'geometry': {'type': 'LineString', 'coordinates': [[lon, lat], [lon + .1, lat]]}}
            for name, lon, lat in [('Loire', 1., 47.), ('Garonne', 1., 44.),
                                   ('Dordogne', 1., 45.), ('Rhône', 5., 44.)]]}
        catalogues = []
        for code, name, river, lon, lat in [
                ('loire', 'Loire test', 'La Loire', 1.05, 47.),
                ('garonne', 'Garonne test', 'La Garonne', 1.05, 44.),
                ('dordogne', 'Dordogne test', 'La Dordogne', 1.05, 45.),
                ('rhone', 'Rhône test', 'Le Rhône', 5.05, 44.)]:
            catalogues.append({'data': [{'code_station': code,
                'libelle_station': name, 'libelle_cours_eau': river,
                'longitude': lon, 'latitude': lat}]})
        catalogues.append({'data': []})  # second Rhône box
        catalogues.append({'data': []})  # no recent observations
        with patch.object(module, 'fetch_json', side_effect=catalogues):
            stations, count = module.france_temperatures(geometry, NOW)
        self.assertEqual(count, 4)
        self.assertEqual(stations, [], 'catalogue alone must not create visible sensors')

    def test_multi_page_observations_are_read_before_station_is_marked_unavailable(self):
        first_url = module.query_url(module.HUB_TEMPERATURE + 'chronique', {
            'format': 'json', 'code_station': 'meuse,moselle',
            'date_debut_mesure': '2026-10-23', 'size': 5000})
        second_url = first_url + '&page=2'
        readings = {'data': [], 'next': second_url}
        second_page = {'data': [{'code_station': 'meuse',
            'date_mesure_temp': '2026-10-31', 'heure_mesure_temp': '08:30:00',
            'resultat': 12.3, 'symbole_unite': '°C'}]}
        with patch.object(module, 'fetch_json', side_effect=[CATALOGUE, readings, second_page]):
            stations, _ = module.france_temperatures(GEOJSON, NOW)
        by_river = {s['river']: s for s in stations}
        self.assertEqual(by_river['Maas']['items'][0]['value'], 12.3)
        self.assertNotIn('Mosel', by_river)

    def test_temperature_additions_reach_live_and_current_packets(self):
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        station = {'id': 'fr-hubeau-temp-02094900', 'name': 'Moselle test',
                   'river': 'Mosel', 'country': 'FR', 'lat': 49.449, 'lon': 6.347,
                   'items': [{'label': 'Wassertemperatur', 'value': 12.3,
                              'unit': '°C', 'time': now}],
                   'history': {'Wassertemperatur': [{'t': now, 'v': 12.3}]}}
        scratch = Path(__file__).resolve().parents[1] / 'work' / 'tmp'
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as td:
            root = Path(td)
            data = root / 'assets/data'
            data.mkdir(parents=True)
            (data / 'river-sensor-additions.json').write_text(
                json.dumps({'updated': now, 'temperature_stations': [station]}), encoding='utf-8')
            output = root / 'out'
            build_sensor_packets.build(root, output)
            current = json.loads((output / 'temperature-map-current.json').read_text(encoding='utf-8'))
            full = json.loads((output / 'temperature-map.json').read_text(encoding='utf-8'))
        self.assertEqual(current['data']['stations'][0]['id'], station['id'])
        self.assertEqual(full['data']['stations'][0]['river'], 'Mosel')


if __name__ == '__main__':
    unittest.main()
