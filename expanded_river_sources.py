"""Public, timestamped CHEbro SAICA temperature signals for PetriKlar."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE = "https://saica.chebro.es/"
SOURCE = "es-chebro-saica"
TEMP_PATTERN = re.compile(r"\btemperatura (?:del |de )?agua\b", re.I)


def fetch(url):
    with urlopen(Request(url, headers={"User-Agent": "PetriKlar/1.0", "Accept": "application/json"}),
                 timeout=16) as response:
        # CHEbro occasionally inserts a literal newline in station comments.
        return json.loads(response.read(5_000_001), strict=False)


def tags_and_stations(station_response, tag_response):
    stations = {int(r["estacion_codigo"]): r for r in station_response["data"] if r["estacion_activa"] == 1}
    tags = {}
    for r in tag_response["data"]:
        sid = int(r["tag_estacion"])
        if sid in stations and r["tag_activo"] == 1 and TEMP_PATTERN.search(r["tag_descripcion"]):
            tags.setdefault(sid, []).append(int(r["tag_codigo"]))
    if not stations or not tags:
        raise ValueError("Empty CHEbro temperature catalogue")
    # Do not silently mix two sensors at different depths.
    return [(stations[sid], ids[0]) for sid, ids in sorted(tags.items()) if len(set(ids)) == 1]


def station_water(st):
    sid = int(st["estacion_codigo"])
    name = re.sub(r"^ES\d+\s*-\s*", "", st["estacion_descripcion"], flags=re.I)
    if sid in (963, 965, 966):
        return "Delta del Ebro", "canal"
    if name.startswith("Canal"):
        return name.split(" en ", 1)[0], "canal"
    if sid == 902:  # intake at El Bocal; keep separate until placement is independently confirmed
        return "El Bocal", "canal"
    if " en " not in name:
        return None, None
    return name.split(" en ", 1)[0].removeprefix("Río "), "river"


def make_row(st, tag, payload, now, prior):
    river, medium = station_water(st)
    lat, lon = float(st["estacion_latitud"]), float(st["estacion_longitud"])
    if not river or not (39 < lat < 44 and -5 < lon < 2):
        return None
    criteria = payload.get("criteria") or {}
    if not TEMP_PATTERN.search(str(criteria.get("tagDescription") or "")):
        return None
    values = {}
    for r in prior.get("history", {}).get("Wassertemperatur", []):
        values[r["t"]] = r["v"]
    newest = None
    for r in payload.get("data") or []:
        try:
            at = datetime.fromisoformat(r["date"].replace("Z", "+00:00"))
            val = float(r["value"])
            qc = int(r["validation"])
        except (ValueError, KeyError, TypeError):
            continue
        if at.tzinfo is None or not 0 <= val <= 40 or qc not in (0, 1):
            continue
        if not now - timedelta(days=8) <= at <= now + timedelta(minutes=5):
            continue
        stamp = at.astimezone(timezone.utc).isoformat()
        values[stamp] = val
        if newest is None or stamp > newest[0]:
            newest = (stamp, val, qc)
    if newest is None:
        return None
    buckets = {}
    for stamp, value in sorted(values.items()):
        seconds = datetime.fromisoformat(stamp).timestamp()
        if now.timestamp() - 8 * 86400 <= seconds <= now.timestamp() + 300:
            buckets[int(seconds // 3600)] = {"t": stamp, "v": value}
    stamp, val, qc = newest
    sid = int(st["estacion_codigo"])
    return {
        "id": f"{SOURCE}-{sid}", "name": st["estacion_descripcion"], "river": river, "country": "ES",
        "lat": lat, "lon": lon, "src": SOURCE, "source_station": str(sid), "temperature_signal": tag,
        "source_url": BASE + "listaestaciones.php", "attribution": "Confederación Hidrográfica del Ebro · SAICA",
        "measurement_medium": "inland_water", "water_body_type": medium,
        "params": {"wt": True},
        "items": [{"label": "Wassertemperatur", "value": val, "unit": "°C", "time": stamp,
                   "provisional": qc == 0}],
        "history": {"Wassertemperatur": list(buckets.values())},
    }


def collect(now, old, getter=fetch, lookback_hours=4):
    previous = {s["id"]: s for s in old if s.get("src") == SOURCE}
    catalogue = tags_and_stations(getter(BASE + "query_estaciones_json.php"),
                                 getter(BASE + "query_tags_json.php"))
    begin = (now - timedelta(hours=lookback_hours)).isoformat(timespec="seconds")
    end = now.isoformat(timespec="seconds")

    def series(entry):
        st, tag = entry
        sid = st["estacion_codigo"]
        row_id = f"{SOURCE}-{sid}"
        old_row = previous.get(row_id) or {}
        stamp = next(iter(old_row.get("items") or []), {}).get("time")
        previous_time = datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else None
        try:
            payload = getter(BASE + "query_data_json_v2.php?" +
                             urlencode({"tag": tag, "fini": begin, "ffin": end, "stats": "raw"}))
            fresh = make_row(st, tag, payload, now, old_row)
            if fresh and (previous_time is None or
                          datetime.fromisoformat(fresh["items"][0]["time"]) >= previous_time):
                return fresh
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"::warning::CHEbro {sid}: {str(exc)[:130]}")
        if previous_time is not None and now - previous_time < timedelta(days=8):
            return old_row
        return None

    # Roughly 950 requests/day for 37 signals + two catalogue calls per hour.
    with ThreadPoolExecutor(max_workers=4) as worker:
        return [r for r in worker.map(series, catalogue) if r]
