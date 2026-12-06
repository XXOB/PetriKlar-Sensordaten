#!/usr/bin/env python3
"""Publish one lightweight, georeferenced DWD ICON-D2 air temperature image."""
import argparse
import base64
import io
import json
import math
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import eccodes as ec
import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

BASE = "https://opendata.dwd.de/weather/nwp/v1/m/icon-d2/p"
# Covers the Alpine arc. The model's actual valid footprint is masked below.
BOUNDS = [[43.8, 4.5], [49.3, 17.4]]
WIDTH, HEIGHT = 760, 475
STEP = np.array([-7.5, -2.5, 2.5, 7.5, 12.5, 17.5, 22.5, 27.5, 32.5, 37.5])
# Native DWD WMS legend colours (ICON-EU 2 m), before UI transparency.
COLORS = np.array([
    (145, 103, 163), (129, 114, 168), (130, 146, 189), (134, 177, 209),
    (150, 198, 227), (230, 230, 230), (247, 214, 64), (240, 174, 102),
    (237, 156, 103), (235, 137, 99), (232, 124, 102),
], dtype=np.uint8)


def get(url):
    with urllib.request.urlopen(url, timeout=9) as response:
        content = response.read(3_000_001)
    if not content.startswith(b"GRIB") or len(content) > 3_000_000:
        raise ValueError(f"Unexpected DWD response: {url}")
    return content


def grib_time(handle, date_key, time_key):
    date, time = ec.codes_get(handle, date_key), ec.codes_get(handle, time_key)
    return datetime.strptime(f"{date:08d}{time:04d}", "%Y%m%d%H%M").replace(tzinfo=timezone.utc)


def decode(content):
    h = ec.codes_new_from_message(content)
    try:
        return {
            "grid": ec.codes_get(h, "uuidOfHGrid"),
            "name": ec.codes_get(h, "shortName"),
            "units": ec.codes_get(h, "units"),
            "level": ec.codes_get(h, "level"),
            "run": grib_time(h, "dataDate", "dataTime"),
            "valid": grib_time(h, "validityDate", "validityTime"),
            "values": ec.codes_get_values(h),
        }
    finally:
        ec.codes_release(h)


def current_model(now):
    valid = now.replace(minute=0, second=0, microsecond=0)
    cycle = now.replace(hour=now.hour // 3 * 3, minute=0, second=0, microsecond=0)
    for back in range(4):
        run = cycle - timedelta(hours=3 * back)
        if now - run < timedelta(minutes=45):  # files arrive after initialization
            continue
        lead = int((valid - run).total_seconds() // 3600)
        ref = run.strftime("%Y-%m-%dT%H%%3A00")

        def url(parameter, horizon):
            return f"{BASE}/{parameter}/r/{ref}/s/PT{horizon:03d}H00M.grib2"

        try:
            data_url = url("T_2M", lead)
            temp, lat, lon = (decode(get(u)) for u in (data_url, url("CLAT", 0), url("CLON", 0)))
            if temp["valid"] != valid or any(item["run"] != run for item in (temp, lat, lon)):
                raise ValueError("Unexpected ICON-D2 timestamps")
            return temp, lat, lon, data_url
        except (OSError, ValueError, ec.CodesInternalError) as error:
            print(f"ICON-D2 {run:%Y-%m-%d %H}Z: {error}")
    raise RuntimeError("No current ICON-D2 run with matched temperature and grid files")


def image_data(temp, lat, lon):
    if (temp["name"], temp["units"], temp["level"], lat["name"], lon["name"]) != ("2t", "K", 2, "tlat", "tlon"):
        raise ValueError("Expected 2 m temperature and grid centers in degree N/E")
    if len({r["grid"] for r in (temp, lat, lon)}) != 1 or len({len(r["values"]) for r in (temp, lat, lon)}) != 1:
        raise ValueError("Temperature and coordinate grids differ")
    t, y, x = temp["values"] - 273.15, lat["values"], lon["values"]
    (south, west), (north, east) = BOUNDS
    valid = (t > -80) & (t < 65) & (y > south - .1) & (y < north + .1) & (x > west - .1) & (x < east + .1)
    if valid.sum() < 20_000:
        raise ValueError("Too few valid DWD grid cells in the Alps")

    def merc(a):
        return math.asinh(math.tan(math.radians(a)))

    mx = west + (east - west) * (np.arange(WIDTH) + .5) / WIDTH
    my = merc(north) + (merc(south) - merc(north)) * (np.arange(HEIGHT) + .5) / HEIGHT
    xx, yy = np.meshgrid(mx, np.degrees(np.arctan(np.sinh(my))))
    cos = math.cos(math.radians((south + north) / 2))
    tree = cKDTree(np.column_stack((x[valid] * cos, y[valid])))
    distances, index = tree.query(np.column_stack((xx.ravel() * cos, yy.ravel())), k=4)
    nearest = distances[:, 0].reshape(HEIGHT, WIDTH)
    weights = 1 / np.maximum(distances, .002) ** 2
    values = (np.sum(t[valid][index] * weights, axis=1) / weights.sum(axis=1)).reshape(HEIGHT, WIDTH)

    # No extrapolation across the irregular native grid boundary. Feather
    # just the perimeter so that ICON-EU is still used outside this region.
    h, w = np.indices((HEIGHT, WIDTH))
    edge = np.minimum.reduce((h, HEIGHT - 1 - h, w, WIDTH - 1 - w))
    alpha = np.minimum(np.clip(edge / 10, 0, 1), np.clip((.04 - nearest) / .018, 0, 1))
    rgba = np.dstack((COLORS[np.digitize(values, STEP)], np.round(alpha * 255).astype(np.uint8)))
    output = io.BytesIO()
    Image.fromarray(rgba).save(output, "PNG", optimize=True)
    return output.getvalue(), values, alpha


def write_packet(filename, png, temp, url):
    payload = {
        "format": 1, "model": "DWD ICON-D2", "height_m": 2, "bounds": BOUNDS,
        "model_run": temp["run"].isoformat(), "valid_at": temp["valid"].isoformat(),
        "image": base64.b64encode(png).decode("ascii"), "source": url,
    }
    path = Path(filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(".tmp")
    temp_path.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8")
    temp_path.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    temp, lat, lon, url = current_model(datetime.now(timezone.utc))
    png, values, alpha = image_data(temp, lat, lon)
    write_packet(args.out, png, temp, url)
    selected = values[alpha >= .99]
    print(f"{temp['valid']:%Y-%m-%d %H:%MZ}: {len(png)} bytes, {selected.min():.1f} to {selected.max():.1f} °C")


if __name__ == "__main__":
    main()
