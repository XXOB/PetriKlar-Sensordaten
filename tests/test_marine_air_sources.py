import io
import unittest
import zipfile
from datetime import datetime, timedelta, timezone

import bsh_marnet
import fetch_air_temperature as air


class MarineAirSources(unittest.TestCase):
    def test_bsh_prefers_fresh_shallow_water_temperature(self):
        now=datetime(2026,12,2,20,0,tzinfo=timezone.utc)
        def stream(depth, hours, ident):
            return {"name":f"x:-{depth}:sea_water_temperature:65", "@iot.id":ident,
                    "unitOfMeasurement":{"symbol":"degC"},
                    "phenomenonTime":"2020-01-01T00:00:00Z/"+(now-timedelta(hours=hours)).isoformat()}
        payload={"value":[stream(10,1,"deep"),stream(2,30,"old"),stream(3,1,"valid")]}
        self.assertEqual([s["@iot.id"] for s in bsh_marnet.candidate_streams(payload,now)],["valid"])

    def test_dwd_zip_uses_measured_tt10_and_real_utc_time(self):
        now=datetime(2026,12,2,20,30,tzinfo=timezone.utc)
        raw="STATIONS_ID;MESS_DATUM;  QN;PP_10;TT_10;TM5_10;RF_10;TD_10;eor\n44;202612021900;2;-999;5.2;-999;-999;-999;eor\n44;202612022020;2;-999;6.7;-999;-999;-999;eor\n"
        memory=io.BytesIO()
        with zipfile.ZipFile(memory,"w") as archive:archive.writestr("produkt.txt",raw)
        row=air.parse_zip(memory.getvalue(),{"id":"00044","name":"Test","lat":52.9,"lon":8.2},now)
        self.assertEqual(row["temperatureC"],6.7)
        self.assertEqual(row["observedAt"],"2026-12-02T20:20:00Z")
        self.assertIsNone(air.parse_zip(memory.getvalue(),{"id":"00044"},now+timedelta(hours=4)))


if __name__=="__main__":unittest.main()
