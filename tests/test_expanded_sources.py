import gzip
import unittest
from datetime import datetime, timezone

from expanded_river_sources import make_row, tags_and_stations
from expanded_marine_sources import meteo_france, italy_rmn, htmnet, pde_buoy, CMEMS_LICENSE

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

    def test_pde_requires_licensed_in_situ_water_temperature_and_correct_position(self):
        try:
            from netCDF4 import Dataset
        except ImportError:
            self.skipTest("optional netCDF4")
        def fixture(licence):
            d = Dataset("pde-fixture.nc", "w", memory=24576)
            d.platform_code = "Malaga-coast-buoy"
            d.institution_edmo_code = "2751"
            d.institution = "Puertos del Estado"
            d.source = "mooring"
            d.license = licence
            d.createDimension("TIME", 4)
            d.createDimension("DEPTH", 2)
            for k, dtype, dims, units, values in (
                ("DEPH", "f8", ("DEPTH",), "m", [0, .5]),
                ("TIME", "f8", ("TIME",), "days since 1950-01-01T00:00:00Z", [28099+x/24 for x in (4,5,6,7)]),
                ("TIME_QC", "i1", ("TIME",), "1", [1]*4),
                ("POSITION_QC", "i1", ("TIME",), "1", [1,1,1,4]),
                ("PRECISE_LATITUDE", "f8", ("TIME",), "degree_north", [36.6385,36.6385,37,36.6385]),
                ("PRECISE_LONGITUDE", "f8", ("TIME",), "degree_east", [-4.4411]*4),
                ("TEMP", "f8", ("TIME","DEPTH"), "degree_C", [[30,16],[31,5],[32,20],[33,21]]),
                ("TEMP_QC", "i1", ("TIME","DEPTH"), "1", [[1,1],[1,4],[1,1],[1,1]]),
            ):
                v = d.createVariable(k, dtype, dims)
                v.units = units
                v[:] = values
            return bytes(d.close())
        row = pde_buoy("Malaga-coast-buoy",fixture(CMEMS_LICENSE),NOW)
        self.assertEqual(row['items'][0]['value'],16)
        self.assertEqual(row['items'][0]['time'],'2026-12-07T04:00:00Z')
        self.assertEqual(len(row['history']['Wassertemperatur']),1)
        self.assertEqual(row['marine_temperature_depth_m'],.5)
        self.assertTrue(row['marine_point_only'])
        self.assertIn('Puertos del Estado',row['attribution'])
        self.assertIsNone(pde_buoy("Malaga-coast-buoy",fixture("restricted"),NOW))
