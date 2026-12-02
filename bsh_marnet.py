"""Near-surface, dated MARNET sea-water temperatures from the official BSH STA.

Wave-only, deep and stale datastreams are never promoted to map measurements.
"""
import json
import math
import re
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://gdi.bsh.de/52n-sensorthings-webapp/v1.1"
THINGS = {
    "Nordseeboje 2": "northSeaBuoyII",
    "Nordseeboje 3": "northSeaBuoyIII",
    "FINO 1": "fINO1",
    "FINO 3": "fINO3",
    "Darßer Schwelle": "buoyDarsserSchwelle1",
    "Oder Bank": "oderBankBuoy",
    "Arkona Becken": "arkona",
    "FINO 2": "fINO2Platform",
    "Deutsche Bucht": "deutscheBuchtBuoy",
    "Ems": "unmannedLightshipTWEms",
    "Kiel": "kielLighthouse",
    "Fehmarn Belt": "fehmarnBeltBuoy",
}


def get_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": "PetriKlar/1.0 (sea-water temperature map)", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=16) as response:
        return json.load(response)


def parse_time(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def candidate_streams(payload, now):
    candidates = []
    for stream in payload.get("value", []):
        match = re.search(r":(-?\d+(?:\.\d+)?):sea_water_temperature:", stream.get("name", ""))
        if not match or stream.get("unitOfMeasurement", {}).get("symbol") not in ("degC", "°C"):
            continue
        depth = abs(float(match.group(1)))
        if depth > 5:
            continue
        end = parse_time(str(stream.get("phenomenonTime", "")).split("/")[-1])
        if end is None or not timedelta(0) <= now - end < timedelta(hours=24):
            continue
        candidates.append((depth, stream))
    return [stream for _, stream in sorted(candidates, key=lambda x: x[0])]


def station_measurement(name, now=None, get=get_json):
    now = now or datetime.now(timezone.utc)
    thing = THINGS.get(name)
    if not thing:
        return None
    thing_url = f"{API}/Things(urn:balticSea:station:{thing}:featuresOfInterest)"
    payload = get(thing_url + "/Datastreams?%24top=1000")
    for stream in candidate_streams(payload, now):
        ident = stream.get("@iot.id")
        if not ident:
            continue
        url = f"{API}/Datastreams({ident})/Observations?%24top=1&%24orderby=phenomenonTime%20desc"
        observations = get(url).get("value", [])
        if not observations:
            continue
        observation = observations[0]
        at = parse_time(observation.get("phenomenonTime"))
        try:
            value = float(observation.get("result"))
        except (ValueError, TypeError):
            continue
        if at is None or not timedelta(0) <= now - at < timedelta(hours=24) or not math.isfinite(value) or not -2 <= value <= 40:
            continue
        coords = stream.get("observedArea", {}).get("coordinates") or []
        try:
            lon, lat = map(float, coords[0][0][:2])
        except (ValueError, TypeError, IndexError):
            lon = lat = None
        depth = abs(float(re.search(r":(-?\d+(?:\.\d+)?):sea_water_temperature:", stream["name"]).group(1)))
        return {"value": round(value, 2), "time": at.isoformat().replace("+00:00", "Z"),
                "depth_m": depth, "lat": lat, "lon": lon,
                "source_url": observation.get("@iot.selfLink") or url, "thing_url": thing_url}
    return None
