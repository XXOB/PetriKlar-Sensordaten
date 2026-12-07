import unittest
from datetime import datetime, timezone
from spanish_water_networks import duero,duero_gauges,ebro_channel,tajo_station,tajo_catalogue,observation,TEMP,LEVEL
from station_presentation import present

NOW=datetime(2026,12,7,21,tzinfo=timezone.utc)
class SpanishWaterTests(unittest.TestCase):
    def test_duero_is_not_limited_to_drawn_rivers_and_keeps_all_quality_channels(self):
        p={'id':'EC999','comm':0,'river':'Unmapped tributary','station':'Test','timestamp':1796676000,
           'id_te':'EC999_EATE01','te_value':5,'id_ta':'EC999_EATA01','ta_value':29,
           'id_od':'EC999_EAOD01','od_value':10,'id_tu':'EC999_EATU01','tu_value':0}
        r=duero({'features':[{'geometry':{'coordinates':[-4,41]},'properties':p}]},NOW)[0]
        self.assertEqual(r['river'],'Unmapped tributary')
        self.assertEqual({i['label'] for i in r['items']},{TEMP,'Sauerstoff','Trübung'})
        self.assertEqual(next(i['value'] for i in r['items'] if i['label']==TEMP),5)
        self.assertEqual(next(i['value'] for i in r['items'] if i['label']=='Trübung'),0)
        self.assertEqual(duero({'features':[{'geometry':{'coordinates':[-4,41]},'properties':{**p,'comm':1}}]},NOW),[])

    def test_duero_gauges_keep_native_metres_and_discharge(self):
        p={'id':'EA123','river':'Pisuerga','comm':0,'tstamp':'2026-12-07T21:50',
           'id_1':'EA123_EANI01','id_2':'EA123_EAQU01','data_1':.9,'data_2':1.4}
        r=duero_gauges({'features':[{'geometry':{'coordinates':[-4,41]},'properties':p}]},NOW)[0]
        self.assertEqual(r['items'][0]['unit'],'m')
        self.assertEqual(r['items'][0]['value'],.9)
        self.assertEqual(r['items'][0]['time'],'2026-12-07T20:50:00+00:00')
        self.assertEqual(r['items'][1]['unit'],'m³/s')

    def test_ebro_accepts_only_named_water_channels_and_documented_units(self):
        self.assertIsNone(ebro_channel('Temperatura ambiente (ºC)'))
        self.assertEqual(ebro_channel('Temperatura del agua (ºC)'),(TEMP,'°C'))
        self.assertEqual(ebro_channel('Oxígeno disuelto (mg/L)'),('Sauerstoff','mg/l'))
        self.assertEqual(ebro_channel('Turbidez (NTU)'),('Trübung','NTU'))
        self.assertIsNone(ebro_channel('Profundidad máxima embalse (m)'))

    def test_tajo_public_inventory_rejects_weather_outfalls_and_private_stations(self):
        station={'codigo':'C302','publica':True}
        groups=[{'id':k,'subcuencas':[{'estaciones':[station,{**station,'codigo':'X','publica':False}]}]} for k in ['C','P','V']]
        result=tajo_catalogue({'response':{'cuenca':{'tipos':groups}}})
        self.assertEqual(len(result),1);self.assertEqual(result[0]['station_type'],'C')

    def test_tajo_real_clock_and_utm_position_and_quality(self):
        meta={'codigo':'C302','station_type':'C','nombre':'Aranjuez'}
        payload={'response':{'ok':1,'codigo':'C302','nombre':'SAICA ARANJUEZ','utm':{'x':452074,'y':4432921,'huso':30},
          'senales':[{'nombre':'TEMPERATURA','unidad':'ºC','tag':'C302AI__12','publica':True,
                      'valores':[{'tiempo':'07/12/2026 21:00','valor':9.4}]},
                     {'nombre':'TURBIDEZ','unidad':'NTU','publica':True,'tag':'C302AI__15',
                      'valores':[{'tiempo':'07/12/2026 21:00','valor':0}]}]}}
        r=tajo_station(meta,payload,NOW)
        self.assertAlmostEqual(r['lat'],40.04516,places=4)
        self.assertAlmostEqual(r['lon'],-3.56183,places=4)
        self.assertEqual(r['river'],'Tajo');self.assertEqual(r['items'][0]['time'],'2026-12-07T20:00:00+00:00')
        self.assertEqual(r['items'][1]['value'],0)

    def test_ancient_future_missing_and_negative_quality_values_do_not_reappear_as_live(self):
        for value,stamp in [(-999,'2026-12-07T20:00Z'),(8,'2014-10-18T08:59Z'),(8,'2026-12-08T08:59Z')]:
            self.assertIsNone(observation(TEMP,'°C',value,stamp,NOW))
        self.assertIsNone(observation('Sauerstoff','mg/l',-1,'2026-12-07T20:00Z',NOW))
        self.assertEqual(observation(LEVEL,'m',-.2,'2026-12-07T20:00Z',NOW)['value'],-.2)

    def test_human_chart_replaces_json_catalogue_without_losing_provenance(self):
        url='https://api-weather.services.siag.it/api/v2/station?categoryId=2&format=json&lang=it'
        for kind,num in [('temp',33),('level',4)]:
            r=present({'id':'it-bolzano-'+kind+'-520','source_url':url})
            self.assertIn('/520/'+str(num)+'/it?',r['source_url'])
            self.assertEqual(r['source_api_url'],url);self.assertEqual(r['source_link_kind'],'chart')
        self.assertEqual(present({'source_url':'javascript:alert(1)'})['source_url'],'')

if __name__=='__main__':unittest.main()
