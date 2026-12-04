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
from datetime import datetime, timedelta, timezone

IRISH_DATASET = "https://erddap.marine.ie/erddap/tabledap/IWBNetwork"
FMI_WFS = "https://opendata.fmi.fi/wfs/eng"
SMHI_DATA = "https://opendata-download-ocobs.smhi.se/api/version/1.0/parameter/5/station-set/all/period/latest-day/data.json"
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
           *, depth_m=None, depth_class=None, attribution=None, provisional=False):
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
    if provisional:
        result["data_note"] = "Vorläufiger, noch nicht geprüfter Messwert des Betreibers."
    return result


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
