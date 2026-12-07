"""Contract tests for the multi-country surface-water feeds and app packet."""
import unittest
from datetime import datetime, timezone
from build_sensor_packets import app_packet
from open_water_networks import bolzano, england, france, item, merge, TEMP, LEVEL

NOW=datetime(2026,12,7,14,tzinfo=timezone.utc)

class OpenWaterTests(unittest.TestCase):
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
        packet=app_packet([data,guide],[],[gauge],NOW.isoformat(),lambda s: bool(s))
        self.assertEqual(len(packet['stations']),1)
        self.assertEqual([i['label'] for i in packet['stations'][0]['items']],[LEVEL])
        self.assertEqual(packet['stations'][0]['items'][0]['value'],0)
        self.assertNotIn('history',packet['stations'][0])
