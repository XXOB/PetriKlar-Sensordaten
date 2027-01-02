import json
from datetime import datetime,timedelta,timezone
from pathlib import Path
import tempfile
import unittest
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import regional_temperature_map as R
NOW=datetime(2027,1,1,20,tzinfo=timezone.utc)
class RegionalMapTests(unittest.TestCase):
 def test_observations_keep_the_source_clock_and_never_turn_absence_into_zero(self):
  for value in [None,'',False,'NaN',90]:self.assertIsNone(R.observation(value,NOW.isoformat(),NOW))
  self.assertEqual(R.observation(0,NOW.isoformat(),NOW)['value'],0)
  self.assertEqual(R.observation(50,NOW.isoformat(),NOW,'°F')['value'],10)
  self.assertIsNone(R.observation(4,(NOW+timedelta(hours=1)).isoformat(),NOW))
 def test_packets_are_split_by_waterbody_and_histories_are_not_in_current_payloads(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);(root/'assets/data').mkdir(parents=True)
   (root/'assets/data/regional-temperature-geometries.json').write_bytes((R.ROOT/'assets/data/regional-temperature-geometries.json').read_bytes())
   def request(url):
    if 'imgw' in url:return [
     {'id_stacji':'154160110','stacja':'Ustka','rzeka':'Bałtyk','lat':'54.5881','lon':'16.8539','temperatura_wody':'5.5','temperatura_wody_data_pomiaru':'2027-01-01 06:00:00'},
     {'id_stacji':'154190200','stacja':'Nowy świat - zalew','rzeka':'Zalew Wiślany','lat':54.3506,'lon':19.3128,'temperatura_wody':'4','temperatura_wody_data_pomiaru':'2027-01-01 06:00:00'},
     {'id_stacji':'154210060','stacja':'Przystań','rzeka':'Jez. Mamry','lat':54.19,'lon':21.65,'temperatura_wody':'15.2','temperatura_wody_data_pomiaru':'2026-09-30 06:00:00'}]
    return {'data':[{'t':'2027-01-01 19:00','v':'3.1','f':'0,0,0'}]}
   result=R.collect(root,request,NOW);self.assertEqual(len(result),17)
   coast=R.read(root/'packets/regional-temperature-map/pl-coast.json');row=coast['stations'][0]
   self.assertEqual(row['name'],'Ustka');self.assertEqual(row['measurement_medium'],'sea_water')
   self.assertEqual(row['items'][0]['value'],5.5);self.assertEqual(row['items'][0]['time'],'2027-01-01T06:00:00+00:00')
   self.assertNotIn('history',row)
   lagoon=next(s for s in coast['stations'] if s['id']=='pl-imgw-154190200')
   self.assertEqual(lagoon['water_body_type'],'lagoon');self.assertEqual(lagoon['measurement_medium'],'inland_water')
   mamry=R.read(root/'packets/regional-temperature-map/pl-mamry.json');self.assertEqual(mamry['fresh_station_count'],0)
   self.assertEqual(mamry['stations'][0]['items'],[]);self.assertEqual(mamry['stations'][0]['last_observation']['value'],15.2)
   superior=R.read(root/'packets/regional-temperature-map/us-superior.json');self.assertEqual(superior['fresh_station_count'],2)
   first=R.read(root/'packets/regional-temperature-map/history/pl-coast.json')
   R.collect(root,request,NOW+timedelta(minutes=30));second=R.read(root/'packets/regional-temperature-map/history/pl-coast.json')
   self.assertEqual(first['stations'],second['stations'],'Repeated fetches do not create fake observations')
 def test_changed_instrument_does_not_mix_histories(self):
  old={'s':{'source_series':'old','values':[{'t':'2027-01-01T19:00:00Z','v':9}]}}
  result=R.retain_history(old,[{'id':'s','source_series':'new','last_observation':{'value':3,'time':'2027-01-01T20:00:00Z'}}],NOW)
  self.assertEqual([p['v'] for p in result['s']['values']],[3])
 def test_manifest_has_three_polish_and_five_american_rivers_and_lakes(self):
  waters=R.read(R.ROOT/'assets/data/regional-temperature-geometries.json')['waters']
  for country,n in [('PL',3),('US',5)]:
   for kind in ['river','lake']:self.assertEqual(sum(w['country']==country and w['kind']==kind for w in waters),n)
  self.assertTrue(any(w['id']=='pl-coast' for w in waters))
if __name__=='__main__':unittest.main()
