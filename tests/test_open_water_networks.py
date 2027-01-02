"""Contract tests for the multi-country surface-water feeds and app packet."""
import unittest
from datetime import datetime, timezone
from build_sensor_packets import app_packet
from open_water_networks import bolzano, england, france, item, merge, wallonia, poland, tabular, TEMP, LEVEL

NOW=datetime(2026,12,7,14,tzinfo=timezone.utc)

class OpenWaterTests(unittest.TestCase):
    def test_quality_history_survives_for_thirty_days_without_making_old_values_current(self):
        s={'id':'quality','items':[{'label':'Sauerstoff','unit':'mg/l','value':10,'time':NOW.isoformat()}],
           'history':{'Sauerstoff':[{'t':'2026-11-17T14:00:00+00:00','v':9},
                                  {'t':'2026-10-17T14:00:00+00:00','v':8}],
                      TEMP:[{'t':'2026-11-17T14:00:00+00:00','v':7}]}}
        result=merge([s],[],NOW)[0]
        self.assertEqual(len(result['history']['Sauerstoff']),2)
        self.assertNotIn(TEMP,result['history'])
        self.assertEqual(result['items'][0]['time'],NOW.isoformat())

    def test_france_keeps_measured_h_and_does_not_mix_datums(self):
        base=dict(code_site='A0',code_station='A0001',grandeur_hydro='H',
                  code_methode_obs=0,latitude=48.,longitude=4.,libelle_qualification_obs='Bonne')
        observations=[{**base,'code_systeme_alti_serie':x,'resultat_obs':v,'date_obs':'2026-12-07T'+t+'Z',**extra}
                      for x,v,t,extra in [(1,1000,'10:00:00',{}),(2,-30,'11:00:00',{}),
                        (2,77,'12:00:00',{'code_methode_obs':12}),
                        (2,91,'13:00:00',{'libelle_qualification_obs':'Incorrecte'})]]
        result=france({'data':observations},{},NOW)[0]
        self.assertEqual(result['items'][0]['value'],-3)
        self.assertEqual(result['history'][LEVEL][0]['v'],-3)
        self.assertEqual(len(result['history'][LEVEL]),1)
        self.assertEqual(result['code_systeme_alti_serie'],2)

    def test_england_requires_a_water_time_series_and_uses_utc(self):
        station={'notation':'123','lat':52,'long':-1,'label':'Test lake'}
        good={'measure':{'@id':'https://example.test/123-temp-i-subdaily-C'},
              'dateTime':'2026-12-07T12:05:00','value':8}
        output=england({'items':[station]}, {'items':[good,{**good,'value':33,'measure':'123-air-temp'}]},NOW)
        self.assertEqual(len(output),1)
        self.assertEqual(output[0]['items'][0]['time'],'2026-12-07T12:05:00+00:00')
        self.assertEqual(output[0]['items'][0]['value'],8)
        self.assertEqual(output[0]['river'],'')

    def test_bolzano_does_not_infer_water_temperature(self):
        station={'id':222,'name':'Rienza A Bressanone','latitude':46,'longitude':11,
                 'lastUpdated':'2026-12-07T13:30:00','wt':7,'w':27,'measurements':[{'code':'W'}]}
        values=bolzano({'rows':[station]},NOW)[0]['items']
        self.assertEqual([x['label'] for x in values],[LEVEL])
        self.assertEqual(values[0]['time'],'2026-12-07T12:30:00+00:00')

    def test_outage_and_app_values_preserve_observation_not_collection_time(self):
        self.assertIsNone(item(TEMP,'°C',27,'2014-10-18T08:59:39Z',NOW))
        self.assertEqual(item(LEVEL,'cm',0,'2026-12-07T12:00:00Z',NOW)['value'],0)
        data={'id':'match','lat':48,'lon':4,'items':[{'label':TEMP,'unit':'°C','value':11,'time':'2026-12-07T12:00:00Z'}]}
        normalized=merge([data],[],NOW)
        self.assertEqual(len(normalized[0]['history'][TEMP]),1)
        guide={**data,'id':'no-measurement','catalogue_only':True}
        gauge={**data,'unit':'cm','current':{'v':0,'t':'2026-12-07T13:00:00Z'},'items':[]}
        packet=app_packet([data,guide],[],[gauge],NOW.isoformat(),lambda s: datetime.fromisoformat(s.replace('Z','+00:00')).timestamp())
        self.assertEqual(len(packet['stations']),1)
        self.assertEqual([i['label'] for i in packet['stations'][0]['items']],[LEVEL])
        self.assertEqual(packet['stations'][0]['items'][0]['value'],0)
        self.assertNotIn('history',packet['stations'][0])

    def test_poland_uses_utc_and_keeps_real_zero_without_old_temperatures(self):
        raw={'id_stacji':'123','stacja':'Test','rzeka':'Odra','lat':'52.2','lon':'14.6',
             'stan_wody':'0','stan_wody_data_pomiaru':'2026-12-07 12:00:00',
             'temperatura_wody':'9','temperatura_wody_data_pomiaru':'2014-10-18 06:00:00',
             'przeplyw':'0.2','przeplyw_data':'2026-12-07 12:10:00'}
        station=poland([raw],NOW)[0]
        self.assertEqual(station['river'],'Oder')
        self.assertEqual(station['items'][0]['value'],0)
        self.assertEqual(station['items'][0]['unit'],'cm')
        self.assertEqual(station['items'][0]['time'],'2026-12-07T12:00:00+00:00')
        self.assertNotIn(TEMP,[i['label'] for i in station['items']])
        self.assertTrue(station['provider_terms_url'])
        self.assertNotEqual(station['license'],'CC-BY-4.0','do not invent an operator-granted licence')

    def test_polish_baltic_thermometers_are_coastal_not_inland_rivers(self):
        raw={'id_stacji':'154160110','stacja':'Ustka','rzeka':'Bałtyk','lat':'54.5881','lon':'16.8539',
             'temperatura_wody':'5.5','temperatura_wody_data_pomiaru':'2026-12-07 06:00:00'}
        station=poland([raw],NOW)[0]
        self.assertEqual(station['water_body_type'],'coast')
        self.assertEqual(station['measurement_medium'],'sea_water')
        self.assertEqual(station['items'][0]['value'],5.5)

    def test_wallonia_filters_private_and_air_series_and_retains_native_units(self):
        site={'station_no':'L1','station_name':'Test','station_latitude':'50.4','station_longitude':'4.3',
              'river_name':'Meuse moyenne','TYPE_STATION':'Limnimètre','STA_PUBINT':'yes'}
        meta=[site,{**site,'station_no':'secret','STA_PUBINT':'no'},
              {**site,'station_no':'air','TYPE_STATION':'Station météorologique'}]
        base={'station_no':'L1','ts_id':'10','ts_name':'05-Hauteur.Complet','ts_unitsymbol':'m',
              'ts_value':.9,'timestamp':'2026-12-07T13:00:00+01:00'}
        rows=[base,{**base,'ts_id':'11','ts_name':'05-Temperature.Complet','ts_unitsymbol':'°C','ts_value':0},
              {**base,'station_no':'secret'},{**base,'station_no':'air'},
              {**base,'ts_id':'bad','ts_name':'05-Hauteur relative.Complet','ts_value':9},
              {**base,'ts_id':'unit','ts_unitsymbol':'mm','ts_value':9000}]
        station=wallonia(meta,rows,NOW)[0]
        self.assertEqual(station['river'],'Maas')
        self.assertEqual(len(wallonia(meta,rows,NOW)),1)
        self.assertEqual(station['items'][0]['value'],.9)
        self.assertEqual(station['items'][0]['time'],'2026-12-07T12:00:00+00:00')
        self.assertEqual(station['items'][1]['value'],0)
        self.assertTrue(all(i['provisional'] for i in station['items']))
        self.assertEqual(station['level_reference'],'local_gauge')

    def test_spw_fixed_cet_is_not_brussels_summertime_and_absolute_is_separate(self):
        summer=datetime(2026,7,10,14,tzinfo=timezone.utc)
        meta=[{'station_no':'7102','station_name':'Test','river_name':'Meuse moyenne','TYPE_STATION':'Limnimètre',
               'station_latitude':50.4,'station_longitude':5.2,'STA_PUBINT':''}]
        raw={'station_no':'7102','ts_name':'05-Hauteur absolue.Complet','ts_id':12,
             'ts_unitsymbol':'m','ts_value':52.4,'timestamp':'2026-07-10T12:00:00'}
        station=wallonia(meta,[raw],summer)[0]
        self.assertEqual(station['items'][0]['time'],'2026-07-10T11:00:00+00:00')
        self.assertEqual(station['items'][0]['unit'],'m DNG')
        self.assertEqual(station['level_datum'],'DNG')
        self.assertTrue(station['id'].endswith('-dng'))

    def test_kisters_tabular_responses_and_changed_instrument_history(self):
        self.assertEqual(tabular([['station_no','river_name'],['L1','Semois']])[0]['river_name'],'Semois')
        data={'id':'match','lat':50,'lon':4,'items':[{'label':TEMP,'unit':'°C','value':11,
              'time':'2026-12-07T12:00:00+00:00','source_series':'old'}],
              'history':{TEMP:[{'t':'2026-12-07T12:00:00+00:00','v':11}]}}
        incoming={**data,'items':[{'label':TEMP,'unit':'°C','value':6,
                  'time':'2026-12-07T13:00:00+00:00','source_series':'new'}],'history':{}}
        result=merge([incoming],[data],NOW)[0]
        self.assertEqual(len(result['history'][TEMP]),1)
        self.assertEqual(result['history'][TEMP][0]['v'],6)
