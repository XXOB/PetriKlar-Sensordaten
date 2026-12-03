"""Italian station feeds must never confuse air and water measurements."""
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import fetch_river_sensor_additions as module


GEOJSON = module.read_json(module.GEOMETRY, {})
NOW = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc).timestamp()


class ItalianSensorTests(unittest.TestCase):
    def test_arpae_po_water_temperature_is_kelvin_converted_and_main_stem_only(self):
        boretto = '-/1055893,4490633/simnpr'
        pontelagoscuro = '-/1160807,4488830/simnpr'
        canal = '-/1160363,4488490/simnbo'
        def station(sid, name, river, lon, lat):
            return {'id': sid, 'name': name, 'subbasin': {'name': river},
                    'geometry': {'coordinates': [lon, lat]}}
        catalogue = [station(str(i), 'unrelated', 'OTHER', 0, 0) for i in range(100)]
        catalogue.extend([
            station(boretto, 'Boretto', 'PO', 10.558932, 44.906332),
            station(pontelagoscuro, 'Pontelagoscuro', 'PO', 11.608072, 44.888296),
            station(canal, 'Pontelagoscuro idrometro Boicelli', 'CANALE BOICELLI',
                    11.603633, 44.884903),
        ])
        calls = []
        def fetch(url, timeout=35):
            calls.append(url)
            if '/sensors/' in url:
                return [{'station': sid} for sid in (boretto, pontelagoscuro, canal)]
            if url.endswith('/stations'):
                return catalogue
            if '/lastdata/' in url:
                return {'datetime': '2026-12-02T19:30:00Z',
                        'value': 281.1 if boretto in url else 280.8}
            if '/timeseries/' in url:
                return [{'t': '2026-12-02T19:00:00Z', 'v': 281.0},
                        {'t': '2026-12-02T19:30:00Z', 'v': None}]
            raise AssertionError(url)
        with patch.object(module, 'fetch_json', side_effect=fetch):
            rows = module.arpae_po_temperatures(GEOJSON, NOW)
        self.assertEqual({row['name'] for row in rows}, {'Boretto', 'Pontelagoscuro'})
        self.assertEqual({row['name']: row['items'][0]['value'] for row in rows},
                         {'Boretto': 7.95, 'Pontelagoscuro': 7.65})
        self.assertTrue(all(row['river'] == 'Po' and row['country'] == 'IT' for row in rows))
        self.assertTrue(all(row['items'][0]['unit'] == '°C' for row in rows))
        self.assertTrue(all(row['history']['Wassertemperatur'] for row in rows))
        self.assertTrue(any('/B13082' in url for url in calls))

    def test_bolzano_water_temperature_not_air_temperature(self):
        coords = [
            (1900, 'ADIGE A SALORNO', '46,243333', '11,20262'),
            (1940, 'ADIGE A ORIS', '46,621876', '10,64963'),
            (122, 'ADIGE A TEL', '46,67202', '11,07961'),
            (124, 'ADIGE A PONTE ADIGE', '46,48316', '11,30381'),
            (133, 'ADIGE A BRONZOLO', '46,41368', '11,31525'),
            (140, 'ADIGE A SPONDIGNA', '46,63648', '10,60352'),
        ]
        rows = [{'id': sid, 'name': name, 'latitude': lat, 'longitude': lon,
                 'lastUpdated': '2026-12-02T20:50:00', 'w': '148', 'wt': '4', 't': '18',
                 'measurements': [{'code': 'W'}, {'code': 'WT'}]}
                for sid, name, lat, lon in coords]
        rows.extend({'id': i, 'name': 'OTHER', 'latitude': '46,4',
                     'longitude': '11,3'} for i in range(20))
        with patch.object(module, 'fetch_json', return_value={'rows': rows}):
            levels, temps = module.south_tyrol_adige(GEOJSON, NOW, [], [])
        self.assertEqual(len(levels), 6)
        self.assertEqual(len(temps), 6)
        self.assertTrue(all(s['items'][0]['value'] == 4 for s in temps))
        self.assertTrue(all(s['items'][0]['value'] == 148 for s in levels))
        self.assertTrue(all(s['items'][0]['time'].endswith('+01:00') for s in temps))

    def test_veneto_rejects_placeholder_and_converts_metres(self):
        valid = {'codice_stazione': 271, 'nome_stazione': 'Piave a Belluno Ponte Vittoria',
                 'longitudine': 12.21858643, 'latitudine': 46.13422168,
                 'misura': {'valore': 0.89, 'dataora': '2026-12-02T20:30:00+01:00'}}
        rows = [{**valid, 'codice_stazione': i} for i in range(1, 12)]
        rows.append({**valid, 'codice_stazione': 900,
                     'misura': {'valore': '-', 'dataora': '1970-01-01T00:00:00+01:00'}})
        rows.extend({'codice_stazione': i + 1000, 'nome_stazione': 'Another river'}
                    for i in range(100))
        with patch.object(module, 'fetch_json', return_value={'stazioni': rows}):
            stations = module.veneto_levels(GEOJSON, NOW, [])
        self.assertEqual(len(stations), 11)
        self.assertEqual(stations[0]['items'][0]['value'], 89)
        self.assertEqual(stations[0]['unit'], 'cm')
        self.assertNotIn('it-arpav-900', {s['id'] for s in stations})


if __name__ == '__main__':
    unittest.main()
