"""Publish verified sea-temperature observations with distinct station roles."""
import argparse
import csv
from datetime import datetime, timedelta, timezone
import gzip
import html
from io import StringIO
import json
from pathlib import Path
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from marine_public_buoys import (CMEMS_DATA, CMEMS_DOI, CMEMS_LICENSE, get_bytes,
                                 record, utc_time, valid, cmems_readings, CMEMS_FIXED)

MF_DOC = "https://www.data.gouv.fr/datasets/archives-annuelles-des-observations-bouees"
MF_CSV = "https://meteofrance.s3.sbg.io.cloud.ovh.net/data/OBS/BOUEES/marine_{year}.csv.gz"
MF_FIXED = {
    "6100001": ("Azur", 43.36, 7.83), "6100002": ("Lion", 42.106, 4.68733),
    "6101031": ("Ajaccio", 41.75, 7.60), "6101032": ("Vecchio", 41.60, 10.19),
    "6101033": ("Calvi", 42.79, 8.41), "6101034": ("Provence", 41.58, 5.49),
    "6101035": ("Sardaigne", 40.50, 6.70), "6101036": ("PACA", 42.33, 6.70),
}
ISPRA = "https://www.mareografico.it/it/mappa-interattiva.html"
MIO = "https://erddap.osupytheas.fr/erddap/tabledap/lastDay_cf2a_1330_42fa.csv"
MIO_DOC = "https://erddap.osupytheas.fr/erddap/info/lastDay_cf2a_1330_42fa/index.json"
# Position reviewed against the named coastal site (exclude Cannes/Endoume
# where the machine feed's reported point conflicts with the declared location).
MIO_FIXED = {
    "Carro": (43.3297, 5.04202), "Cassis": (43.2134, 5.53575),
    "Giens": (43.04, 6.11003), "LaCapte": (43.0654, 6.1507),
    "LaCiotat": (43.1723, 5.60829), "Lazaret": (43.0805, 5.90248),
    "Menton": (43.7828, 7.521), "PortCros": (43.0098, 6.38195),
    "Redonne": (43.3315, 5.21834), "StElme": (43.0759, 5.89883),
    "StLouis": (43.1059, 5.937), "StTropez": (43.2707, 6.63256),
    "Tamaris": (43.091, 5.90132),
}
# The signed value is the exact file channel. Cabrera is published with
# negative nominal depths; its 13 m channel also has pressure about 13 dbar.
CMEMS_LOCAL = {
    "CABRERA": ("Cabrera", "Mittelmeer", "ES", 39.1507, 2.93101, -13.0, "SOCIB"),
    "CIUTADELLA": ("Ciutadella", "Mittelmeer", "ES", 39.9998, 3.83122, 6.0, "SOCIB"),
    "POLLENSA": ("Pollença", "Mittelmeer", "ES", 39.9046, 3.08847, 1.0, "SOCIB"),
}


def local_marker(row, kind):
    row.update(marine_station_kind=kind, marine_point_only=True)
    if row["items"][0].get("quality") == "provisional":
        row["items"][0]["provisional"] = True
    return row


def meteo_france(blob, now):
    series = {}
    with gzip.GzipFile(fileobj=__import__("io").BytesIO(blob)) as stream:
        # Skip almost the entire annual archive before parsing numeric fields.
        eligible_days = {(now - timedelta(days=i)).date().isoformat() for i in range(3)}
        lines = (line.decode("utf8") for line in stream)
        reader = csv.DictReader(lines, delimiter=";")
        for r in reader:
            sid = r.get("geo_id_wmo")
            t = r.get("validity_time") or ""
            if sid not in MF_FIXED or t[:10] not in eligible_days or not r.get("tmer"):
                continue
            name, a, b = MF_FIXED[sid]
            try:
                lat, lon, kelvin = float(r["lat"]), float(r["lon"]), float(r["tmer"])
            except (TypeError, ValueError):
                continue
            if abs(a - lat) > .12 or abs(b - lon) > .12:
                continue
            at = utc_time(t)
            c = valid(kelvin - 273.15, at, now)
            if c is not None:
                series.setdefault(sid, {})[at] = c
    rows = []
    for sid, observations in series.items():
        name, lat, lon = MF_FIXED[sid]
        r = record(f"marine-mf-{sid}", name, "Mittelmeer", "FR", lat, lon, "meteo-france-marine",
                   MF_DOC, list(observations.items()), depth_class="surface",
                   attribution="Météo-France · Licence Ouverte 2.0",
                   license_name="Licence Ouverte 2.0", license_url="https://www.etalab.gouv.fr/licence-ouverte-open-licence/")
        r.update(marine_station_kind="moored_buoy",
                 data_note="Météo-France-Tagesarchiv · letzte veröffentlichte Bojenmessung.")
        rows.append(r)
    return rows


def italy_rmn(text, now):
    coordinates = []
    for name in ("La", "Lo"):
        match = re.search(r"\bvar " + name + r"=\[([0-9., +\-]+)\]", text)
        if not match:
            raise ValueError("ISPRA station coordinates missing")
        coordinates.append([float(n) for n in match[1].split(",")])
    lat, lon = coordinates
    result = []
    for m in re.finditer(r'St\[(\d+)\]\.bindPopup\("(<table[^\n]+?</table>)"', text):
        i, table = int(m[1]), m[2]
        source_id = re.search(r"SetS\((\d+)\)", table)
        cap = re.search(r"<caption><b>([^<>]+)<br>([^<>]+)</b></caption>", table)
        v = re.search(r"<td>TEMPERATURA ACQUA</td><th>(\d+(?:\.\d+)?)</th><td>°C</td>", table)
        if not cap or not source_id or not v or not (0 < i < min(len(lat), len(lon))):
            continue
        if not 35 < lat[i] < 47 or not 6 < lon[i] < 20:
            continue
        at = datetime.strptime(html.unescape(cap[2]).replace("\xa0", " "), "%d/%m/%Y %H:%M GMT").replace(tzinfo=timezone.utc)
        c = valid(v[1], at, now)
        if c is None:
            continue
        r = record("marine-ispra-rmn-" + source_id[1], html.unescape(cap[1]).title(), "Mittelmeer",
                   "IT", lat[i], lon[i], "ispra-rmn-marine", ISPRA, [(at, c)],
                   attribution="ISPRA · RMN · CC BY 4.0", provisional=True,
                   license_name="CC BY 4.0", license_url="https://creativecommons.org/licenses/by/4.0/")
        r["data_note"] = "Vorläufige lokale Küsten-/Hafenmessung; nicht repräsentativ für das offene Meer."
        result.append(local_marker(r, "coastal_station"))
    return result


def htmnet(text, now):
    series = {}
    for r in csv.DictReader(StringIO(text)):
        sid = r.get("station_name")
        at = utc_time(r.get("time"))
        if sid not in MIO_FIXED or not at or not timedelta(0) <= now - at <= timedelta(hours=72):
            continue
        lat, lon = MIO_FIXED[sid]
        try:
            c = float(r["tmer"])
            if not (0 < c < 40 and abs(lat - float(r["latitude"])) < .015
                    and abs(lon - float(r["longitude"])) < .015):
                continue
        except (ValueError, KeyError, TypeError):
            continue
        series.setdefault(sid, {})[at] = c
    return [local_marker(record("marine-mio-" + sid.lower(), sid, "Mittelmeer", "FR",
                        *MIO_FIXED[sid], "mio-htmnet-marine", MIO_DOC, list(points.items()),
                        attribution="MIO UMR7294 / OSU Pytheas · HTMNET"), "coastal_station")
            for sid, points in series.items()]


def socib_local(ident, blob, now):
    name, sea, country, lat, lon, depth, credit = CMEMS_LOCAL[ident]
    points = cmems_readings(blob, ident, now, fixed=CMEMS_LOCAL)
    if not points:
        return None
    r = record("marine-cmems-" + ident.lower(), name, sea, country, lat, lon, "cmems-marine", CMEMS_DOI,
               [(t, r[0]) for t, r in points.items()], depth_m=abs(depth),
               attribution=f"{credit} · E.U. Copernicus Marine Service Information (DOI 10.48670/moi-00044)",
               provisional=points[max(points)][1], license_name="Copernicus Marine Service Licence", license_url=CMEMS_LICENSE)
    r["data_note"] = "Lokale Messung in der angegebenen Messtiefe."
    return local_marker(r, "local_mooring")


def collect(now, get=get_bytes):
    dates = [(now - timedelta(days=i)).strftime("%Y%m%d") for i in (0, 1)]
    start = (now - timedelta(hours=72)).isoformat(timespec="seconds").replace("+00:00", "Z")
    mio = MIO + "?time,station_name,latitude,longitude,tmer&time%3E=" + quote(start) + "&orderByMax(%22station_name,time%22)"
    jobs = [("MF", MF_CSV.format(year=y)) for y in sorted(set(day[:4] for day in dates))]
    jobs += [("RMN", ISPRA), ("HTMNET", mio)]
    jobs += [(ident, f"{CMEMS_DATA}/{day}/MO_TS_MO_{ident}_{day}.nc") for ident in CMEMS_LOCAL for day in dates]
    rows = {}
    with ThreadPoolExecutor(max_workers=4) as executor:
        for station, future in [(key, executor.submit(get, url)) for key, url in jobs]:
            try:
                blob = future.result()
                if station == "MF":
                    extra = meteo_france(blob, now)
                elif station == "RMN":
                    extra = italy_rmn(blob.decode("utf8"), now)
                elif station == "HTMNET":
                    extra = htmnet(blob.decode("utf8"), now)
                else:
                    row = socib_local(station, blob, now)
                    extra = [row] if row else []
                for r in extra:
                    sid = r["id"]
                    if sid not in rows or r["items"][0]["time"] > rows[sid]["items"][0]["time"]:
                        rows[sid] = r
            except Exception as exc:
                print(f"::warning::{station}: {str(exc)[:155]}")
    return list(rows.values())


def merge(rows, old, now):
    picked = {}
    for r in [*old, *rows]:
        stamp = utc_time(r["items"][0]["time"])
        if not stamp or now - stamp > timedelta(days=8):
            continue
        sid = r["id"]
        previous = picked.get(sid, {})
        latest = r if not previous or r["items"][0]["time"] >= previous["items"][0]["time"] else previous
        observations = {p["t"]: p for k in (previous, r)
                        for p in k.get("history", {}).get("Wassertemperatur", [])}
        hourly = {}
        for t, p in sorted(observations.items()):
            at = utc_time(t)
            if at and timedelta(0) <= now - at <= timedelta(days=8):
                hourly[int(at.timestamp()//3600)] = p
        picked[sid] = {**latest, "history": {"Wassertemperatur": list(hourly.values())}}
    return sorted(picked.values(), key=lambda r: r["id"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, default=Path("assets/data/expanded-marine-current.json"))
    args = cli.parse_args()
    now = datetime.now(timezone.utc)
    old = json.loads(args.out.read_text("utf8")).get("stations", []) if args.out.exists() else []
    measured = collect(now)
    if not measured:
        raise SystemExit("Keine neue Marine-Quelle verfügbar; letzter datierter Stand bleibt bestehen")
    rows = merge(measured, old, now)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(".tmp")
    tmp.write_text(json.dumps({"updated": now.isoformat(), "stations": rows},
                              ensure_ascii=False, separators=(",", ":"))+"\n", encoding="utf8")
    tmp.replace(args.out)
    print(f"{len(measured)} aktuelle Küsten-/Bojenreihen, {len(rows)} Stationen im Paket")
