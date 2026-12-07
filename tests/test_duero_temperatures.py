import unittest
from datetime import datetime

from fetch_river_sensor_additions import parse_duero_temperatures

NOW=datetime.fromisoformat('2026-12-06T20:00:00+00:00').timestamp()
GEOMETRY={'features':[{'properties':{'name':'Duero'},
                       'geometry':{'type':'LineString','coordinates':[[-5.8,41.5],[-5.5,41.5]]}}]}


def feature(**props):
    row={'id':'EC205','id_te':'EC205_EATE01','river':'Duero','comm':0,
         'name':'Zamora','ta_value':16,'te_value':4.5,'timestamp':NOW-1800}
    row.update(props)
    return {'properties':row,'geometry':{'type':'Point','coordinates':[-5.7,41.5]}}


class DueroTests(unittest.TestCase):
    def test_selects_water_with_source_timestamp_and_provisional_flag(self):
        first=parse_duero_temperatures({'features':[feature()]},GEOMETRY,NOW,[])
        reading=first[0]['items'][0]
        self.assertEqual(reading['value'],4.5)
        self.assertTrue(reading['provisional'])
        self.assertEqual(reading['time'],'2026-12-06T19:30:00+00:00')
        older=parse_duero_temperatures({'features':[feature(te_value=2,timestamp=NOW-2000)]},GEOMETRY,NOW,first)
        self.assertEqual(older[0]['items'][0],reading)
        latest=parse_duero_temperatures({'features':[feature(te_value=5,timestamp=NOW+480)]},GEOMETRY,NOW,first)
        self.assertEqual(latest[0]['items'][0]['value'],5)
        self.assertEqual(len(latest[0]['history']['Wassertemperatur']),2)

    def test_never_treats_air_bad_communication_or_old_values_as_water(self):
        rows=[feature(te_value=None),feature(te_value=-1.7),feature(timestamp=NOW-90000),
              feature(comm=1)]
        self.assertEqual(parse_duero_temperatures({'features':rows},GEOMETRY,NOW,[]),[])
        off=feature()
        off['geometry']['coordinates'][1]=42
        self.assertEqual(parse_duero_temperatures({'features':[off]},GEOMETRY,NOW,[]),[])

    def test_tributary_is_available_under_its_own_name(self):
        rows=parse_duero_temperatures({'features':[feature(river='Pisuerga')]},GEOMETRY,NOW,[])
        self.assertEqual(rows[0]['river'],'Pisuerga')
        self.assertEqual(rows[0]['water_body_type'],'river')
