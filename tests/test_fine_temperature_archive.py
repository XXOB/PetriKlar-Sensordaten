import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timezone, timedelta

ROOT=Path(__file__).resolve().parents[1]
script=ROOT/'build_sensor_packets.py'
if not script.is_file():script=ROOT/'tools/build_sensor_packets.py'
spec=importlib.util.spec_from_file_location('fine_packets',script)
packets=importlib.util.module_from_spec(spec);spec.loader.exec_module(packets)


class FineTemperatureArchiveTests(unittest.TestCase):
    def test_map_compaction_does_not_reduce_the_station_archive(self):
        now=datetime.now(timezone.utc).replace(minute=0,second=0,microsecond=0)
        points=[{'t':(now-timedelta(hours=h)).isoformat(),'v':5+h/100} for h in range(48,0,-1)]
        station={'id':'he-fine','name':'Fine history test','river':'Main','lat':50,'lon':8,'src':'hlnug',
                 'items':[{'label':'Wassertemperatur','value':points[-1]['v'],'unit':'°C','time':points[-1]['t']}],
                 'history':{'Wassertemperatur':points}}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'temperatur_zusatz.json').write_text(json.dumps({'stations':[station]}),encoding='utf-8')
            packets.build(root,root/'packets')
            key=hashlib.sha256(station['id'].encode()).hexdigest()[:24]
            archive=json.loads((root/f'packets/archive/temperature/{key}.json').read_text(encoding='utf-8'))
            compact=json.loads((root/'packets/temperature-map.json').read_text(encoding='utf-8'))
        self.assertEqual(len(archive['values']),48)
        self.assertEqual(archive['values'][-1],points[-1])
        self.assertLess(len(compact['data']['stations'][0]['history']['Wassertemperatur']),12)
