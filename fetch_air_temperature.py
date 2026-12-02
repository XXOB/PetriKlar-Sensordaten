#!/usr/bin/env python3
"""Collect actual DWD 10-minute 2 m air-temperature readings for the optional map layer.

No forecast grid is used. Sparse coverage remains transparent rather than being
presented as a measurement. Missing/stale stations are omitted.
"""
import csv
import io
import json
import re
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/10_minutes/air_temperature/now/"
OUT = Path(__file__).resolve().parent / "air-temperature-current.json"
USER_AGENT = "PetriKlar/1.0 (measured air temperature map; www.petriklar.com)"
MAX_AGE = timedelta(hours=3)


def get_bytes(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=18) as response:
        return response.read()


def stations_from_description(body, today):
    """Select recent stations on a 0.4° grid to bound provider requests."""
    text = body.decode("latin-1")
    chosen = {}
    for line in text.splitlines()[2:]:
        match = re.match(r"^\s*(\d{5})\s+\d{8}\s+(\d{8})\s+-?\d+\s+(-?\d+\.\d+)\s+(-?\d+\.\d+)\s+(.+)$", line)
        if not match:
            continue
        ident, end, lat, lon, name = match.groups()
        if end < (today - timedelta(days=1)).strftime("%Y%m%d"):
            continue
        lat, lon = float(lat), float(lon)
        if not (47 <= lat <= 56 and 5 <= lon <= 16):
            continue
        # The file uses fixed-width name and state columns; the first large
        # whitespace gap after the coordinates ends the station name.
        name = re.split(r"\s{2,}", name.strip(), maxsplit=1)[0].strip()
        cell = (round(lat / .4), round(lon / .4))
        if cell not in chosen:
            chosen[cell] = {"id": ident, "name": name, "lat": lat, "lon": lon}
    return list(chosen.values())


def parse_zip(body, station, now):
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        files = [name for name in archive.namelist() if name.endswith(".txt")]
        if len(files) != 1:
            raise ValueError("unexpected DWD archive")
        text = archive.read(files[0]).decode("latin-1")
    latest = None
    for row in csv.DictReader(io.StringIO(text), delimiter=";"):
        try:
            at = datetime.strptime(row["MESS_DATUM"].strip(), "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
            value = float(row["TT_10"].strip())
        except (ValueError, KeyError):
            continue
        if not (-50 <= value <= 50 and timedelta(0) <= now - at < MAX_AGE):
            continue
        if latest is None or at > latest[0]:
            latest = (at, value)
    if latest is None:
        return None
    at, value = latest
    return {**station, "temperatureC": round(value, 1), "observedAt": at.isoformat().replace("+00:00", "Z"),
            "source": "DWD CDC", "sourceUrl": BASE + f"10minutenwerte_TU_{station['id']}_now.zip"}


def collect(now=None, get=get_bytes):
    now = now or datetime.now(timezone.utc)
    description = get(BASE + "zehn_now_tu_Beschreibung_Stationen.txt")
    stations = stations_from_description(description, now)
    rows = []
    with ThreadPoolExecutor(max_workers=12) as executor:
        futures = {executor.submit(get, BASE + f"10minutenwerte_TU_{station['id']}_now.zip"): station for station in stations}
        for future in as_completed(futures):
            station = futures[future]
            try:
                row = parse_zip(future.result(), station, now)
                if row:
                    rows.append(row)
            except Exception as error:
                print(f"::warning::DWD {station['id']}: {error}")
    rows.sort(key=lambda row: row["id"])
    if not rows:
        raise RuntimeError("DWD returned no fresh measured air temperatures; keeping previous file")
    return {"generatedAt": now.isoformat().replace("+00:00", "Z"), "source": "DWD CDC 10-minute air temperature (TT_10)",
            "sourceUrl": BASE, "coverage": "Germany: measured stations only; interpolated within 120 km",
            "stations": rows}


if __name__ == "__main__":
    result = collect()
    temporary = OUT.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    temporary.replace(OUT)
    print(f"[DWD] {len(result['stations'])} fresh air-temperature stations")
