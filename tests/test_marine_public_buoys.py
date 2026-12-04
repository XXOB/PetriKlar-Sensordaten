import json
import unittest
from datetime import datetime, timedelta, timezone

import marine_public_buoys as marine


NOW = datetime(2026, 12, 4, 21, 0, tzinfo=timezone.utc)


class PublicMarineBuoysTest(unittest.TestCase):
    def test_irish_only_current_anchored_surface_readings(self):
        csv = ("station_id,latitude,longitude,time,SeaTemperature\n"
               ",degrees_north,degrees_east,UTC,degrees_C\n"
               "M2,53.48,-5.43,2026-12-04T20:00:00Z,10.5\n"
               "M3,51.21,-10.54,2026-12-03T20:00:00Z,10.5\n"
               "M4-Archive,54.66,-9.06,2026-12-04T20:00:00Z,10.5\n"
               "M5,51.69,-6.70,2026-12-04T20:00:00Z,NaN\n")
        urls = []
        rows = marine.irish_buoys(NOW, lambda url: urls.append(url) or csv.encode())
        self.assertIn("time%3E%3D", urls[0])
        self.assertEqual([row["id"] for row in rows], ["marine-ie-m2"])
        self.assertEqual(rows[0]["marine_temperature_depth_class"], "surface")
        self.assertIsNone(rows[0]["marine_temperature_depth_m"])

    def test_fmi_requires_catalogued_buoy_and_twater(self):
        catalog = b'''<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs/2.0"
            xmlns:ef="http://inspire.ec.europa.eu/schemas/ef/4.0"
            xmlns:gml="http://www.opengis.net/gml/3.2"><wfs:member>
            <ef:EnvironmentalMonitoringFacility><gml:identifier>134220</gml:identifier>
            <gml:name>Northern Baltic buoy</gml:name><gml:pos>59.25 21.00</gml:pos>
            </ef:EnvironmentalMonitoringFacility></wfs:member></wfs:FeatureCollection>'''
        obs = b'''<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs/2.0"
            xmlns:om="http://www.opengis.net/om/2.0"
            xmlns:xlink="http://www.w3.org/1999/xlink"
            xmlns:target="http://xml.fmi.fi/namespace/om/atmosphericfeatures/1.1"
            xmlns:gml="http://www.opengis.net/gml/3.2"
            xmlns:wml2="http://www.opengis.net/waterml/2.0"><wfs:member>
            <om:observedProperty xlink:href="https://opendata.fmi.fi/meta?param=twater"/>
            <target:Location><gml:identifier>134220</gml:identifier></target:Location>
            <wml2:MeasurementTVP><wml2:time>2026-12-04T20:30:00Z</wml2:time>
            <wml2:value>7.5</wml2:value></wml2:MeasurementTVP>
            </wfs:member></wfs:FeatureCollection>'''
        rows = marine.fmi_buoys(NOW, lambda url: catalog if "ef%3A%3Astations" in url else obs)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["items"][0]["value"], 7.5)
        self.assertEqual(rows[0]["country"], "FI")

    def test_smhi_rejects_ferry_fjord_and_suspect_measurement(self):
        def station(ident, name, quality="G"):
            return {"key": str(ident), "name": name, "latitude": 58.5,
                    "longitude": 10.9, "value": [{"date": int((NOW-timedelta(hours=1)).timestamp()*1000),
                    "value": 8.0, "quality": quality, "depth": "0"}]}
        payload = {"parameter": {"key": "5"}, "station": [
            station(1, "Väderöarna Vågboj", "O"), station(2, "Ferrybox"),
            station(3, "Brofjorden Vågboj"), station(4, "Other Vågboj", "Y")]}
        rows = marine.smhi_buoys(NOW, lambda _: json.dumps(payload).encode())
        self.assertEqual([row["id"] for row in rows], ["marine-se-1"])
        self.assertEqual(rows[0]["items"][0]["quality"], "provisional")

    def test_future_and_24_hour_old_values_rejected(self):
        self.assertIsNone(marine.valid(9, NOW+timedelta(minutes=1), NOW))
        self.assertIsNone(marine.valid(9, NOW-timedelta(hours=24), NOW))
        self.assertIsNone(marine.valid(float("nan"), NOW, NOW))


if __name__ == "__main__":
    unittest.main()
