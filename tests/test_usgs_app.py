import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import usgs_app_sources as U

NOW = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)


def pair(code='00010', value='10', **changes):
    unit = {'00010': 'degC', '00011': 'degF', '00060': 'ft^3/s', '00065': 'ft','00300':'mg/l','00301':'% saturatn','63680':'FNU','63675':'NTU','00076':'NTU','63676':'NTRU'}[code]
    tid = 'abc' + code
    props = {'monitoring_location_id': 'USGS-01646500', 'time_series_id': tid,
             'parameter_code': code, 'statistic_id': '00011', 'time': NOW.isoformat(),
             'value': value, 'unit_of_measure': unit, 'approval_status': 'Provisional', 'qualifier': None}
    props.update(changes)
    obs = {'id': 'unstable-observation-id', 'geometry': {'type': 'Point', 'coordinates': [-77.1, 38.9]}, 'properties': props}
    meta = {'id': props['time_series_id'], 'geometry': obs['geometry'], 'properties': {
        'id': props['time_series_id'], 'monitoring_location_id': props['monitoring_location_id'],
        'monitoring_location_name': 'POTOMAC RIVER AT LITTLE FALLS', 'agency_code': 'USGS',
        'country_code': 'US', 'site_type_code': 'ST', 'parameter_code': code, 'statistic_id': '00011',
        'primary': 'Primary', 'sublocation_identifier': None, 'state_name': 'Maryland', 'vertical_datum': 'NAVD88'}}
    return obs, meta


class USGSAppTests(unittest.TestCase):
    def test_three_channels_one_site_keep_native_values_and_source_ids(self):
        pairs = [pair(), pair('00060', '100'), pair('00065', '-0.5')]
        before = copy.deepcopy(pairs)
        result = U.normalize([p[0] for p in pairs], [p[1] for p in pairs], NOW)
        self.assertEqual(len(result), 1)
        row = result[0]
        values = {i['label']: i for i in row['items']}
        self.assertEqual(values['Wassertemperatur']['value'], 10)
        self.assertEqual(values['Wassertemperatur']['unit'], '°C')
        self.assertEqual(values['Durchfluss']['unit'], 'ft³/s')
        self.assertEqual(values['Durchfluss']['value'], 100)
        self.assertEqual(values['Pegelstand']['value'], -.5)
        self.assertEqual(row['level_datum'], 'local-gage-datum')
        self.assertEqual(row['site_altitude_datum'], 'NAVD88')
        self.assertTrue(row['app_only'])
        self.assertTrue(all(i['provisional'] and i['source_series'] for i in row['items']))
        self.assertEqual(pairs, before)

    def test_groundwater_tidal_coast_manual_daily_and_non_us_are_excluded(self):
        for field, value in [('site_type_code', 'GW'), ('site_type_code', 'ES'), ('site_type_code', 'ST-TS'),
                             ('country_code', 'CA'), ('agency_code', 'OTHER'), ('statistic_id', '00003')]:
            a, b = pair(); b['properties'][field] = value
            self.assertEqual(U.normalize([a], [b], NOW), [], (field, value))
        a, b = pair(statistic_id='00003')
        self.assertEqual(U.normalize([a], [b], NOW), [])

    def test_actual_lake_type_preserved(self):
        a, b = pair(); b['properties']['site_type_code'] = 'LK'
        self.assertEqual(U.normalize([a], [b], NOW)[0]['water_body_type'], 'lake')

    def test_missing_bad_future_stale_and_ice_values_do_not_become_measurements(self):
        for change in [{'value': None}, {'value': ''}, {'value': 'NaN'}, {'value': True}, {'value': '-999999'},
                       {'time': (NOW+timedelta(hours=1)).isoformat()},
                       {'time': (NOW-timedelta(days=4)).isoformat()}, {'time': '2027-01-01 10:00'},
                       {'qualifier': 'Ice'}, {'unit_of_measure': 'degF'}]:
            a, b = pair(**change)
            self.assertEqual(U.normalize([a], [b], NOW), [], change)

    def test_observation_id_is_not_used_as_stable_station_identity(self):
        a, b = pair(); first = U.normalize([a], [b], NOW)
        a['id'] = 'new-random-observation-id'
        self.assertEqual(U.normalize([a], [b], NOW)[0]['id'], first[0]['id'])

    def test_primary_instrument_wins_and_sublocations_never_mix(self):
        a, b = pair()
        x, y = pair(value='99', time_series_id='secondary')
        y['properties']['primary'] = 'Secondary'
        rows = U.normalize([a, x], [b, y], NOW)
        self.assertEqual(rows[0]['items'][0]['value'], 10)
        y['properties']['sublocation_identifier'] = 'bottom at 10 ft'
        rows = U.normalize([a, x], [b, y], NOW)
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({s['id'] for s in rows}), 2)
        self.assertEqual(len({s['name'] for s in rows}), 2, 'distinct depths must also be distinguishable in the picker')
        self.assertTrue(any(s.get('sampling_horizon') for s in rows))

    def test_archives_keep_real_time_and_reset_if_instrument_changes(self):
        a, b = pair(); station = U.normalize([a], [b], NOW)[0]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); U.archive(root, [station], NOW)
            filename = root/'packets/app-usgs/archive/temperature'/(hashlib.sha256(station['id'].encode()).hexdigest()[:24]+'.json')
            first = U.read(filename)
            U.archive(root, [station], NOW+timedelta(minutes=30))
            self.assertEqual(U.read(filename), first, 'a repeated fetch must not create artificial observations')
            station['items'][0].update(source_series='replacement', value=20, time=(NOW+timedelta(hours=2)).isoformat())
            U.archive(root, [station], NOW+timedelta(hours=2))
            self.assertEqual([p['v'] for p in U.read(filename)['values']], [20])

    def test_import_changes_only_app_files_never_global_european_inputs(self):
        a, b = pair()
        class Fake:
            def features(self, collection, query):
                return [a] if collection == 'latest-continuous' else [b]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ['wasserwerte.json', 'pegelkarte.json', 'packets/app-water-current.json', 'packets/temperature-map.json']:
                path = root/name; path.parent.mkdir(parents=True, exist_ok=True); path.write_text('UNCHANGED')
            U.collect(root, Fake(), NOW)
            self.assertTrue(U.read(root/'packets/app-usgs-current.json')['app_only'])
            for name in ['wasserwerte.json', 'pegelkarte.json', 'packets/app-water-current.json', 'packets/temperature-map.json']:
                self.assertEqual((root/name).read_text(), 'UNCHANGED')

    def test_failed_or_partial_fetch_does_not_replace_previous_packet(self):
        class Failed:
            def features(self, collection, query):
                raise RuntimeError('unavailable')
        class Empty:
            def features(self, collection, query):
                return []
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); old = root/'packets/app-usgs-current.json'; old.parent.mkdir(parents=True); old.write_text('{"previous":true}')
            for client in [Failed(), Empty()]:
                with self.assertRaises((ValueError, RuntimeError)):
                    U.collect(root, client, NOW)
                self.assertEqual(old.read_text(), '{"previous":true}')

    def test_api_pagination_key_is_never_sent_to_other_hosts(self):
        with self.assertRaises(ValueError):
            U.Client('NOT-A-REAL-KEY').request('https://example.org/stolen')

    def test_redirect_cannot_forward_the_api_key_to_a_different_host(self):
        request = U.Request(U.API + 'collections', headers={'X-Api-Key': 'NOT-A-REAL-KEY'})
        with self.assertRaises(ValueError):
            U.USGSRedirect().redirect_request(request, None, 302, 'Found', {}, 'https://example.org/steal')

    def test_quality_channels_keep_exact_units_and_instruments(self):
        pairs = [pair('00300','8.5'),pair('00301','95'),pair('63680','4.1')]
        rows = U.normalize([x[0] for x in pairs],[x[1] for x in pairs],NOW)
        self.assertEqual(len(rows),1)
        values={i['label']:i for i in rows[0]['items']}
        self.assertEqual(values['Sauerstoff']['unit'],'mg/l')
        self.assertEqual(values['O₂-Sättigung']['unit'],'%')
        self.assertEqual(values['Trübung']['unit'],'FNU')
        a,b=pair('63680','4.1',unit_of_measure='_FNU')
        real=U.normalize([a],[b],NOW)[0]['items'][0]
        self.assertEqual(real['unit'],'FNU');self.assertEqual(real['source_unit'],'_FNU')
        self.assertTrue(rows[0]['params']['o2'] and rows[0]['params']['tr'])
        for code, unit in [('63675','NTU'),('00076','NTU'),('63676','NTRU')]:
            a,b=pair(code,'2.5');self.assertEqual(U.normalize([a],[b],NOW)[0]['items'][0]['unit'],unit)
        a,b=pair('63680',unit_of_measure='NTU');self.assertEqual(U.normalize([a],[b],NOW),[])
        for code in ['00300','00301','63680']:
            a,b=pair(code,'-1');self.assertEqual(U.normalize([a],[b],NOW),[])

    def test_quality_archive_keeps_all_channels_and_resets_only_changed_channel(self):
        pairs=[pair('00060','100'),pair('00300','8.5'),pair('00301','95'),pair('63680','4.1')]
        station=U.normalize([x[0] for x in pairs],[x[1] for x in pairs],NOW)[0]
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);U.archive(root,[station],NOW)
            filename=root/'packets/app-usgs/archive/quality'/(hashlib.sha256(station['id'].encode()).hexdigest()[:24]+'.json')
            first=U.read(filename)
            self.assertEqual(set(first['parameters']),{'Durchfluss','Sauerstoff','O₂-Sättigung','Trübung'})
            U.archive(root,[station],NOW+timedelta(minutes=30));self.assertEqual(U.read(filename),first)
            item=next(i for i in station['items'] if i['label']=='Trübung')
            item.update(source_series='replacement',unit='NTU',value=3,time=(NOW+timedelta(hours=1)).isoformat())
            U.archive(root,[station],NOW+timedelta(hours=1));latest=U.read(filename)
            self.assertEqual(latest['parameters']['Sauerstoff'],first['parameters']['Sauerstoff'])
            self.assertEqual([p['v'] for p in latest['parameters']['Trübung']['values']],[3])
            self.assertEqual(latest['parameters']['Trübung']['unit'],'NTU')

    def test_quality_codes_are_in_actual_request_filter(self):
        for code in ['00300','00301','63680','63675','63676','00076']:
            self.assertIn("'"+code+"'",U.filters())

    def test_usgs_workflow_is_independent_and_publishes_separate_packet_only(self):
        workflow = (U.ROOT/'.github/workflows/usgs-app.yml').read_text(encoding='utf-8')
        self.assertIn('packets/app-usgs-current.json', workflow)
        self.assertIn('secrets.USGS_API_KEY', workflow)
        self.assertNotIn('build_sensor_packets.py', workflow)
        self.assertNotIn('git add wasserwerte.json', workflow)


if __name__ == '__main__':
    unittest.main()
