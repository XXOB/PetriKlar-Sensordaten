"""Publish only the currently visible SYVEL readings, outside Git and archives."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
import math
from pathlib import Path
from urllib.request import Request, urlopen

BASE = "https://giploireestuaire.myliaq.fr"
VIEWER = BASE + "/contents/_PUBLIC/gip.html"
WIDGET = "widgetPublicTemperature"
SOURCE = "fr-syvel-latest"
ATTRIBUTION = "GIP Loire Estuaire · SYVEL"
TEMPERATURE_TYPE = 9  # The public temperature widget's HYDROMETER_DATA_TYPE.
MAX_AGE = 24 * 3600
MAX_BYTES = 2_000_000


class PublicWidgetParser(HTMLParser):
    token = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if (tag == "div" and attrs.get("id") == "widgetMapAquasys-2"
                and attrs.get("login") == WIDGET
                and attrs.get("urlserveur", "").rstrip("/") == BASE):
            self.token = attrs.get("token")


def read(request):
    with urlopen(request, timeout=16) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("SYVEL public response is unexpectedly large")
    return body


def fetch_latest(now):
    parser = PublicWidgetParser()
    parser.feed(read(Request(VIEWER)).decode("utf-8"))
    if not parser.token:
        raise ValueError("SYVEL public temperature widget unavailable")
    # This is the viewer-provided token for the public widget, not a private
    # login. Do not retain it, and do not request the historical endpoints.
    headers = {"Authorization": "Bearer " + parser.token, "Module": "Widget",
               "Origin": "https://widget.aquasys.fr", "Referer": VIEWER, "Accept": "application/json"}

    def widget(route, payload=None):
        if payload is None:
            request = Request(BASE + "/api/" + route, headers=headers)
        else:
            request = Request(BASE + "/api/" + route, data=json.dumps(payload).encode(),
                              headers={**headers, "Content-Type": "text/plain;charset=UTF-8"})
        return json.loads(read(request))

    settings = widget("user/parameters/" + WIDGET)
    if not any(row.get("parameter") == "HYDROMETER_DATA_TYPE"
               and str(row.get("value")) == str(TEMPERATURE_TYPE) for row in settings):
        raise ValueError("SYVEL public temperature parameter has changed")
    stations = widget("hydrologicalStation/allWithLinks")
    eligible = {row["id"]: row for row in stations
                if isinstance(row.get("id"), int) and not row.get("closeDate")
                and any(p.get("typeId") == TEMPERATURE_TYPE for p in row.get("link_pointPrels", []))}
    if not eligible:
        return []
    latest = widget("hydrologicalStation/chronic/lastMeasures",
                    {"ids": sorted(eligible), "dataType": TEMPERATURE_TYPE})
    return station_rows(eligible, latest, now)


def lambert93(x, y):
    # IGN, Représentations planes, Lambert-93 inverse. SANDRE projection 26.
    # geodesie.ign.fr/files/geodesie/2024-11/representations-planes_v3-0.pdf
    n, c, xs, ys, e = .7256077650, 11754255.426, 700000., 12655612.050, .08181919112
    dx, dy = x - xs, ys - y
    lon = 3 + math.degrees(math.atan2(dx, dy) / n)
    iso = -math.log(math.hypot(dx, dy) / c) / n
    lat = 2 * math.atan(math.exp(iso)) - math.pi / 2
    for _ in range(8):
        s = e * math.sin(lat)
        lat = 2 * math.atan(math.exp(iso) * ((1+s)/(1-s))**(e/2)) - math.pi / 2
    return round(lon, 6), round(math.degrees(lat), 6)


def finite(value):
    return type(value) in (float, int) and math.isfinite(value)


def station_rows(eligible, latest, now):
    rows = {}
    for reading in latest:
        key = reading.get("hydroId")
        meta = eligible.get(key)
        value, raw_time = reading.get("value"), reading.get("date")
        if (not meta or reading.get("dataType") != TEMPERATURE_TYPE or meta.get("projection") != 26
                or reading.get("qualification") not in (None, 1, 4)
                or not finite(value) or not -2 <= value <= 40 or not finite(raw_time)):
            continue
        stamp = raw_time / 1000
        if not 0 <= now-stamp < MAX_AGE:
            continue
        x, y = meta.get("x"), meta.get("y")
        name = str(meta.get("name") or "").strip()
        if not name or not finite(x) or not finite(y) or not 285000 < x < 405000 or not 6630000 < y < 6740000:
            continue
        lon, lat = lambert93(x, y)
        if not -2.6 < lon < -0.6 or not 46.9 < lat < 47.6:
            continue
        t = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
        item = {"label": "Wassertemperatur", "value": value, "unit": "°C", "time": t,
                "provisional": True, "latest_only": True, "source_url": VIEWER, "chart_url": VIEWER}
        row = {"id": f"{SOURCE}-{key}", "src": SOURCE, "name": name, "river": "Loire", "country": "FR",
               "lat": lat, "lon": lon, "source_url": VIEWER, "attribution": ATTRIBUTION,
               "provisional": True, "latest_only": True, "items": [item]}
        # If a bottom station resumes, show it locally rather than using it as
        # a surface-water reference. Keep the port-side Montoir sensor local.
        if "fond" in name.casefold() or key == 54:
            row["excludeRiverColour"] = True
        if key not in rows or t > rows[key]["items"][0]["time"]:
            rows[key] = row
    return list(rows.values())


def publish(site, new_rows):
    # These are disposable GitHub Pages staging files. They are separate from
    # wasserwerte.json in Git, all station archives and every collector input.
    paths = (("wasserwerte.json", False),
             ("packets/temperature-map-current.json", True),
             ("packets/temperature-map.json", True))
    payloads = []
    for name, packet in paths:
        target = site / name
        doc = json.loads(target.read_text(encoding="utf-8"))
        body = doc["data"] if packet else doc
        base_rows = [s for s in body["stations"] if s.get("src") != SOURCE]
        body["stations"] = base_rows + new_rows
        payloads.append((target, doc))
    for target, doc in payloads:
        tmp = target.with_suffix(".syvel.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        tmp.replace(target)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--site", type=Path, required=True, help="Disposable Pages staging directory")
    args = cli.parse_args()
    try:
        rows = fetch_latest(datetime.now(timezone.utc).timestamp())
    except Exception as exc:
        # The rest of the site can deploy. No historical retry, no copying a
        # previous measurement into the new publication, and no token output.
        print(f"::warning::SYVEL public latest readings unavailable ({type(exc).__name__})")
    else:
        publish(args.site, rows)
        print(f"SYVEL: {len(rows)} fresh provisional readings; no history is stored.")
