"""Current, shallow sea-water temperatures from public European buoy APIs.

No credentials or web-page scraping. All timestamps come from the provider;
old/missing readings never become current by virtue of a successful fetch.
"""
import csv
import io
import math
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

IRISH_DATASET = "https://erddap.marine.ie/erddap/tabledap/IWBNetwork"
FMI_WFS = "https://opendata.fmi.fi/wfs/eng"
SMHI_DATA = "https://opendata-download-ocobs.smhi.se/api/version/1.0/parameter/5/station-set/all/period/latest-day/data.json"
NDBC_LATEST = "https://www.ndbc.noaa.gov/data/latest_obs/latest_obs.txt"
OGS_ERDDAP = "https://nodc.ogs.it/erddap/tabledap"
ARPAE_MARINE = "https://apps.arpae.it/REST/meteo_marefe"
CMEMS_PRODUCT = "INSITU_MED_PHYBGCWAV_DISCRETE_MYNRT_013_035"
CMEMS_DATA = ("https://s3.waw3-1.cloudferro.com/mdl-native-03/native/" + CMEMS_PRODUCT +
              "/cmems_obs-ins_med_phybgcwav_mynrt_na_irr_202311/latest")
CMEMS_DOI = "https://doi.org/10.48670/moi-00044"
CMEMS_LICENSE = "https://marine.copernicus.eu/user-corner/service-commitments-and-licence"
FRESH = timedelta(hours=24)


def get_bytes(url):
    request = urllib.request.Request(url, headers={
        "User-Agent": "PetriKlar/1.0 (public marine temperature map; www.petriklar.com)",
        "Accept": "application/json, text/csv, application/xml, text/xml",
    })
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read()


def utc_time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (TypeError, ValueError):
        return None


def valid(value, observed, now):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or not -2 <= number <= 40 or observed is None:
        return None
    if not timedelta(0) <= now - observed < FRESH:
        return None
    return number


def iso(observed):
    return observed.isoformat(timespec="seconds").replace("+00:00", "Z")


def record(ident, name, sea, country, lat, lon, source, source_url, points,
           *, depth_m=None, depth_class=None, attribution=None, provisional=False,
           license_name=None, license_url=None):
    points = sorted(points, key=lambda point: point[0])
    observed, value = points[-1]
    item = {"label": "Wassertemperatur", "value": round(value, 2),
            "unit": "°C", "time": iso(observed), "source_url": source_url}
    if provisional:
        item["quality"] = "provisional"
    result = {"id": ident, "name": name, "river": sea, "country": country,
              "lat": lat, "lon": lon, "src": source, "source_url": source_url,
              "measurement_medium": "sea_water", "marine_temperature_depth_m": depth_m,
              "params": {"wt": True, "o2": False, "tr": False},
              "items": [item], "history": {"Wassertemperatur": [
                  {"t": iso(t), "v": round(v, 2)} for t, v in points[-30:]]}}
    if depth_class:
        result["marine_temperature_depth_class"] = depth_class
    if attribution:
        result["attribution"] = attribution
    if license_name and license_url:
        result.update(license=license_name, license_url=license_url)
    if provisional:
        result["data_note"] = "Vorläufiger, noch nicht geprüfter Messwert des Betreibers."
    return result


# WMO IDs of moored Met Office sites, checked against NDBC station metadata.
# Lightships are fixed observation sites too; identify them as such to users.
NDBC_FIXED = {
    "62029": ("K1", "Atlantik", 48.720, -12.430),
    "62050": ("E1", "Ärmelkanal", 50.000, -4.400),
    "62081": ("K2", "Atlantik", 51.000, -13.550),
    "62103": ("Channel Lightship", "Ärmelkanal", 49.900, -2.900),
    "62105": ("K4", "Atlantik", 55.410, -11.810),
    "62107": ("Sevenstones Lightship", "Atlantik", 50.102, -6.100),
    "62163": ("Brittany Buoy", "Atlantik", 47.550, -8.470),
    "62170": ("F3 Light Vessel", "Nordsee", 51.240, 2.000),
    "62304": ("Sandettie Lightship", "Ärmelkanal", 51.102, 1.800),
    "62305": ("Greenwich Lightship", "Ärmelkanal", 50.400, 0.000),
    "62442": ("PAP", "Atlantik", 49.000, -16.500),
    "64045": ("K5", "Atlantik", 59.150, -11.790),
    "64046": ("K7", "Atlantik", 60.483, -4.167),
}


def ndbc_buoys(now=None, get=get_bytes):
    """Single near-real-time bulletin; fixed stations only, never ships/drifters."""
    now = now or datetime.now(timezone.utc)
    lines = get(NDBC_LATEST).decode("utf-8-sig").splitlines()
    required = ("#STN", "LAT", "LON", "YYYY", "MM", "DD", "hh", "mm", "WTMP")
    if not lines or not set(required).issubset(cols := lines[0].split()):
        raise ValueError("Unexpected NDBC latest_obs header")
    if len(lines) < 2 or lines[1].split()[cols.index("WTMP")] != "degC":
        raise ValueError("NDBC WTMP is not in Celsius")
    ix = {key: cols.index(key) for key in required}
    out = {}
    for line in lines[2:]:
        fields = line.split()
        if len(fields) != len(cols) or (ident := fields[ix["#STN"]]) not in NDBC_FIXED:
            continue
        name, sea, ref_lat, ref_lon = NDBC_FIXED[ident]
        try:
            lat, lon = (float(fields[ix[key]]) for key in ("LAT", "LON"))
            observed = datetime(*(int(fields[ix[key]]) for key in required[3:8]), tzinfo=timezone.utc)
        except ValueError:
            continue
        if not (abs(lat-ref_lat) < .25 and abs(lon-ref_lon) < .35):
            continue
        value = valid(fields[ix["WTMP"]], observed, now)
        if value is None or (ident in out and out[ident][0] >= observed):
            continue
        credit = "UK Met Office / Météo-France via NOAA/NDBC" if ident == "62163" else "UK Met Office via NOAA/NDBC"
        out[ident] = (observed, record(f"marine-ndbc-{ident}", name, sea, "GB", lat, lon,
            "ndbc-marine", f"https://www.ndbc.noaa.gov/station_page.php?station={ident}",
            [(observed, value)], depth_class="surface", attribution=credit, provisional=True,
            license_name="UK Open Government Licence", license_url="https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"))
    return [out[ident][1] for ident in sorted(out)]


# Only offshore moorings. The MALO network measures the Marano-Grado lagoon,
# which must not be used to colour the open Adriatic.
OGS_FIXED = {
    "E2M3A_TS": ("E2M3A – Südadria", 41.5277, 18.0824167, "TEMP", "SBE37O", "OGS / EMSO"),
    "MAMBO2_TS": ("MAMBO 2", 45.6026667, 13.1506667, "TEMP", None, "Protezione Civile FVG / OGS"),
    "MAMBO3_TS": ("MAMBO 3", 45.6431667, 13.5113333, "TEMP", None, "Protezione Civile FVG / OGS"),
    "MAMBO4_TS": ("MAMBO 4", 45.594467, 13.343814, "TEMP", None, "Protezione Civile FVG / OGS"),
}
CC_BY = "https://creativecommons.org/licenses/by/4.0/"


def ogs_buoy(dataset, now=None, get=get_bytes):
    """OGS ocean observations at a single verified shallow horizon."""
    from urllib.error import HTTPError
    now = now or datetime.now(timezone.utc)
    name, ref_lat, ref_lon, temp, sensor, credit = OGS_FIXED[dataset]
    wanted = f"time,latitude,longitude,depth,{temp},{temp}_QC" + (",sensor_id" if sensor else "")
    since = urllib.parse.quote(iso(now - FRESH), safe=":-")
    url = f"{OGS_ERDDAP}/{dataset}.csv?{wanted}&time%3E={since}&depth%3E=0&depth%3C=5&{temp}%21=NaN"
    try:
        lines = get(url).decode("utf-8-sig").splitlines()
    except HTTPError as e:
        if e.code == 404 and b"no matching results" in e.read(4096):
            return []
        raise
    if len(lines) < 2 or lines[0].split(",") != wanted.split(",") or lines[1].split(",")[4] != "degC":
        raise ValueError(f"Unexpected OGS {dataset} response")
    by_depth = {}
    for row in csv.DictReader([lines[0], *lines[2:]]):
        flag = row.get(f"{temp}_QC")
        if flag not in ("1", "2") or sensor and row.get("sensor_id") != sensor:
            continue
        try:
            depth, lat, lon = (float(row[key]) for key in ("depth", "latitude", "longitude"))
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 <= depth <= 5 and abs(lat-ref_lat) < .03 and abs(lon-ref_lon) < .03):
            continue
        observed = utc_time(row.get("time"))
        value = valid(row.get(temp), observed, now)
        if value is not None:
            readings = by_depth.setdefault(depth, {})
            if observed not in readings or flag < readings[observed][1]:
                readings[observed] = (value, flag)
    if not by_depth:
        return []
    depth = min(by_depth)
    readings = by_depth[depth]
    return [record("marine-it-ogs-"+dataset.removesuffix("_TS").lower(), name, "Adria", "IT", ref_lat, ref_lon,
        "ogs-marine", f"{OGS_ERDDAP}/{dataset}.html", [(t, r[0]) for t, r in readings.items()],
        depth_m=depth, attribution=credit, provisional=readings[max(readings)][1] == "2",
        license_name="CC BY 4.0", license_url=CC_BY)]


def ogs_buoys(now=None, get=get_bytes):
    # One slow/unavailable dataset must not delay the other feeds serially.
    now = now or datetime.now(timezone.utc)
    rows = []
    with ThreadPoolExecutor(max_workers=4) as executor:
        for dataset, future in [(key, executor.submit(ogs_buoy, key, now, get)) for key in OGS_FIXED]:
            try:
                rows.extend(future.result())
            except Exception as error:
                print(f"::warning::OGS {dataset}: {error}")
    return rows


def arpae_buoys(now=None, get=get_bytes):
    """Offshore Nausicaa 2 and Calipso; exclude the same feed's lagoon sites."""
    import json
    now = now or datetime.now(timezone.utc)
    rows = json.loads(get(ARPAE_MARINE + "/?sort=_id"))["_items"]
    stations = {"53146": ("Nausicaa 2", 44.214583, 12.47587),
                "53450": ("Calipso", 44.428667, 12.521833)}
    out = []
    cutoff_day = (now - FRESH).strftime("%Y%m%d")
    for station in rows:
        ident = str(station.get("_id"))
        if ident not in stations:
            continue
        expected, ref_lat, ref_lon = stations[ident]
        meta = station.get("anagrafica") or {}
        try:
            lon, lat = meta["geometry"]["coordinates"]
            if meta.get("nome") != expected or not (abs(lat-ref_lat) < .03 and abs(lon-ref_lon) < .03):
                continue
        except (KeyError, TypeError, ValueError):
            continue
        points = []
        for day, samples in (station.get("dati") or {}).items():
            if day < cutoff_day:
                continue
            for hour, sample in samples.items():
                # The official plotting client explicitly parses these keys as UTC.
                try:
                    observed = datetime.strptime(day+hour, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                value = valid(sample.get("temperatura_acqua_mare_media_30min"), observed, now)
                if value is not None:
                    points.append((observed, value))
        if points:
            out.append(record(f"marine-it-arpae-{ident}", expected, "Adria", "IT", lat, lon,
                "arpae-marine", ARPAE_MARINE+"/?sort=_id", points, depth_class="surface",
                attribution="Arpae Emilia-Romagna", provisional=True,
                license_name="CC BY 4.0", license_url=CC_BY))
    return out


# Published as Copernicus Marine In Situ data, not taken from operator portals.
# Fixed offshore stations only; Cabrera, Ciutadella and Pollensa are near-port.
# Ibiza's feed encodes the approved surface channel at DEPH=-1 despite
# positive=down. Select that exact channel without reporting an inferred depth.
CMEMS_FIXED = {
    "61141": ("Canal de Ibiza", "Mittelmeer", "ES", 38.8138, .808467, -1.0, "SOCIB"),
    "HERAKLION": ("Heraklion Coastal Buoy", "Mittelmeer", "GR", 35.4342, 25.0792, 1.0, "HCMR / POSEIDON"),
    "VIDA": ("Vida", "Adria", "SI", 45.5488, 13.550525, 2.5, "NIB Marine Biology Station"),
}


def cmems_readings(blob, ident, now, fixed=CMEMS_FIXED):
    """Same sensor/horizon across files; ignore untested, modeled and bad data."""
    from netCDF4 import Dataset
    _, _, _, ref_lat, ref_lon, wanted_depth, _ = fixed[ident]
    with Dataset("buoy.nc", memory=blob) as dataset:
        if (getattr(dataset, "platform_code", "").strip() != ident or
                getattr(dataset, "source", "").strip().lower() != "moored surface buoy" or
                getattr(dataset, "license", "").strip() != CMEMS_LICENSE):
            return {}
        v = dataset.variables
        lat, lon = (float(v[key][...].item()) for key in ("LATITUDE", "LONGITUDE"))
        if not (abs(lat-ref_lat) < .05 and abs(lon-ref_lon) < .05):
            return {}
        if (v["DEPH"].dimensions != ("DEPTH",) or v["DEPH"].units != "m" or
                v["TIME"].units != "days since 1950-01-01T00:00:00Z" or
                v["TEMP"].units not in ("degrees_C", "degree_C") or
                v["TEMP"].dimensions != ("TIME", "DEPTH") or v["TEMP_QC"].dimensions != ("TIME", "DEPTH")):
            return {}
        depths = v["DEPH"][:].tolist()
        if depths.count(wanted_depth) != 1:
            return {}
        i = depths.index(wanted_depth)
        archive_epoch = datetime(1950, 1, 1, tzinfo=timezone.utc)
        points = {}
        for days, tc, raw, qc in zip(v["TIME"][:].tolist(), v["TIME_QC"][:].tolist(),
                                     v["TEMP"][:, i].tolist(), v["TEMP_QC"][:, i].tolist()):
            if days is None or tc not in (1, 2) or qc not in (1, 2):
                continue
            observed = archive_epoch + timedelta(seconds=round(days*86400))
            val = valid(raw, observed, now)
            if val is not None:
                points[observed] = (val, tc == 2 or qc == 2)
        return points


def cmems_buoys(now=None, get=get_bytes):
    from urllib.error import HTTPError
    import netCDF4  # only this source depends on the optional NetCDF reader
    now = now or datetime.now(timezone.utc)
    days = [(now - timedelta(days=offset)).strftime("%Y%m%d") for offset in (1, 0)]
    jobs = [(ident, f"{CMEMS_DATA}/{day}/MO_TS_MO_{ident}_{day}.nc")
            for ident in CMEMS_FIXED for day in days]
    points = {}
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [(ident, executor.submit(get, url)) for ident, url in jobs]
        for ident, future in futures:
            # Fetch in parallel, but decode serially: NetCDF/HDF5 is not thread-safe.
            try:
                points.setdefault(ident, {}).update(cmems_readings(future.result(), ident, now))
            except HTTPError as error:
                if error.code not in (403, 404):
                    print(f"::warning::Copernicus Marine {ident}: {error}")
            except Exception as error:
                print(f"::warning::Copernicus Marine {ident}: {error}")
    rows = []
    for ident, readings in points.items():
        if not readings:
            continue
        name, sea, country, lat, lon, depth, credit = CMEMS_FIXED[ident]
        rows.append(record(f"marine-cmems-{ident.lower()}", name, sea, country, lat, lon,
            "cmems-marine", CMEMS_DOI, [(t, r[0]) for t, r in readings.items()],
            depth_m=depth if depth >= 0 else None, depth_class="surface" if depth < 0 else None,
            attribution=f"{credit} · E.U. Copernicus Marine Service Information (DOI 10.48670/moi-00044)",
            provisional=readings[max(readings)][1], license_name="Copernicus Marine Service Licence",
            license_url=CMEMS_LICENSE))
    return rows


def irish_buoys(now=None, get=get_bytes):
    """Marine Institute ERDDAP: only anchored M2--M6, not archive IDs."""
    now = now or datetime.now(timezone.utc)
    since = iso(now - timedelta(hours=30))
    url = (f"{IRISH_DATASET}.csv?station_id,latitude,longitude,time,SeaTemperature"
           f"&time%3E%3D{urllib.parse.quote(since, safe=':-')}")
    lines = get(url).decode("utf-8-sig").splitlines()
    rows = csv.DictReader([lines[0], *lines[2:]]) if len(lines) >= 2 else []
    grouped = {}
    for row in rows:
        ident = row.get("station_id", "")
        if ident not in {"M2", "M3", "M4", "M5", "M6"}:
            continue
        observed = utc_time(row.get("time"))
        value = valid(row.get("SeaTemperature"), observed, now)
        if value is None:
            continue
        try:
            lat, lon = float(row["latitude"]), float(row["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (48 <= lat <= 57 and -18 <= lon <= -4):
            continue
        grouped.setdefault(ident, []).append((observed, value, lat, lon))
    result = []
    for ident, readings in sorted(grouped.items()):
        readings.sort()
        lat, lon = readings[-1][2:]
        sea = "Irische See" if ident == "M2" else "Keltische See" if ident == "M5" else "Atlantik"
        # The provider calls this SeaTemperature variable sea-surface
        # temperature but does not publish an exact sensor depth in ERDDAP.
        result.append(record(f"marine-ie-{ident.lower()}", f"Marine-Bojenstation {ident}",
                             sea, "IE", lat, lon, "marine-institute",
                             f"{IRISH_DATASET}.html", [(t, v) for t, v, _, _ in readings],
                             depth_class="surface",
                             attribution="Marine Institute (Ireland), CC BY 4.0"))
    return result


def fmi_url(query, **options):
    parameters = {"service": "WFS", "version": "2.0.0", "request": "GetFeature",
                  "storedquery_id": query, **options}
    return FMI_WFS + "?" + urllib.parse.urlencode(parameters)


def fmi_buoys(now=None, get=get_bytes):
    """FMI WFS: current members of the official buoy network, twater only."""
    now = now or datetime.now(timezone.utc)
    catalog_url = fmi_url("fmi::ef::stations", networkid="137")
    catalog = ET.fromstring(get(catalog_url))
    stations = {}
    for facility in catalog.findall(".//{*}EnvironmentalMonitoringFacility"):
        identifier = facility.find("{*}identifier")
        name = facility.find("{*}name")
        position = facility.find(".//{*}pos")
        if identifier is None or name is None or position is None:
            continue
        try:
            lat, lon = map(float, position.text.split()[:2])  # EPSG:4258 axis order
        except (AttributeError, ValueError):
            continue
        if 53 <= lat <= 67 and 18 <= lon <= 31:
            stations[identifier.text] = (name.text, lat, lon)
    observations_url = fmi_url("fmi::observations::wave::timevaluepair",
                               parameters="twater", starttime=iso(now - timedelta(hours=30)))
    observations = ET.fromstring(get(observations_url))
    result = []
    for member in observations.findall("{*}member"):
        prop = member.find(".//{*}observedProperty")
        if prop is None or "param=twater" not in prop.attrib.get("{http://www.w3.org/1999/xlink}href", ""):
            continue
        identifier = member.find(".//{*}Location/{*}identifier")
        station = stations.get(identifier.text if identifier is not None else None)
        if not station:
            continue
        # At most one sample per UTC hour in the small public map packet.
        buckets = {}
        for sample in member.findall(".//{*}MeasurementTVP"):
            time = sample.find("{*}time")
            temp = sample.find("{*}value")
            observed = utc_time(time.text if time is not None else None)
            value = valid(temp.text if temp is not None else None, observed, now)
            if value is not None:
                buckets[observed.replace(minute=0, second=0, microsecond=0)] = (observed, value)
        if not buckets:
            continue
        name, lat, lon = station
        result.append(record(f"marine-fi-{identifier.text}", name, "Ostsee", "FI",
                             lat, lon, "fmi-marine", observations_url,
                             sorted(buckets.values()), depth_class="surface",
                             attribution="Finnish Meteorological Institute (FMI), CC BY 4.0"))
    return result


def smhi_buoys(now=None, get=get_bytes):
    """SMHI ocean observations: anchored wave buoys, not ferryboxes/harbors."""
    import json
    now = now or datetime.now(timezone.utc)
    payload = json.loads(get(SMHI_DATA))
    if payload.get("parameter", {}).get("key") != "5":
        raise ValueError("SMHI response is not sea temperature parameter 5")
    result = []
    for station in payload.get("station", []):
        name = str(station.get("name") or "")
        # A buoy in a sheltered fjord is not representative of the open sea.
        if not re.search(r"\bvågboj\b", name, re.I) or "fjord" in name.casefold():
            continue
        try:
            lat, lon = float(station["latitude"]), float(station["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (55 <= lat <= 66 and 10 <= lon <= 24):
            continue
        points = []
        for row in station.get("value", []):
            # Y = suspect/aggregated, G = approved, O = unchecked provisional.
            if str(row.get("quality") or "") not in ("G", "O"):
                continue
            try:
                depth = float(row["depth"])
                observed = datetime.fromtimestamp(float(row["date"]) / 1000, timezone.utc)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if not 0 <= depth <= 5:
                continue
            value = valid(row.get("value"), observed, now)
            if value is not None:
                points.append((observed, value, row["quality"], depth))
        if not points:
            continue
        points.sort()
        observed, value, quality, depth = points[-1]
        sea = "Nordsee" if lon < 12.5 else "Ostsee"
        station_url = f"https://opendata-download-ocobs.smhi.se/api/version/1.0/parameter/5/station/{station['key']}.json"
        result.append(record(f"marine-se-{station['key']}", name, sea, "SE", lat, lon,
                             "smhi-marine", station_url,
                             [(t, v) for t, v, _, _ in points], depth_m=depth,
                             attribution="SMHI (Swedish Meteorological and Hydrological Institute)",
                             provisional=quality == "O"))
    return result
