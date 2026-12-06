"""Collect public SYVEL snapshots and retain a bounded, locally built history."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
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
HISTORY_AGE = 30 * MAX_AGE
MAX_BYTES = 2_000_000
WIDGET_TYPES = {
    "widgetPublic": {7, 16, 20},
    WIDGET: {9},
    "widgetPublicMES": {11},
    "widgetPublicSalinite": {12},
    "widgetPublicHauteur": {4},
}
METRICS = {
    4: ("Wasserhöhe (SYVEL)", "m", -20, 50),
    7: ("Sauerstoff", "mg/l", 0, 30),
    9: ("Wassertemperatur", "°C", -2, 40),
    11: ("Trübung", "NTU", 0, 100000),
    12: ("Salzgehalt (berechnet)", "PSU", 0, 42),
    16: ("O₂-Sättigung", "%", 0, 250),
    20: ("O₂-Sättigung (berechnet)", "%", 0, 250),
}


class PublicWidgetParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.widgets = {}

    @property
    def token(self):
        return self.widgets.get(WIDGET)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        login = attrs.get("login")
        if (tag == "div" and attrs.get("id", "").startswith("widgetMapAquasys-")
                and login in WIDGET_TYPES and attrs.get("urlserveur", "").rstrip("/") == BASE
                and attrs.get("token")):
            self.widgets[login] = attrs["token"]


def read(request):
    with urlopen(request, timeout=16) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("SYVEL public response is unexpectedly large")
    return body


def fetch_latest(now):
    parser = PublicWidgetParser()
    parser.feed(read(Request(VIEWER)).decode("utf-8"))
    if not parser.widgets:
        raise ValueError("SYVEL public widgets unavailable")
    rows = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {login: pool.submit(fetch_widget, login, token, now)
                   for login, token in parser.widgets.items()}
        for login, future in futures.items():
            try:
                for station in future.result():
                    base = rows.setdefault(station["id"], {**station, "items": []})
                    base["items"].extend(station["items"])
                    if station.get("excludeRiverColour"):
                        base["excludeRiverColour"] = True
            except Exception as exc:
                print(f"::warning::SYVEL public widget {login} unavailable ({type(exc).__name__})")
    return list(rows.values())


def fetch_widget(login, token, now):
    # This is the viewer-provided token for the public widget, not a private
    # login. Do not retain it, and do not request the historical endpoints.
    headers = {"Authorization": "Bearer " + token, "Module": "Widget",
               "Origin": "https://widget.aquasys.fr", "Referer": VIEWER, "Accept": "application/json"}

    def widget(route, payload=None):
        if payload is None:
            request = Request(BASE + "/api/" + route, headers=headers)
        else:
            request = Request(BASE + "/api/" + route, data=json.dumps(payload).encode(),
                              headers={**headers, "Content-Type": "text/plain;charset=UTF-8"})
        return json.loads(read(request))

    settings = widget("user/parameters/" + login)
    configured = next((str(row.get("value")) for row in settings
                       if row.get("parameter") == "HYDROMETER_DATA_TYPE"), "")
    # The height widget's public JS falls back to type 4 (height) when no
    # parameter is explicitly set. Do not use any other unlisted parameter.
    types = {int(x.strip()) for x in configured.split(",") if x.strip().isdigit()}
    if not configured and login == "widgetPublicHauteur":
        types = {4}
    types &= WIDGET_TYPES[login]
    if not types:
        return []
    stations = widget("hydrologicalStation/allWithLinks")
    rows = []
    for kind in sorted(types):
        eligible = {row["id"]: row for row in stations
                    if isinstance(row.get("id"), int) and not row.get("closeDate")
                    and (kind == 4 or any(p.get("typeId") == kind for p in row.get("link_pointPrels", [])))}
        if eligible:
            latest = widget("hydrologicalStation/chronic/lastMeasures",
                            {"ids": sorted(eligible), "dataType": kind})
            rows.extend(station_rows(eligible, latest, now, kind))
    return rows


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


def station_rows(eligible, latest, now, kind=TEMPERATURE_TYPE):
    label, unit, low, high = METRICS[kind]
    rows = {}
    for reading in latest:
        key = reading.get("hydroId")
        meta = eligible.get(key)
        value, raw_time = reading.get("value"), reading.get("date")
        if (not meta or reading.get("dataType") != kind or meta.get("projection") != 26
                or reading.get("qualification") not in (None, 1, 4)
                or not finite(value) or not low <= value <= high or not finite(raw_time)):
            continue
        stamp = raw_time / 1000
        if not 0 <= now-stamp < MAX_AGE:
            continue
        x, y = meta.get("x"), meta.get("y")
        name = str(meta.get("name") or "").strip()
        # The Loire height network extends upriver to Montsoreau. Water
        # quality stations remain restricted to the estuary.
        max_x, max_lon = (490000, .35) if kind == 4 else (405000, -.6)
        if not name or not finite(x) or not finite(y) or not 285000 < x < max_x or not 6630000 < y < 6740000:
            continue
        lon, lat = lambert93(x, y)
        if not -2.6 < lon < max_lon or not 46.9 < lat < 47.6:
            continue
        t = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
        item = {"label": label, "value": value, "unit": unit, "time": t,
                "provisional": True, "latest_only": True, "source_url": VIEWER, "chart_url": VIEWER}
        if kind == 4:
            item["vertical_datum"] = "SYVEL station reference; not comparable across stations"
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


def stamp(value):
    return datetime.fromisoformat(value).timestamp()


def hourly_history(points, now):
    buckets = {}
    for p in points:
        t = stamp(p["t"])
        if now-HISTORY_AGE <= t <= now:
            hour = int(t // 3600)
            if hour not in buckets or t >= stamp(buckets[hour]["t"]):
                buckets[hour] = p
    return [buckets[k] for k in sorted(buckets)]


def update_archive(previous, snapshots, now):
    before = {s["id"]: s for s in previous.get("stations", [])}
    after = {s["id"]: s for s in snapshots}
    result = []
    for key in sorted(before.keys() | after.keys()):
        old, fresh = before.get(key, {}), after.get(key, {})
        items = {it["label"]: it for it in old.get("items", [])}
        history = {label: list(points) for label, points in old.get("history", {}).items()}
        for it in fresh.get("items", []):
            label = it["label"]
            if label not in items or stamp(it["time"]) >= stamp(items[label]["time"]):
                items[label] = it
            history.setdefault(label, []).append({"t": it["time"], "v": it["value"]})
        history = {label: points for label, raw in history.items()
                   if (points := hourly_history(raw, now))}
        if history:
            meta = {k: v for k,v in {**old, **fresh}.items() if k not in ("items", "history")}
            result.append({**meta, "items": [items[k] for k in sorted(items) if k in history], "history": history})
    return {"schema": 1, "stations": result}


def current_rows(archive, now):
    rows = []
    for station in archive.get("stations", []):
        history = station.get("history", {})
        items = []
        for item in station.get("items", []):
            if not 0 <= now-stamp(item["time"]) < MAX_AGE:
                continue
            available = len(history.get(item["label"], [])) >= 2
            items.append({**item, "latest_only": not available, "archive_available": available})
        # Keep the chart series for recently inactive stations as long as
        # their actual recorded points remain in the rolling 30-day window.
        if items or history:
            rows.append({**station, "items": items})
    return rows


def publish(site, new_rows):
    # Send the 30-day history with app data, not in the map's first-paint
    # packet. The map can fetch the matching history when a tile is opened.
    paths = (("wasserwerte.json", False),
             ("packets/temperature-map-current.json", True),
             ("packets/temperature-map.json", True))
    payloads = []
    for name, packet in paths:
        target = site / name
        doc = json.loads(target.read_text(encoding="utf-8"))
        body = doc["data"] if packet else doc
        base_rows = [s for s in body["stations"] if s.get("src") != SOURCE]
        body["stations"] = base_rows + (
            [{k:v for k,v in row.items() if k != "history"} for row in new_rows if row["items"]]
            if packet else new_rows)
        payloads.append((target, doc))
    for target, doc in payloads:
        tmp = target.with_suffix(".syvel.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        tmp.replace(target)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--site", type=Path, help="Disposable Pages staging directory")
    mode.add_argument("--collect", action="store_true", help="Collect current readings once")
    cli.add_argument("--archive", type=Path, default=Path("assets/data/syvel-hourly.json"))
    args = cli.parse_args()
    now = datetime.now(timezone.utc).timestamp()
    old = json.loads(args.archive.read_text(encoding="utf-8")) if args.archive.is_file() else {}
    if args.collect:
        try:
            latest = fetch_latest(now)
        except Exception as exc:
            print(f"::warning::SYVEL public widgets unavailable ({type(exc).__name__})")
            latest = []
        new = update_archive(old, latest, now)
        tmp = args.archive.with_suffix(".tmp")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(new, ensure_ascii=False, separators=(",", ":"))+"\n", encoding="utf-8")
        tmp.replace(args.archive)
        print(f"SYVEL: {sum(len(s['items']) for s in latest)} provisional values at {len(latest)} stations.")
    else:
        rows = current_rows(old, now)
        publish(args.site, rows)
        print(f"SYVEL: {sum(len(s['items']) for s in rows)} fresh provisional values; history from our own captures.")
