import json
import importlib.util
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

    def test_ndbc_only_fixed_verified_stations_and_original_time(self):
        blob = (b"#STN LAT LON YYYY MM DD hh mm WTMP\n"
                b"#text deg deg yr mo day hr mn degC\n"
                b"62029 48.720 -12.430 2026 12 04 20 00 14.1\n"
                b"62081 41.000 -13.550 2026 12 04 20 00 15.1\n"
                b"64045 59.150 -11.790 2026 12 04 20 00 MM\n"
                b"64046 60.483 -4.167 2026 12 02 20 00 11.1\n"
                b"62999 48.720 -12.430 2026 12 04 20 00 17.1\n")
        rows = marine.ndbc_buoys(NOW, lambda _: blob)
        self.assertEqual([r["id"] for r in rows], ["marine-ndbc-62029"])
        self.assertEqual(rows[0]["items"][0]["time"], "2026-12-04T20:00:00Z")
        self.assertEqual(rows[0]["items"][0]["quality"], "provisional")

    def test_ogs_uses_ctd_shallow_horizon_and_measured_good_values(self):
        blob = (b"time,latitude,longitude,depth,TEMP,TEMP_QC,sensor_id\n"
                b"UTC,degrees_north,degrees_east,m,degC,,\n"
                b"2026-12-04T20:59:00Z,41.5277,18.0824167,2,15.2,0,SBE37O\n"
                b"2026-12-04T20:58:00Z,41.5277,18.0824167,2,15.3,1,SAMI\n"
                b"2026-12-04T20:57:00Z,41.5277,18.0824167,35,13.3,1,SBE37O\n"
                b"2026-12-04T20:30:00Z,41.5277,18.0824167,2,15.4,1,SBE37O\n")
        rows = marine.ogs_buoy("E2M3A_TS", NOW, lambda _: blob)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["marine_temperature_depth_m"], 2)
        self.assertEqual(rows[0]["items"][0]["value"], 15.4)

    def test_arpae_utc_surface_parameter_and_whitelist(self):
        row = {"_id": "53450", "anagrafica": {"nome": "Calipso", "geometry": {"coordinates": [12.521833, 44.428667]}},
               "dati": {"20261204": {"1930": {"temperatura_acqua_mare_media_30min": 12.1},
                                     "2000": {"temperatura_aria": 8.3}}}}
        blob = json.dumps({"_items": [dict(row, _id="lagoon"), row]}).encode()
        rows = marine.arpae_buoys(NOW, lambda _: blob)
        self.assertEqual([r["id"] for r in rows], ["marine-it-arpae-53450"])
        self.assertEqual(rows[0]["items"][0]["time"], "2026-12-04T19:30:00Z")

    @unittest.skipUnless(importlib.util.find_spec("netCDF4"), "optional NetCDF reader")
    def test_cmems_uses_fixed_shallow_channel_and_valid_timestamps(self):
        from netCDF4 import Dataset
        ds = Dataset("test.nc", "w", format="NETCDF3_CLASSIC", memory=16384)
        ds.platform_code = "61141"
        ds.source = "moored surface buoy"
        ds.license = marine.CMEMS_LICENSE
        ds.createDimension("TIME", 3)
        ds.createDimension("DEPTH", 2)
        ds.createVariable("LATITUDE", "f8")[:] = 38.8138
        ds.createVariable("LONGITUDE", "f8")[:] = .808467
        depth = ds.createVariable("DEPH", "f8", ("DEPTH",))
        depth.units = "m"
        depth[:] = [-1, 25]
        time = ds.createVariable("TIME", "f8", ("TIME",))
        time.units = "days since 1950-01-01T00:00:00Z"
        epoch = datetime(1950, 1, 1, tzinfo=timezone.utc)
        time[:] = [(NOW-epoch-timedelta(hours=h)).total_seconds()/86400 for h in (2,1,-1)]
        ds.createVariable("TIME_QC", "i1", ("TIME",))[:] = [1,1,1]
        temp = ds.createVariable("TEMP", "f8", ("TIME","DEPTH"))
        temp.units = "degrees_C"
        temp[:] = [[18,14],[19,15],[20,16]]
        ds.createVariable("TEMP_QC", "i1", ("TIME","DEPTH"))[:] = [[1,1],[4,1],[1,1]]
        self.assertEqual(marine.cmems_readings(bytes(ds.close()), "61141", NOW),
                         {NOW-timedelta(hours=2): (18.0, False)})


if __name__ == "__main__":
    unittest.main()
