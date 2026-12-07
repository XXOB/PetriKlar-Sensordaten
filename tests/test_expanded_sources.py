import gzip
import unittest
from datetime import datetime, timezone

from expanded_river_sources import make_row, tags_and_stations
from expanded_marine_sources import meteo_france, italy_rmn, htmnet

NOW=datetime(2026,12,7,9,10,tzinfo=timezone.utc)


class ExpandedSourcesTests(unittest.TestCase):
    def test_ebro_accepts_only_water_quality_and_keeps_canal_separate(self):
        s=dict(estacion_codigo=914,estacion_activa=1,estacion_descripcion='Canal de Serós en Lleida',
               estacion_longitud=.622,estacion_latitud=41.61)
        tags=[dict(tag_codigo=1,tag_estacion=914,tag_activo=1,tag_descripcion='Temperatura ambiente (ºC)'),
              dict(tag_codigo=2,tag_estacion=914,tag_activo=1,tag_descripcion='Temperatura del agua (ºC)')]
        self.assertEqual(tags_and_stations({'data':[s]},{'data':tags}),[(s,2)])
        p={'criteria':{'tagDescription':'Temperatura del agua'},'data':[
            {'date':'2026-12-07T10:00:00+01:00','value':10.9,'validation':0},
            {'date':'2026-12-07T10:05:00+01:00','value':15,'validation':3},
            {'date':'2026-12-07T10:10:00','value':13,'validation':1}]}
        r=make_row(s,2,p,NOW,{})
        self.assertEqual(r['river'],'Canal de Serós')
        self.assertEqual(r['water_body_type'],'canal')
        self.assertEqual(r['items'][0]['value'],10.9)
        self.assertEqual(r['items'][0]['time'],'2026-12-07T09:00:00+00:00')
        self.assertTrue(r['items'][0]['provisional'])

    def test_french_buoys_read_only_water_kelvin_and_only_verified_ids(self):
        src='geo_id_wmo;validity_time;lat;lon;t;tmer\n'
        src+='6100001;2026-12-07T08:00:00Z;43.36;7.83;280.44;287.95\n'
        src+='6100002;2026-12-07T08:00:00Z;42.106;4.68733;280.44;\n'
        src+='6200000;2026-12-07T09:00:00Z;43.36;7.83;280.44;295.15\n'
        rows=meteo_france(gzip.compress(src.encode()),NOW)
        self.assertEqual(len(rows),1)
        self.assertAlmostEqual(rows[0]['items'][0]['value'],14.8)
        self.assertEqual(rows[0]['marine_station_kind'],'moored_buoy')

    def test_coastal_rows_are_points_only_and_older_times_remain_original(self):
        src='''var La=[0,43.62]; var Lo=[0,13.50];
St[1].bindPopup("<table><caption><b>ANCONA<br>07/12/2026&nbsp;09:00 GMT</b></caption><tr><td>TEMPERATURA ACQUA</td><th>9.4</th><td>°C</td></tr><tr><a onclick='SetS(1)'>Open</a></tr></table>");'''
        rows=italy_rmn(src,NOW)
        self.assertEqual(rows[0]['id'],'marine-ispra-rmn-1')
        self.assertEqual(rows[0]['items'][0]['value'],9.4)
        self.assertTrue(rows[0]['marine_point_only'])
        older=htmnet('time,station_name,latitude,longitude,tmer\n2026-12-05T22:58:00Z,PortCros,43.0098,6.38195,16.74\n'
                    '2026-12-05T22:58:00Z,Cannes,43.1355,6.00999,16.6\n',NOW)
        self.assertEqual(len(older),1)
        self.assertTrue(older[0]['marine_point_only'])
        self.assertEqual(older[0]['items'][0]['time'],'2026-12-05T22:58:00Z')
