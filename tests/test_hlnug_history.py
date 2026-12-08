import unittest
from unittest.mock import patch
from datetime import datetime, timezone
import temperature_sources as feeds


class HlnugHistoryTests(unittest.TestCase):
    now = int(datetime(2026,12,8,8,0,tzinfo=timezone.utc).timestamp())

    def chart(self, url):
        parts=url.split('?')[0].split('/')
        parameter,start,end=map(int,parts[-3:])
        self.assertLessEqual(end-start,86400)
        # Model the real API's silent first-48-record cap.
        data=[[t*1000,5.1 if parameter==150 else 10.2]
              for t in range(start+1800,end+1,1800)][:48]
        return [{'data':data}]

    def test_daily_chunks_keep_latest_day_and_full_week(self):
        with patch.object(feeds,'fetch_json',side_effect=self.chart) as fetch:
            points=feeds.hlnug_days('2100',150,self.now,8)
        self.assertEqual(fetch.call_count,8)
        self.assertEqual(len(points),8*48)
        self.assertEqual(points[-1],{'t':self.now*1000,'v':5.1})
        self.assertLess(points[0]['t'],(self.now-7*86400)*1000)
        self.assertEqual(len({p['t'] for p in points}),len(points))

    def test_missing_day_is_not_filled_or_retimed(self):
        def partial(url):
            if f'/{self.now-86400}/{self.now}?' in url:raise OSError('latest day unavailable')
            return self.chart(url)
        with patch.object(feeds,'fetch_json',side_effect=partial):
            points=feeds.hlnug_days('2100',150,self.now,2)
        self.assertEqual(len(points),48)
        self.assertEqual(points[-1]['t'],(self.now-86400)*1000)

    def test_all_continuous_sites_include_oxygen_and_keep_banks_separate(self):
        stations=[{'stationId':sid,'displayName':name,'isConti':1,'lastTimestampValueType1':self.now,'lat':50,'lon':8}
                  for sid,name in [(2100,'Main, Bischofsheim, Messstation rechtes Ufer'),
                                   (2101,'Main, Bischofsheim, Messstation linkes Ufer'),
                                   (2150,'Nidda, Frankfurt-Nied, Messstation')]]
        def fetch(url):return stations if 'getThemeStations' in url else self.chart(url)
        with patch.object(feeds,'fetch_json',side_effect=fetch),patch.object(feeds.time,'time',return_value=self.now):
            rows=feeds.hlnug()
        self.assertEqual(len(rows),3)
        self.assertNotEqual(rows[0]['name'],rows[1]['name'])
        for row in rows:
            self.assertEqual({i['label'] for i in row['items']},{'Wassertemperatur','Sauerstoff'})
            for label in ('Wassertemperatur','Sauerstoff'):
                self.assertGreaterEqual(len(row['history'][label]),190)
                self.assertEqual(row['history'][label][-1]['t'],'2026-12-08T08:00+00:00')
