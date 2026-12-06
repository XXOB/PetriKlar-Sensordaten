import json
from pathlib import Path
import tempfile
import unittest

from tools import publish_latest_syvel as syvel


class LatestSyvelTests(unittest.TestCase):
    def test_reads_only_the_public_temperature_widget_token(self):
        p = syvel.PublicWidgetParser()
        p.feed('<div id="widgetMapAquasys-1" login="other" urlServeur="'+syvel.BASE+'" token="ignored"></div>')
        self.assertIsNone(p.token)
        p.feed('<div id="widgetMapAquasys-2" login="widgetPublicTemperature" urlServeur="'+syvel.BASE+'" token="test-public-token"></div>')
        self.assertEqual(p.token, 'test-public-token')

    def test_projection_and_latest_only_filter(self):
        self.assertEqual(syvel.lambert93(700000, 6600000), (3.0, 46.5))
        meta = {44: {'name': 'Bellevue', 'projection': 26, 'x': 361824, 'y': 6690829}}
        now = 1796567400
        typical = {'hydroId': 44, 'dataType': 9, 'date': (now-600)*1000, 'value': 8.2, 'qualification': 4}
        rows = syvel.station_rows(meta, [
            typical, {**typical, 'date': (now-1200)*1000, 'value': 7.9},
            {**typical, 'date': (now-25*3600)*1000, 'value': 6.1},
            {**typical, 'date': (now+600)*1000, 'value': 11.1},
            {**typical, 'qualification': 2, 'date': now*1000, 'value': 12.1},
            {**typical, 'dataType': 13, 'date': now*1000, 'value': 16.1},
        ], now)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['items'][0]['value'], 8.2)
        self.assertAlmostEqual(rows[0]['lat'], 47.23, places=1)
        self.assertTrue(rows[0]['items'][0]['latest_only'])
        self.assertTrue(rows[0]['provisional'])
        self.assertNotIn('history', rows[0])

    def test_publish_replaces_the_snapshot_and_never_touches_archives(self):
        with tempfile.TemporaryDirectory() as folder:
            site = Path(folder)
            (site/'packets').mkdir()
            source = {'id': 'existing-station', 'src': 'existing-source'}
            old = {'id': 'old', 'src': syvel.SOURCE}
            new = {'id': 'fresh', 'src': syvel.SOURCE}
            for f, doc in [
                ('wasserwerte.json', {'stations':[source, old], 'updated':'as-is'}),
                ('packets/temperature-map.json', {'data':{'stations':[source, old]}, 'archive':{'stations':[source]}}),
                ('packets/temperature-map-current.json', {'data':{'stations':[source, old]}, 'archive':None}),
                ('packets/index.json', {'archive':'unchanged'}),
            ]:
                (site/f).write_text(json.dumps(doc), encoding='utf-8')
            syvel.publish(site, [new])
            self.assertEqual(json.loads((site/'wasserwerte.json').read_text())['stations'], [source, new])
            full = json.loads((site/'packets/temperature-map.json').read_text())
            self.assertEqual(full['data']['stations'], [source, new])
            self.assertEqual(full['archive'], {'stations':[source]})
            self.assertEqual(json.loads((site/'packets/index.json').read_text()), {'archive':'unchanged'})


if __name__ == '__main__':
    unittest.main()
