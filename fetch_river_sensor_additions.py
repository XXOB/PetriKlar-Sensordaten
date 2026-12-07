"""Fetch additional official river gauges for the European water maps.

Sources: Hydrographischer Dienst Kärnten/Steiermark, Hub'Eau (France), and ARPA Lombardia.
Only measured water levels and water temperatures are imported. French relative
level colours use at least 300 daily medians of official historic H readings from
the same gauge and vertical datum, never labelled official mean water. No
temperatures are inferred; ARPA air-temperature sensors are excluded.
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import statistics
from pathlib import Path
import re
import time
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

from expanded_river_sources import collect as collect_ebro, SOURCE as EBRO_SAICA_SOURCE
import urllib.error
import urllib.parse
import urllib.request

# Liegt im Website-Repository unter tools/, im Sensordaten-Repository im
# Hauptordner. Beide Fassungen sind identisch (Test test_packet_rivers.py).
ROOT = Path(__file__).resolve().parent
if ROOT.name == 'tools':
    ROOT = ROOT.parent
OUT = ROOT / 'assets/data/river-sensor-additions.json'
GEOMETRY = ROOT / 'assets/data/temperature-rivers.geojson'
UA = 'PetriKlar/1.0 (+https://www.petriklar.com)'
HUB_BASE = 'https://hubeau.eaufrance.fr/api/v2/hydrometrie/'
HUB_TEMPERATURE = 'https://hubeau.eaufrance.fr/api/v1/temperature/'
SYNAPSES_DATA = 'https://synapses.seine-aval.fr/getData'
SYNAPSES_PAGE = 'https://synapses.seine-aval.fr/'
# Official SYNAPSES station IDs; only surface sensors on the mapped Seine.
# Coordinates are published by the licensed dreal_b:qry_synapses WFS layer.
SYNAPSES_SURFACE = {
    '1': ('Rouen', 1.0720, 49.4433),
    '3': ('Val des Leux', 0.9216, 49.4025),
    '4': ('Tancarville', 0.4672, 49.4769),
    '6': ('Fatouville', 0.3160, 49.4318),
}
KTN_URL = 'https://info.ktn.gv.at/asp/hydro/daten/json/hdkaernten_abfluss.json'
STMK_BASE = 'https://egov.stmk.gv.at/at.gv.stmk.hydavis-p/pub/praesentation/index.xhtml'
STMK_INFO = 'https://www.hydrografie.steiermark.at/cms/beitrag/12813605/142514764'
STMK_LICENSE = 'Public download — publisher disclaimer accepted'
ARPA_DATA = 'https://www.dati.lombardia.it/resource/647i-nhxk.json'
ARPA_META = 'https://www.dati.lombardia.it/resource/nf78-nj6b.json'
ARPA_META_PAGE = 'https://www.dati.lombardia.it/api/views/nf78-nj6b.json'
ARPA_CURRENT_PAGE = 'https://www.dati.lombardia.it/api/views/647i-nhxk.json'
ARPA_LOOKBACK_DAYS = 8
VENETO_LEVELS = 'https://dati.ambienteveneto.it/stazioni.php?json=&sens=LIVIDRO'
SOUTH_TYROL_STATIONS = 'https://api-weather.services.siag.it/api/v2/station?categoryId=2&format=json&lang=it'
ARPAE_REALTIME = 'https://simc.arpae.it/meteozen/rt_data'
ARPAE_WATER_TEMPERATURE = '254,0,0/1,-,-,-/B13082'  # instantaneous water, Kelvin
ARPAE_PUBLIC_MAP = 'https://simc.arpae.it/rt_data/'
TUSCANY_LEVELS = 'https://www.sir.toscana.it/monitoraggio/stazioni.php?type=idro'
TUSCANY_CATALOGUE = ('https://geo.sir.toscana.it/geoserver/geo/ows?service=WFS&'
                     'version=1.0.0&request=GetFeature&typeName=geo%3Acf_idrometri&'
                     'maxFeatures=300000&outputFormat=application%2Fjson&srsName=EPSG%3A4326')
PIEDMONT_BASE = 'https://utility.arpa.piemonte.it/api_realtime/'
ITALIAN_RIVERS = ('Po', 'Adige', 'Tevere', 'Arno', 'Piave')
DUERO_SAICA_TABLE = 'https://sirca.chduero.es/tablas-estaciones/saica'
DUERO_SAICA_WFS = 'https://sirca.chduero.es/geoserver/intranet-mysql/ows'
DUERO_SAICA_SOURCE = 'es-chd-saica'


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def fetch_json(url: str, timeout: int = 35):
    request = urllib.request.Request(url, headers={
        'User-Agent': UA, 'Accept': 'application/json', 'Cache-Control': 'no-cache'})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == 3:
                raise
            # Socrata sometimes rate-limits a fresh client. Back off rather
            # than dropping the Italian sensor feed on the first 429.
            time.sleep(2 ** (attempt + 2))


def fetch_text(url: str, timeout: int = 45):
    request = urllib.request.Request(url, headers={
        'User-Agent': UA, 'Accept': 'text/html', 'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(32_000_001).decode('utf-8', 'replace')


def query_url(base: str, params: dict) -> str:
    return base + '?' + urllib.parse.urlencode(params)


def number(value):
    try:
        value = float(str(value).replace(',', '.'))
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def stamp(value):
    try:
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (TypeError, ValueError):
        return 0.0


def lines_for(geojson: dict, river: str):
    lines = []
    for feature in geojson.get('features', []):
        if str(feature.get('properties', {}).get('name', '')).casefold() != river.casefold():
            continue
        geometry = feature.get('geometry') or {}
        coords = geometry.get('coordinates') or []
        if geometry.get('type') == 'LineString':
            lines.append(coords)
        elif geometry.get('type') == 'MultiLineString':
            lines.extend(coords)
    return lines


def distance_km(lon: float, lat: float, lines) -> float:
    """Shortest local equirectangular point-to-segment distance."""
    best = float('inf')
    mx, my = 111.32 * math.cos(math.radians(lat)), 110.574
    px, py = lon * mx, lat * my
    for line in lines:
        for a, b in zip(line, line[1:]):
            ax, ay = a[0] * mx, a[1] * my
            bx, by = b[0] * mx, b[1] * my
            dx, dy = bx - ax, by - ay
            denom = dx * dx + dy * dy
            t = 0 if not denom else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / denom))
            best = min(best, math.hypot(px - (ax + t * dx), py - (ay + t * dy)))
    return best


def hourly(points, now: float, keep_days: int = 8):
    buckets = {}
    for point in points:
        value = number(point.get('v'))
        ts = stamp(point.get('t'))
        if value is None or not now - keep_days * 86400 <= ts <= now + 900:
            continue
        bucket = int(ts // 3600)
        if bucket not in buckets or ts > buckets[bucket][0]:
            buckets[bucket] = (ts, {'t': point['t'], 'v': value})
    return [entry[1] for entry in sorted(buckets.values(), key=lambda x: x[0])]


def has_recent_temperature(station: dict, now: float, days: int = 8) -> bool:
    readings = [item for item in station.get('items') or []
                if item.get('label') == 'Wassertemperatur' and item.get('value') is not None]
    history = (station.get('history') or {}).get('Wassertemperatur') or []
    return any(now - days * 86400 <= stamp(point.get('time') or point.get('t')) <= now + 900
               for point in readings + history)


def ktn_levels(geojson: dict, now: float):
    data = fetch_json(KTN_URL, timeout=45)
    route = lines_for(geojson, 'Drau')
    stations = []
    for feature in data.get('features', []):
        p = feature.get('properties') or {}
        # Tributary gauges within the Drau basin are not Drau gauges.
        if str(p.get('gewaesser', '')).casefold() != 'drau':
            continue
        hzbnr = str(p.get('hzbnr') or '').strip()
        coords = (feature.get('geometry') or {}).get('coordinates') or [None, None]
        lon, lat = number(coords[0]), number(coords[1])
        value = number(p.get('letzter_wert_w'))
        observed = p.get('letzter_wert_w_date')
        if not hzbnr or lon is None or lat is None or value is None or not observed:
            continue
        if value == -777 or stamp(observed) > now + 900 or stamp(observed) < now - 3 * 86400:
            continue
        if distance_km(lon, lat, route) > 1.2:
            continue
        history = hourly([{'t': x.get('date'), 'v': x.get('value')}
                          for x in (p.get('werte') or {}).get('wasserstand', [])], now)
        current = {'t': observed, 'v': value}
        history = hourly(history + [current], now)
        stations.append({
            'id': 'at-ktn-' + hzbnr, 'name': p.get('name') or ('Drau ' + hzbnr),
            'river': 'Drau', 'country': 'AT', 'src': 'at-ktn', 'source': 'at-ktn',
            'lat': lat, 'lon': lon, 'unit': 'cm', 'current': current, 'history': history,
            'items': [{'label': 'Pegelstand', 'value': value, 'unit': 'cm', 'time': observed}],
            'license': 'CC BY 4.0', 'license_url': 'https://creativecommons.org/licenses/by/4.0/',
            'attribution': p.get('lizenzzitat') or 'CC-BY-4.0: Land Kärnten - data.gv.at',
            'source_url': KTN_URL,
        })
    if len(stations) < 5:
        raise RuntimeError(f'Kärnten-Feed returned only {len(stations)} Drau gauges')
    return stations


def parse_stmk_table(page: str, geojson: dict, now: float, catalogue: list):
    """Read current and explicitly offset historical values from HyDaVis."""
    class Rows(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.rows, self.row, self.cell = [], None, None

        def handle_starttag(self, tag, attrs):
            if tag == 'tr':
                self.row = []
            elif tag in ('td', 'th') and self.row is not None and self.cell is None:
                self.cell = []

        def handle_data(self, data):
            if self.cell is not None:
                self.cell.append(data)

        def handle_endtag(self, tag):
            if tag in ('td', 'th') and self.cell is not None and self.row is not None:
                self.row.append(' '.join(''.join(self.cell).split()))
                self.cell = None
            elif tag == 'tr' and self.row is not None:
                self.rows.append(self.row)
                self.row = None

    parser = Rows()
    parser.feed(page)
    route = lines_for(geojson, 'Mur')
    by_id = {str(s.get('id') or '').removeprefix('at-stmk-'): s for s in catalogue
             if str(s.get('id') or '').startswith('at-stmk-')}
    stations = []
    for cells in parser.rows:
        if len(cells) < 4 or not any(cell.strip().casefold() == 'mur' for cell in cells):
            continue
        match = re.search(r'\bow\d{4}\b', cells[0], re.I)
        if not match:
            continue
        station_id = match.group(0).lower()
        meta = by_id.get(station_id)
        if not meta:
            continue
        name = re.sub(r'^' + re.escape(station_id) + r'\s*', '', cells[0], flags=re.I).strip()
        try:
            observed_dt = datetime.strptime(cells[2], '%d.%m.%Y %H:%M:%S').replace(
                tzinfo=timezone(timedelta(hours=1)))
        except ValueError:
            continue
        value = number(cells[3])
        lat, lon = number(meta.get('lat')), number(meta.get('lon'))
        if value is None or lat is None or lon is None:
            continue
        observed = observed_dt.isoformat()
        age = now - observed_dt.timestamp()
        if age < -900 or age > 8 * 86400 or distance_km(lon, lat, route) > 1.2:
            continue
        station_url = query_url(STMK_BASE, {
            'messcode': '2001', 'stationsstatus': 'ONLINE', 'ansichtstyp': 'liste',
            'hdnr': station_id,
        })
        current = {'t': observed, 'v': value}
        # HyDaVis explicitly provides readings for 1, 2, ... hours before the
        # last transmitted value. Preserve those observed values and their
        # declared offsets so the Mur timeline is useful, without fabricating
        # intermediate hourly values.
        offsets = (1, 2, 3, 4, 5, 6, 12, 24, 36, 48)
        history = [current]
        for offset, raw in zip(offsets, cells[4:14]):
            old_value = number(raw)
            if old_value is not None:
                old_time = (observed_dt - timedelta(hours=offset)).isoformat()
                history.append({'t': old_time, 'v': old_value})
        history.sort(key=lambda point: stamp(point['t']))
        stations.append({
            'id': 'at-stmk-' + station_id, 'name': name or meta.get('name') or station_id,
            'river': 'Mur', 'country': 'AT', 'src': 'at-stmk', 'source': 'at-stmk',
            'lat': lat, 'lon': lon, 'unit': 'cm',
            'current': current,
            'history': history,
            'items': [{'label': 'Pegelstand', 'value': value, 'unit': 'cm', 'time': observed}],
            'license': STMK_LICENSE, 'license_url': STMK_INFO,
            'attribution': 'Land Steiermark – Hydrografischer Dienst',
            'source_url': station_url,
            'data_note': 'Ungeprüfte Rohmessung. Historische Zeitpunkte folgen den amtlichen Spalten „Wert für n Stunden“; der Herausgeber weist auf mögliche Mess- und Übertragungsfehler hin.',
        })
    return stations


def parse_stmk_levels(page: str, geojson: dict, now: float, catalogue: list | None = None):
    """Parse current Mur readings embedded in the official HyDaVis station list."""
    catalogue = catalogue or []
    table_stations = parse_stmk_table(page, geojson, now, catalogue)
    if len(table_stations) >= 5:
        return table_stations
    match = re.search(r"var stationen = JSON\.parse\('(.*?)'\);", page, re.S)
    if not match:
        raise ValueError('HyDaVis station inventory/table missing')
    try:
        inventory = json.loads(match.group(1).replace("\\'", "'"))
    except ValueError as exc:
        raise ValueError('HyDaVis station inventory is not valid JSON') from exc
    route = lines_for(geojson, 'Mur')
    if not route:
        raise RuntimeError('No mapped line for Mur')
    stations = []
    for meta in inventory:
        if str(meta.get('gewaesser') or '').strip().casefold() != 'mur':
            continue
        station_id = str(meta.get('hdnr') or '').strip()
        lat, lon = number(meta.get('koordinatenBreite')), number(meta.get('koordinatenLaenge'))
        latest = meta.get('letzterMesswert') or {}
        value = number(latest.get('wert'))
        raw_time = str(latest.get('zeitpunkt') or '').strip()
        observed_dt = None
        for fmt in ('%b %d, %Y, %I:%M:%S %p', '%d.%m.%Y %H:%M:%S'):
            try:
                observed_dt = datetime.strptime(raw_time, fmt).replace(tzinfo=timezone(timedelta(hours=1)))
                break
            except ValueError:
                continue
        if not station_id or lat is None or lon is None or value is None or observed_dt is None:
            continue
        observed = observed_dt.isoformat()
        age = now - observed_dt.timestamp()
        if age < -900 or age > 8 * 86400 or distance_km(lon, lat, route) > 1.2:
            continue
        station_url = query_url(STMK_BASE, {
            'messcode': '2001', 'stationsstatus': 'ONLINE', 'ansichtstyp': 'liste',
            'hdnr': station_id,
        })
        stations.append({
            'id': 'at-stmk-' + station_id, 'name': meta.get('mstnam') or station_id,
            'river': 'Mur', 'country': 'AT', 'src': 'at-stmk', 'source': 'at-stmk',
            'lat': lat, 'lon': lon, 'unit': 'cm',
            'current': {'t': observed, 'v': value},
            'history': [{'t': observed, 'v': value}],
            'items': [{'label': 'Pegelstand', 'value': value, 'unit': 'cm', 'time': observed}],
            'license': STMK_LICENSE, 'license_url': STMK_INFO,
            'attribution': 'Land Steiermark – Hydrografischer Dienst',
            'source_url': station_url,
            'data_note': 'Ungeprüfte Rohmessung; der Herausgeber weist auf mögliche Mess- und Übertragungsfehler hin.',
        })
    if len(stations) < 5:
        raise RuntimeError(f'HyDaVis returned only {len(stations)} current Mur gauges')
    return stations


def steiermark_levels(geojson: dict, now: float, catalogue: list | None = None):
    page = fetch_text(query_url(STMK_BASE, {
        'messcode': '2001', 'stationsstatus': 'ONLINE', 'ansichtstyp': 'liste'}))
    return parse_stmk_levels(page, geojson, now, catalogue)


def hubeau_sites(label: str):
    return fetch_json(query_url(HUB_BASE + 'referentiel/sites', {
        'format': 'json', 'size': 1000, 'libelle_cours_eau': label}))


def quantile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    return ordered[lower] + (ordered[min(lower + 1, len(ordered) - 1)] - ordered[lower]) * (position - lower)


def french_history_baseline(station: dict, now: float):
    """Three years of official instantaneous H, reduced to daily medians.

    Hub'Eau offers only the latest 30 days of instantaneous H. HydroPortail's
    public station-series endpoint offers the complete historical readings.
    Never merge another physical station or a former gauge zero: the station
    metadata's datum activation date bounds the window. Missing metadata
    makes the gauge ineligible; this is not official mean water.
    """
    gauge = station.get('code_station')
    datum = station.get('code_systeme_alti_serie')
    if not gauge or datum is None:
        return None
    meta_url = query_url(HUB_BASE + 'referentiel/stations', {'code_station': gauge, 'size': 1})
    metadata = fetch_json(meta_url, timeout=30).get('data') or []
    if len(metadata) != 1 or metadata[0].get('code_station') != gauge:
        return None
    activated = metadata[0].get('date_activation_ref_alti_station')
    if not activated:
        return None
    activated_day = activated[:10]
    start_day = datetime.fromtimestamp(now - 3 * 365 * 86400, timezone.utc).date().isoformat()
    start_day = max(start_day, activated_day)
    end_day = datetime.fromtimestamp(now - 86400, timezone.utc).date().isoformat()
    if (datetime.fromisoformat(end_day) - datetime.fromisoformat(start_day)).days < 300:
        return None
    url = query_url(f'https://www.hydro.eaufrance.fr/stationhydro/ajax/{gauge}/series', {
        'hydro_series[startAt]': datetime.fromisoformat(start_day).strftime('%d/%m/%Y'),
        'hydro_series[endAt]': datetime.fromisoformat(end_day).strftime('%d/%m/%Y'),
        'hydro_series[variableType]': 'simple_and_interpolated_and_hourly_variable',
        'hydro_series[simpleAndInterpolatedAndHourlyVariable]': 'H',
        'hydro_series[dailyVariable]': 'HIXnJ',
        'hydro_series[monthlyVariable]': 'HIXM',
        'hydro_series[statusData]': 'pre_validated_and_validated',
    })
    request = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (compatible; PetriKlar/1.0)',
        'Accept': 'application/json, text/javascript, */*; q=0.01',
        'X-Requested-With': 'XMLHttpRequest',
    })
    for attempt in range(2):
        try:
            with urllib.request.urlopen(request, timeout=50) as response:
                payload = json.loads(response.read(60_000_001).decode('utf-8'))
            break
        except (OSError, ValueError):
            if attempt:
                raise
            time.sleep(2)
    series = payload.get('series') or {}
    if (series.get('code') != gauge or series.get('metric') != 'H' or
            series.get('unit') != 'mm' or
            series.get('statuses') != 'pre_validated_and_validated'):
        return None
    rows = series.get('data') or []
    if len(rows) >= 500000:  # HydroPortail's export ceiling; series may be truncated.
        return None
    daily = {}
    for row in rows:
        observed = row.get('t')
        day = observed[:10] if isinstance(observed, str) else None
        value = number(row.get('v'))
        if (not day or not start_day <= day <= end_day or value is None
                or abs(value) > 100000 or row.get('q') != 20
                or row.get('s') not in (12, 16)):
            continue
        daily.setdefault(day, []).append(value / 10.0)
    # The same daily-median fallback used for other countries: one actual
    # reading is enough for a day; never invent interpolated observations.
    medians = {day: statistics.median(values) for day, values in daily.items()}
    dates = sorted(medians)
    segments = []
    for day in dates:
        if (not segments or
                (datetime.fromisoformat(day) - datetime.fromisoformat(segments[-1][-1])).days > 30):
            segments.append([])
        segments[-1].append(day)
    qualified = [segment for segment in segments if len(segment) >= 300 and
                 (datetime.fromisoformat(segment[-1]) - datetime.fromisoformat(segment[0])).days >= 330]
    if not qualified:
        return None
    selected = max(qualified, key=lambda segment: (segment[-1], len(segment)))
    medians = {day: medians[day] for day in selected}
    low, center, high = (quantile(list(medians.values()), q) for q in (0.1, 0.5, 0.9))
    if not low < center < high:
        return None
    return {
        'method': 'fr-hydroportail-daily-median-p10-p50-p90',
        'low': round(low, 3), 'center': round(center, 3), 'high': round(high, 3),
        'unit': 'cm', 'days': len(medians), 'start': min(medians), 'end': max(medians),
        'code_station': gauge, 'code_systeme_alti_serie': datum,
        'datum_activated': activated_day,
        'fetched_at': datetime.fromtimestamp(now, timezone.utc).isoformat(),
        'source': 'HydroPortail', 'source_url': url,
    }


def attach_french_history_baselines(stations: list, previous_levels: list, now: float):
    previous = {str(row.get('id')): row for row in previous_levels if row.get('src') == 'fr-hubeau'}
    pending = []
    for station in stations:
        station.pop('reference_band', None)  # Retire the old 30-day comparison.
        old = previous.get(station['id'], {}).get('history_baseline')
        valid = (isinstance(old, dict) and
                 old.get('method') == 'fr-hydroportail-daily-median-p10-p50-p90' and
                 old.get('code_station') == station.get('code_station') and
                 old.get('code_systeme_alti_serie') == station.get('code_systeme_alti_serie') and
                 old.get('unit') == 'cm' and old.get('days', 0) >= 300)
        age = now - stamp(old.get('fetched_at')) if valid else float('inf')
        if valid and 0 <= age < 90 * 86400:
            station['history_baseline'] = old
        if not valid or age >= 30 * 86400:
            pending.append(station)
    # HydroPortail closes some connections under a six-request burst. This
    # reference is renewed only monthly, so two concurrent series suffice.
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {pool.submit(french_history_baseline, station, now): station for station in pending}
        for future in as_completed(futures):
            station = futures[future]
            try:
                baseline = future.result()
                if baseline:
                    station['history_baseline'] = baseline
            except Exception as exc:
                print(f"::warning::Hub'Eau historical H {station['id']}: {str(exc)[:120]}")


FRENCH_LEVEL_RIVERS = (
    ('Maas', 'La Meuse'), ('Mosel', 'La Moselle'), ('Rhône', 'Le Rhône'),
    ('Loire', 'La Loire'), ('Dordogne', 'La Dordogne'),
)


def france_levels(geojson: dict, now: float, previous_levels: list | None = None):
    previous_by_id = {str(row.get('id')): row for row in (previous_levels or [])
                      if row.get('src') == 'fr-hubeau'}
    grouped = {}
    for river, label in FRENCH_LEVEL_RIVERS:
        route = lines_for(geojson, river)
        if not route:
            raise RuntimeError(f'No mapped line for {river}')
        try:
            data = hubeau_sites(label)
        except Exception as exc:
            print(f"::warning::Hub'Eau Stationsinventar {river}: {str(exc)[:120]}")
            grouped[river] = {code: row.copy() for code, row in previous_by_id.items()
                              if row.get('river') == river}
            continue
        for site in data.get('data', []):
            if site.get('statut_site') not in (1, '1'):
                continue
            lon, lat = number(site.get('longitude_site')), number(site.get('latitude_site'))
            code = str(site.get('code_site') or '').strip()
            if not code or lon is None or lat is None or distance_km(lon, lat, route) > 1.5:
                continue
            grouped.setdefault(river, {})[code] = {
                'id': code, 'name': site.get('libelle_site') or f'{label} {code}',
                'river': river, 'country': 'FR', 'src': 'fr-hubeau', 'source': 'fr-hubeau',
                'lat': lat, 'lon': lon, 'unit': 'cm', 'code_site': code,
            }
    stations = []
    date_start = (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=2)).date().isoformat()
    for river, sites in grouped.items():
        codes = list(sites)
        for start in range(0, len(codes), 4):
            batch = codes[start:start + 4]
            query = query_url(HUB_BASE + 'observations_tr', {
                'format': 'json', 'size': 5000, 'sort': 'desc',
                'code_entite': ','.join(batch), 'grandeur_hydro': 'H',
                'date_debut': date_start,
            })
            try:
                payload = fetch_json(query, timeout=40)
            except Exception as exc:
                print(f"::warning::Hub'Eau Pegelbatch {river}: {str(exc)[:120]}")
                stations.extend(previous_by_id[code].copy() for code in batch if code in previous_by_id)
                continue
            grouped_points = {code: [] for code in batch}
            grouped_meta = {}
            for row in payload.get('data', []):
                code = str(row.get('code_site') or '')
                value = number(row.get('resultat_obs'))
                observed = row.get('date_obs')
                if code not in grouped_points or value is None or not observed:
                    continue
                if stamp(observed) > now + 900 or stamp(observed) < now - 8 * 86400:
                    continue
                # Hub'Eau H readings are mm; convert to cm for a uniform map unit.
                grouped_points[code].append({'t': observed, 'v': value / 10.0})
                if code not in grouped_meta or stamp(observed) > grouped_meta[code][0]:
                    grouped_meta[code] = (stamp(observed), row.get('code_station'),
                                          row.get('code_systeme_alti_serie'))
            for code in batch:
                points = grouped_points[code]
                if not points:
                    if code in previous_by_id:
                        stations.append(previous_by_id[code].copy())
                    continue
                points.sort(key=lambda x: stamp(x['t']))
                history = hourly(points, now)
                if not history:
                    if code in previous_by_id:
                        stations.append(previous_by_id[code].copy())
                    continue
                station = sites[code]
                current = max(points, key=lambda x: stamp(x['t']))
                _, gauge, datum = grouped_meta[code]
                station.update({
                    'current': current, 'history': history,
                    'code_station': gauge, 'code_systeme_alti_serie': datum,
                    'items': [{'label': 'Pegelstand', 'value': current['v'], 'unit': 'cm', 'time': current['t']}],
                    'source_url': query_url(HUB_BASE + 'observations_tr', {
                        'format': 'json', 'size': 1, 'code_entite': code,
                        'grandeur_hydro': 'H', 'sort': 'desc'}),
                    'license': 'Licence Ouverte / Open Licence 2.0',
                    'license_url': 'https://www.etalab.gouv.fr/licence-ouverte-open-licence/',
                    'attribution': "Source : Hub'Eau (OFB, Service Central Vigicrues, BRGM)",
                    'measurement_unit_original': 'mm',
                })
                stations.append(station)
            time.sleep(0.15)
    if len(stations) < 12:
        raise RuntimeError(f"Hub'Eau returned only {len(stations)} current French river gauges")
    attach_french_history_baselines(stations, previous_levels or [], now)
    return stations


def france_temperatures(geojson: dict, now: float):
    """Import French main-river temperature observations and station metadata.

    The station catalogue includes long-dormant thermometers. Publish a sensor
    only while it has a measurement in the last eight days; a temporarily
    interrupted site remains visible, and a revived site returns automatically.
    The map applies its stricter 24-hour colouring threshold.
    """
    boxes = (
        ('0,47.5,7.8,50.2', ('Maas', 'Mosel', 'Seine')),
        ('-2.6,44.5,4.7,48.3', ('Loire',)),
        ('-1.0,42.2,2.4,45.1', ('Garonne',)),
        ('-1.0,44.4,3.0,46.1', ('Dordogne',)),
        ('4,43,5.5,45', ('Rhône',)),
        ('4.5,45,6.7,46.7', ('Rhône',)),
    )
    names = {'la meuse': 'Maas', 'la moselle': 'Mosel', 'la seine': 'Seine',
             'la loire': 'Loire', 'la garonne': 'Garonne',
             'la dordogne': 'Dordogne', 'le rhône': 'Rhône', 'le rhone': 'Rhône'}
    routes = {river: lines_for(geojson, river) for river in set(names.values())}
    if not any(routes.values()):
        raise RuntimeError('No mapped French main-river lines')
    candidates = {}
    for bbox, allowed in boxes:
        if not any(routes[river] for river in allowed):
            continue
        catalogue = fetch_json(query_url(HUB_TEMPERATURE + 'station', {
            'format': 'json', 'bbox': bbox, 'size': 1000,
        }), timeout=60)
        if not isinstance(catalogue.get('data'), list):
            raise RuntimeError('Hub\'Eau temperature catalogue missing')
        if catalogue.get('next'):
            raise RuntimeError('Hub\'Eau temperature catalogue exceeded one page')
        for row in catalogue['data']:
            river = names.get(str(row.get('libelle_cours_eau') or '').strip().casefold())
            code = str(row.get('code_station') or '').strip()
            lon, lat = number(row.get('longitude')), number(row.get('latitude'))
            if river not in allowed or not routes[river] or not code or lon is None or lat is None:
                continue
            if distance_km(lon, lat, routes[river]) > 1.5:
                continue
            candidates[code] = {
                'id': 'fr-hubeau-temp-' + code,
                'name': row.get('libelle_station') or code,
                'river': river, 'country': 'FR', 'src': 'fr-hubeau-temperature',
                'lat': lat, 'lon': lon, 'params': {'wt': True},
                'source_url': query_url(HUB_TEMPERATURE + 'chronique', {
                    'format': 'json', 'code_station': code, 'size': 1, 'sort': 'desc',
                }),
                'license': 'Licence Ouverte / Open Licence 2.0',
                'license_url': 'https://www.etalab.gouv.fr/licence-ouverte-open-licence/',
                'attribution': "Source : Hub'Eau / Naïades (OFB, BRGM)",
                'data_note': ('Hub’Eau/Naïades-Messstelle: nur eine datierte Messung innerhalb '
                              'von 24 Stunden färbt den Fluss; ohne solchen Wert bleibt der Messort grau.'),
            }
    if not candidates:
        raise RuntimeError('No mapped Hub\'Eau French temperature stations')
    begin = datetime.fromtimestamp(now - 8 * 86400, timezone.utc).date().isoformat()
    readings_url = query_url(HUB_TEMPERATURE + 'chronique', {
        'format': 'json', 'code_station': ','.join(sorted(candidates)),
        'date_debut_mesure': begin, 'size': 5000,
    })
    by_code = {code: [] for code in candidates}
    rows = []
    seen_pages = set()
    while readings_url:
        if readings_url in seen_pages or len(seen_pages) >= 25:
            raise RuntimeError('Hub\'Eau temperature pagination did not complete')
        if not readings_url.startswith(HUB_TEMPERATURE + 'chronique?'):
            raise RuntimeError('Hub\'Eau temperature pagination left the official endpoint')
        seen_pages.add(readings_url)
        readings = fetch_json(readings_url, timeout=45)
        if not isinstance(readings.get('data'), list):
            raise RuntimeError('Hub\'Eau temperature observations missing')
        rows.extend(readings['data'])
        readings_url = readings.get('next')
    for row in rows:
        code = str(row.get('code_station') or '').strip()
        value = number(row.get('resultat'))
        if code not in by_code or value is None or not -2 <= value <= 40:
            continue
        if row.get('symbole_unite') != '°C':
            continue
        try:
            local = datetime.fromisoformat(
                str(row['date_mesure_temp']) + 'T' + str(row['heure_mesure_temp'])
            ).replace(tzinfo=ZoneInfo('Europe/Paris'))
        except (KeyError, TypeError, ValueError):
            continue
        observed = local.isoformat()
        if not now - 8 * 86400 <= stamp(observed) <= now + 900:
            continue
        by_code[code].append({'t': observed, 'v': value})
    stations = []
    for code, points in by_code.items():
        history = hourly(points, now)
        if not history:
            continue
        current = history[-1]
        stations.append({**candidates[code],
                         'items': [{'label': 'Wassertemperatur', 'value': current['v'],
                                    'unit': '°C', 'time': current['t']}],
                         'history': {'Wassertemperatur': history}})
    return stations, len(candidates)


def synapses_temperatures(geojson: dict, now: float):
    """Use timestamped SYNAPSES measurements, not the date of its J+1 WFS summary.

    The public graph service uses parameter 9 for water temperature and Unix
    seconds for observations. A daily summary's date alone is not proof that a
    sensor supplied a new measurement; stale readings therefore stay stale.
    Bottom sensors are deliberately excluded from the main-river map.
    """
    route = lines_for(geojson, 'Seine')
    if not route:
        raise RuntimeError('No mapped Seine line')
    begin = datetime.fromtimestamp(now - 31 * 86400, timezone.utc).strftime('%Y%m%d')
    end = datetime.fromtimestamp(now, timezone.utc).strftime('%Y%m%d')
    url = query_url(SYNAPSES_DATA, {
        'dateDebut': begin, 'dateFin': end,
        'lieux': ','.join(SYNAPSES_SURFACE), 'parametres': '9',
    })
    payload = fetch_json(url)
    curves = payload.get('courbes')
    if not isinstance(curves, list) or len(curves) != len(SYNAPSES_SURFACE):
        raise RuntimeError('SYNAPSES returned an incomplete temperature response')
    points_by_id = {key: [] for key in SYNAPSES_SURFACE}
    for curve in curves:
        key = str(curve.get('idlieu') or '')
        if key not in points_by_id or str(curve.get('idparametre')) != '9':
            raise RuntimeError('SYNAPSES returned an unexpected station or parameter')
        for raw in str(curve.get('courbe') or '').split(';'):
            parts = raw.split('|')
            if len(parts) != 2:
                continue
            try:
                observed_seconds = int(parts[0])
            except ValueError:
                continue
            value = number(parts[1])
            if (value is None or not -2 <= value <= 40
                    or not now - 31 * 86400 <= observed_seconds <= now + 900):
                continue
            observed = datetime.fromtimestamp(observed_seconds, timezone.utc).isoformat()
            points_by_id[key].append({'t': observed, 'v': value})
    stations = []
    for key, (name, lon, lat) in SYNAPSES_SURFACE.items():
        if distance_km(lon, lat, route) > 1.5:
            raise RuntimeError(f'SYNAPSES station {name} is off the mapped Seine')
        history = hourly(points_by_id[key], now, keep_days=31)
        latest = history[-1] if history else None
        stations.append({
            'id': 'fr-synapses-' + key, 'name': name + ' · Seine (Oberfläche)',
            'river': 'Seine', 'country': 'FR', 'src': 'fr-synapses',
            'lat': lat, 'lon': lon, 'params': {'wt': True},
            'source_url': SYNAPSES_PAGE, 'attribution': 'GIP Seine-Aval · réseau SYNAPSES',
            'data_note': 'Oberflächenmessung im tidebeeinflussten Seine-Ästuar; keine Temperatur für den gesamten Fluss.',
            'items': [{'label': 'Wassertemperatur',
                       'value': latest['v'] if latest else None, 'unit': '°C',
                       'time': latest['t'] if latest else None,
                       **({} if latest else {'quality': 'unavailable'})}],
            'history': {'Wassertemperatur': history} if history else {},
        })
    return stations


def parse_duero_temperatures(payload: dict, geojson: dict, now: float, previous: list):
    """Official SAICA provisional water temperatures (not the TA air sensor)."""
    route = lines_for(geojson, 'Duero')
    features = payload.get('features')
    if not route or not isinstance(features, list) or not features:
        raise ValueError('Missing Duero geodata or SAICA station data')
    rows = {s['id']: s for s in previous if s.get('src') == DUERO_SAICA_SOURCE
            and has_recent_temperature(s, now)}
    for feature in features:
        p = feature.get('properties') or {}
        station = str(p.get('id') or '')
        river = str(p.get('river') or '').strip()
        if (not river or not re.fullmatch(r'EC\d+', station) or number(p.get('comm')) != 0
                or not str(p.get('id_te') or '').startswith(station + '_')):
            continue
        temp, seconds = number(p.get('te_value')), number(p.get('timestamp'))
        # A negative value from this freshwater network is not used to colour a river.
        if temp is None or not 0 <= temp <= 35 or seconds is None or not now-86400 <= seconds <= now+900:
            continue
        geom = feature.get('geometry') or {}
        coordinates = geom.get('coordinates') or []
        if geom.get('type') != 'Point' or len(coordinates) < 2:
            continue
        lon, lat = map(number, coordinates[:2])
        if lon is None or lat is None or not (39 < lat < 44 and -8 < lon < -1):
            continue
        if river.casefold() == 'duero' and distance_km(lon, lat, route) > .3:
            continue
        sid = DUERO_SAICA_SOURCE + '-' + station.lower()
        old = rows.get(sid, {})
        observed = datetime.fromtimestamp(seconds, timezone.utc).isoformat()
        prior = (old.get('history') or {}).get('Wassertemperatur', [])
        if not prior:
            prior = [{'t': i['time'], 'v': i['value']} for i in old.get('items', [])
                     if i.get('time') and i.get('value') is not None]
        history = hourly(prior + [{'t': observed, 'v': temp}], now, keep_days=8)
        if not history:
            continue
        latest = history[-1]
        rows[sid] = {
            'id': sid, 'name': str(p.get('station') or p.get('location') or station),
            'lat': lat, 'lon': lon, 'river': river, 'country': 'ES', 'src': DUERO_SAICA_SOURCE,
            'measurement_medium': 'inland_water',
            'water_body_type': 'canal' if river.casefold().startswith('canal') else 'river',
            'source_url': DUERO_SAICA_TABLE, 'attribution': 'Confederación Hidrográfica del Duero · SIRCA/SAICA',
            'data_note': 'Vorläufige Wassertemperatur der amtlichen Messstelle (SIRCA/SAICA).',
            'params': {'wt': True},
            'items': [{'label': 'Wassertemperatur', 'value': latest['v'], 'time': latest['t'],
                       'unit': '°C', 'provisional': True}],
            'history': {'Wassertemperatur': history},
        }
    return list(rows.values())


def duero_temperatures(geojson: dict, now: float, previous: list):
    url = query_url(DUERO_SAICA_WFS, {
        'service': 'WFS', 'version': '1.1.0', 'request': 'GetFeature',
        'typename': 'intranet-mysql:INTRANET_TiempoRealSaica',
        'outputFormat': 'application/json', 'srsname': 'EPSG:4326',
    })
    return parse_duero_temperatures(fetch_json(url,timeout=12),geojson,now,previous)


def arpa_levels(geojson: dict, now: float):
    # ARPA's map is a no-column visualization. Its public backing table is nf78-nj6b.
    meta = fetch_json(query_url(ARPA_META, {
        '$where': "tipologia = 'Livello Idrometrico'", '$limit': 1000}), timeout=35)
    stations = {}
    routes = {river: lines_for(geojson, river) for river in ('Ticino', 'Po')}
    for s in meta:
        lon, lat = number(s.get('lng')), number(s.get('lat'))
        sid = str(s.get('idsensore') or '').strip()
        river = ('Po' if re.search(r'\bPo\b', str(s.get('nomestazione') or ''), re.I)
                 else 'Ticino')
        if (not sid or lon is None or lat is None
                or distance_km(lon, lat, routes[river]) > 1.0):
            continue
        stations[sid] = {
            'id': 'it-arpa-' + sid, 'name': s.get('nomestazione') or f'{river} {sid}',
            'river': river, 'country': 'IT', 'src': 'it-arpa-lombardia',
            'source': 'it-arpa-lombardia', 'lat': lat, 'lon': lon, 'unit': 'cm',
            'arpa_sensor_id': sid, 'station_elevation_m': number(s.get('quota')),
        }
    if len(stations) < 3:
        raise RuntimeError(f'ARPA Lombardia returned only {len(stations)} Ticino level sensors')
    ids = list(stations)
    start = (datetime.now(timezone.utc) - timedelta(days=ARPA_LOOKBACK_DAYS)).replace(
        hour=0, minute=0, second=0, microsecond=0).strftime('%Y-%m-%dT%H:%M:%S.000')
    where = "idsensore in (" + ','.join("'" + sid + "'" for sid in ids) + ") AND data >= '" + start + "'"
    payload = fetch_json(query_url(ARPA_DATA, {
        '$where': where, '$limit': 10000, '$order': 'data DESC'}), timeout=45)
    by_id = {sid: [] for sid in ids}
    for row in payload:
        sid = str(row.get('idsensore') or '')
        value = number(row.get('valore'))
        # VA/VV are valid; no-data, uncertain, and invalid values are not measurements.
        if sid not in by_id or value is None or row.get('stato') not in ('VA', 'VV'):
            continue
        # ARPA labels timestamps as standard/solar time (UTC+01), year-round.
        raw_time = str(row.get('data') or '').replace(' ', 'T')
        if raw_time.endswith('Z'):
            observed = raw_time
        else:
            observed = raw_time[:19] + '+01:00'
        if stamp(observed) > now + 900 or stamp(observed) < now - (ARPA_LOOKBACK_DAYS + 1) * 86400:
            continue
        by_id[sid].append({'t': observed, 'v': value})
    result = []
    for sid, meta_row in stations.items():
        points = by_id[sid]
        if not points:
            continue
        points.sort(key=lambda x: stamp(x['t']))
        history = hourly(points, now)
        latest = max(points, key=lambda x: stamp(x['t']))
        meta_row.update({
            'current': latest, 'history': history,
            'items': [{'label': 'Pegelstand', 'value': latest['v'], 'unit': 'cm', 'time': latest['t']}],
            'license': 'CC0-1.0', 'license_url': 'https://creativecommons.org/publicdomain/zero/1.0/',
            'attribution': 'ARPA Lombardia',
            'source_url': 'https://www.dati.lombardia.it/resource/647i-nhxk.json',
            'data_note': 'Rohwert in cm; die Behörde veröffentlicht für diese Station keinen Referenz-Mittelwasserstand.',
        })
        result.append(meta_row)
    if len(result) < 3:
        raise RuntimeError(f'ARPA Lombardia returned only {len(result)} current Ticino readings')
    return result


def veneto_levels(geojson: dict, now: float, previous: list | None = None):
    """Official ARPAV water-level observations, never air temperature.

    Each reading carries its own ISO timestamp. The catalogue also contains
    inactive sensors with 1970 placeholders; they are not current measurements.
    River-name and main-stem geometry must both agree to avoid side canals.
    """
    payload = fetch_json(VENETO_LEVELS)
    rows = payload.get('stazioni')
    if not isinstance(rows, list) or len(rows) < 100:
        raise RuntimeError('ARPAV returned an incomplete station catalogue')
    routes = {river: lines_for(geojson, river) for river in ('Po', 'Adige', 'Piave')}
    old = {str(s.get('id')): s for s in (previous or [])
           if s.get('src') == 'it-arpav'}
    stations = []
    for row in rows:
        name = str(row.get('nome_stazione') or '')
        river = next((r for r in routes if re.match(r'^' + r + r'\b', name, re.I)), None)
        if not river:
            continue
        lon, lat = number(row.get('longitudine')), number(row.get('latitudine'))
        sid = str(row.get('codice_stazione') or '').strip()
        if not sid or lon is None or lat is None or distance_km(lon, lat, routes[river]) > 1.5:
            continue
        measurement = row.get('misura') or {}
        value = number(measurement.get('valore'))
        observed = measurement.get('dataora')
        if value is None or not observed or not now - 31 * 86400 <= stamp(observed) <= now + 900:
            # Keep the last genuine observation (with its original timestamp),
            # but never present a 1970 placeholder as a fresh value.
            if 'it-arpav-' + sid in old:
                stations.append(old['it-arpav-' + sid])
            continue
        point = {'t': observed, 'v': round(value * 100, 1)}  # m -> cm
        prior = old.get('it-arpav-' + sid, {})
        history = prior.get('history') or []
        if isinstance(history, dict):
            history = history.get('Pegelstand') or []
        history = hourly(history + [point], now, keep_days=31)
        stations.append({
            'id': 'it-arpav-' + sid, 'name': name, 'river': river,
            'country': 'IT', 'src': 'it-arpav', 'source': 'it-arpav',
            'lat': lat, 'lon': lon, 'unit': 'cm', 'current': point,
            'history': history,
            'items': [{'label': 'Pegelstand', 'value': point['v'],
                       'unit': 'cm', 'time': observed}],
            'license': 'CC BY 4.0',
            'license_url': 'https://creativecommons.org/licenses/by/4.0/',
            'attribution': 'ARPAV – Agenzia Regionale per la Prevenzione e Protezione Ambientale del Veneto',
            'source_url': VENETO_LEVELS,
            'data_note': 'Automatischer, noch nicht validierter Pegelstand in cm; kein amtliches Mittelwasser.',
        })
    if len(stations) < 10:
        raise RuntimeError(f'ARPAV returned only {len(stations)} usable main-stem gauges')
    return stations


def south_tyrol_adige(geojson: dict, now: float, old_levels: list, old_temps: list):
    """Bolzano's W is water level in cm; WT is measured water temperature.

    The feed's ``lastUpdated`` is local civil time without an offset. Attach
    Europe/Rome before serializing so winter and summer readings retain their
    real age. Do not promote air temperature (``t``) into a water value.
    """
    rows = fetch_json(SOUTH_TYROL_STATIONS).get('rows')
    if not isinstance(rows, list) or len(rows) < 20:
        raise RuntimeError('Bolzano returned an incomplete hydrometric catalogue')
    route = lines_for(geojson, 'Adige')
    previous_levels = {s.get('id'): s for s in old_levels if s.get('src') == 'it-bolzano'}
    previous_temps = {s.get('id'): s for s in old_temps if s.get('src') == 'it-bolzano'}
    levels, temperatures = [], []
    for row in rows:
        if not re.match(r'^ADIGE\b', str(row.get('name') or ''), re.I):
            continue
        lon, lat = number(row.get('longitude')), number(row.get('latitude'))
        if lon is None or lat is None or distance_km(lon, lat, route) > 1.5:
            continue
        codes = {entry.get('code') for entry in row.get('measurements') or []}
        raw_time = row.get('lastUpdated')
        try:
            observed = datetime.fromisoformat(raw_time).replace(
                tzinfo=ZoneInfo('Europe/Rome')).isoformat()
        except (TypeError, ValueError):
            continue
        if not now - 31 * 86400 <= stamp(observed) <= now + 900:
            continue
        sid = str(row.get('id'))
        common = {
            'name': row.get('name').title(), 'river': 'Adige', 'country': 'IT',
            'src': 'it-bolzano', 'source': 'it-bolzano', 'lat': lat, 'lon': lon,
            'license': 'CC0-1.0',
            'license_url': 'https://creativecommons.org/publicdomain/zero/1.0/',
            'attribution': 'Provincia autonoma di Bolzano – Agenzia per la protezione civile',
            'source_url': SOUTH_TYROL_STATIONS,
        }
        if 'W' in codes and (level := number(row.get('w'))) is not None:
            key = 'it-bolzano-level-' + sid
            point = {'t': observed, 'v': level}
            prior = previous_levels.get(key, {}).get('history') or []
            if isinstance(prior, dict):
                prior = prior.get('Pegelstand') or []
            levels.append({**common, 'id': key, 'unit': 'cm', 'current': point,
                           'history': hourly(prior + [point], now, keep_days=31),
                           'items': [{'label': 'Pegelstand', 'value': level,
                                      'unit': 'cm', 'time': observed}],
                           'data_note': 'Amtlicher Pegelstand in cm; kein amtliches Mittelwasser.'})
        if 'WT' in codes and (temp := number(row.get('wt'))) is not None and -2 <= temp <= 40:
            key = 'it-bolzano-temp-' + sid
            point = {'t': observed, 'v': temp}
            prior = (previous_temps.get(key, {}).get('history') or {}).get('Wassertemperatur') or []
            temperatures.append({**common, 'id': key, 'params': {'wt': True},
                                 'history': {'Wassertemperatur': hourly(prior + [point], now, keep_days=31)},
                                 'items': [{'label': 'Wassertemperatur', 'value': temp,
                                            'unit': '°C', 'time': observed}]})
    if len(levels) < 4 or len(temperatures) < 4:
        raise RuntimeError(f'Bolzano returned only {len(levels)} Adige gauges and {len(temperatures)} thermometers')
    return levels, temperatures


def arpae_po_temperatures(geojson: dict, now: float):
    """Measured Po water temperature from ARPAE's B13082 telemetry, not air.

    The official source uses Kelvin and includes canals and port gauges. Only
    Po main-stem stations close to the mapped line can colour that river.
    """
    route = lines_for(geojson, 'Po')
    if not route:
        raise RuntimeError('No mapped Po main-river line')
    base = ARPAE_REALTIME + '/'
    variable = ARPAE_WATER_TEMPERATURE
    sensors = fetch_json(base + 'sensors/' + variable, timeout=30)
    catalogue = fetch_json(base + 'stations', timeout=35)
    if not isinstance(sensors, list) or not isinstance(catalogue, list) or len(catalogue) < 100:
        raise RuntimeError('ARPAE returned an incomplete water-temperature catalogue')
    ids = {str(row.get('station')) for row in sensors if isinstance(row, dict)}
    start = datetime.fromtimestamp(now - 8 * 86400, timezone.utc).date().isoformat()
    end = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    stations = []
    for row in catalogue:
        sid = str(row.get('id') or '')
        if sid not in ids or (row.get('subbasin') or {}).get('name') != 'PO':
            continue
        name = str(row.get('name') or '')
        if re.search(r'\b(conca|porto|canale|darsena)\b', name, re.I):
            continue
        coord = (row.get('geometry') or {}).get('coordinates') or []
        if len(coord) < 2:
            continue
        lon, lat = number(coord[0]), number(coord[1])
        if lon is None or lat is None or distance_km(lon, lat, route) > 1.5:
            continue
        try:
            latest = fetch_json(base + 'lastdata/' + sid + '/' + variable, timeout=20)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:  # sensor exists in metadata but has no live series
                continue
            raise
        if not isinstance(latest, dict):
            continue
        observed = latest.get('datetime')
        kelvin = number(latest.get('value'))
        if (kelvin is None or not 271.15 <= kelvin <= 313.15
                or not now - 8 * 86400 <= stamp(observed) <= now + 900):
            continue
        current = {'t': observed, 'v': round(kelvin - 273.15, 2)}
        try:
            series = fetch_json(base + 'timeseries/' + sid + '/' + variable
                                + '/' + start + '/' + end, timeout=30)
        except (urllib.error.URLError, TimeoutError, ValueError):
            series = []  # retain the independently verified latest observation
        if not isinstance(series, list):
            series = []
        history = hourly([{'t': p.get('t'), 'v': round(k - 273.15, 2)}
                          for p in series if isinstance(p, dict)
                          if (k := number(p.get('v'))) is not None and 271.15 <= k <= 313.15]
                         + [current], now)
        key = 'it-arpae-po-' + re.sub(r'[^A-Za-z0-9]+', '-', sid).strip('-')
        stations.append({
            'id': key, 'name': name, 'river': 'Po', 'country': 'IT',
            'src': 'it-arpae', 'source': 'it-arpae', 'lat': lat, 'lon': lon,
            'params': {'wt': True},
            'items': [{'label': 'Wassertemperatur', 'value': current['v'],
                       'unit': '°C', 'time': observed}],
            'history': {'Wassertemperatur': history},
            'license': 'CC BY 4.0',
            'license_url': 'https://creativecommons.org/licenses/by/4.0/',
            'attribution': 'Arpae Emilia-Romagna (https://www.arpae.it/); Kelvin in °C umgerechnet',
            'source_url': ARPAE_PUBLIC_MAP,
            'data_note': 'Automatische, vorläufige Wassertemperaturmessung am Po; amtlicher Rohwert in Kelvin.',
        })
    if not stations:
        raise RuntimeError('ARPAE returned no recent Po main-stem water temperatures')
    return stations


def tuscany_levels(geojson: dict, now: float, previous: list | None = None):
    """Live SIR hydrometry for the Arno and Tuscan upper Tevere.

    Station positions are the official WFS active-idrometer catalogue in
    EPSG:4326. The live table publishes gauge height in metres and expressly
    labels its timestamps as *ora solare* (fixed UTC+01, even in summer).
    """
    page = fetch_text(TUSCANY_LEVELS)
    catalogue = fetch_json(TUSCANY_CATALOGUE).get('features') or []
    if len(catalogue) < 150:
        raise RuntimeError('SIR returned an incomplete active-idrometer catalogue')
    positions = {str(f.get('properties', {}).get('id_stazione')):
                 (f.get('geometry') or {}).get('coordinates')
                 for f in catalogue}
    routes = {river: lines_for(geojson, river) for river in ('Arno', 'Tevere')}
    old = {str(s.get('id')): s for s in (previous or [])
           if s.get('src') == 'it-sir-toscana'}
    result = []
    for match in re.finditer(r'\[\d+\]\s*=\s*new Array\(([^;]+)\);', page):
        try:
            fields = json.loads('[' + match.group(1) + ']')
        except ValueError:
            continue
        if len(fields) < 14 or fields[1] not in routes:
            continue
        sid, river, name = fields[:3]
        if re.search(r'\b(Cassa|Invaso)\b', name, re.I):
            continue  # flood-retention basins are not the free river channel
        coord = positions.get(str(sid))
        if not coord or len(coord) < 2 or distance_km(coord[0], coord[1], routes[river]) > 1.5:
            continue
        value = number(fields[8])
        try:
            date = datetime.strptime(str(fields[13]), '%d/%m %H.%M').replace(
                year=datetime.fromtimestamp(now, timezone(timedelta(hours=1))).year,
                tzinfo=timezone(timedelta(hours=1)))
            if date.timestamp() > now + 86400:
                date = date.replace(year=date.year - 1)
        except (TypeError, ValueError):
            continue
        if value is None or not now - 31 * 86400 <= date.timestamp() <= now + 900:
            continue
        observed = date.isoformat()
        key = 'it-sir-toscana-' + str(sid)
        point = {'t': observed, 'v': round(value * 100, 1)}
        prior = old.get(key, {}).get('history') or []
        if isinstance(prior, dict):
            prior = prior.get('Pegelstand') or []
        result.append({
            'id': key, 'name': re.sub(r'\s*\((?:GPRS|RADIO)\).*$', '', name),
            'river': river, 'country': 'IT', 'src': 'it-sir-toscana',
            'source': 'it-sir-toscana', 'lat': coord[1], 'lon': coord[0],
            'unit': 'cm', 'current': point,
            'history': hourly(prior + [point], now, keep_days=31),
            'items': [{'label': 'Pegelstand', 'value': point['v'],
                       'unit': 'cm', 'time': observed}],
            'license': 'CC BY-SA 4.0',
            'license_url': 'https://creativecommons.org/licenses/by-sa/4.0/',
            'attribution': 'Settore Idrologico e Geologico Regionale (SIR) – Regione Toscana',
            'source_url': TUSCANY_LEVELS,
            'data_note': 'Automatischer, unvalidierter Pegelstand in cm; kein amtliches Mittelwasser.',
        })
    if len(result) < 10:
        raise RuntimeError(f'SIR returned only {len(result)} usable Arno/Tevere gauges')
    return result


def piedmont_po_levels(geojson: dict, now: float, previous: list | None = None):
    """Official ARPA Piemonte Po gauges; hydrometric_level is metres, not °C."""
    catalogue = fetch_json(PIEDMONT_BASE + 'pie_anag?page_size=10000')
    if not isinstance(catalogue, list) or len(catalogue) < 300:
        raise RuntimeError('ARPA Piemonte returned an incomplete station catalogue')
    route = lines_for(geojson, 'Po')
    candidates = [s for s in catalogue if str(s.get('river_name') or '').casefold() == 'po'
                  and number(s.get('lng')) is not None and number(s.get('lat')) is not None
                  and distance_km(number(s['lng']), number(s['lat']), route) <= 1.5]
    if len(candidates) < 7:
        raise RuntimeError(f'Only {len(candidates)} Piedmont Po stations match the main stem')
    old = {str(s.get('id')): s for s in (previous or [])
           if s.get('src') == 'it-arpa-piemonte'}

    def station_readings(station):
        code = str(station['station_code'])
        payload = fetch_json(query_url(PIEDMONT_BASE + 'data_pie',
                                       {'station_code': code, 'page_size': 10000}))
        rows = payload.get('data') or []
        if payload.get('total_pages', 0) > 1:
            raise RuntimeError(f'Po gauge {code} response was truncated')
        points = []
        for row in rows:
            value = number(row.get('hydrometric_level'))
            observed = row.get('date')
            if value is not None and observed and now - 31 * 86400 <= stamp(observed) <= now + 900:
                points.append({'t': observed, 'v': round(value * 100, 1)})
        return station, points

    result = []
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = [executor.submit(station_readings, station) for station in candidates]
        for future in as_completed(futures):
            row, points = future.result()
            code = str(row['station_code'])
            key = 'it-arpa-piemonte-' + code
            if not points:
                if key in old:
                    result.append(old[key])
                continue
            latest = max(points, key=lambda p: stamp(p['t']))
            prior = old.get(key, {}).get('history') or []
            if isinstance(prior, dict):
                prior = prior.get('Pegelstand') or []
            result.append({
                'id': key, 'name': row.get('name') or f'Po {code}',
                'river': 'Po', 'country': 'IT', 'src': 'it-arpa-piemonte',
                'source': 'it-arpa-piemonte', 'lat': number(row['lat']),
                'lon': number(row['lng']), 'unit': 'cm', 'current': latest,
                'history': hourly(prior + points, now, keep_days=31),
                'items': [{'label': 'Pegelstand', 'value': latest['v'],
                           'unit': 'cm', 'time': latest['t']}],
                'license': 'CC BY 4.0',
                'license_url': 'https://creativecommons.org/licenses/by/4.0/',
                'attribution': 'ARPA Piemonte',
                'source_url': PIEDMONT_BASE + 'data_pie?station_code=' + urllib.parse.quote(code),
                'data_note': 'Hydrometrischer Pegelstand in cm; kein amtliches Mittelwasser.',
            })
    if len(result) < 5:
        raise RuntimeError(f'ARPA Piemonte returned only {len(result)} usable Po gauges')
    return result


def main():
    now = datetime.now(timezone.utc).timestamp()
    previous = read_json(OUT, {})
    old_levels = previous.get('level_stations', [])
    old_temperatures = previous.get('temperature_stations', [])
    sources = {}
    errors = {}
    geojson = read_json(GEOMETRY, {})
    try:
        sources['at-ktn'] = ktn_levels(geojson, now)
        print('Kärnten Drau Pegel:', len(sources['at-ktn']))
    except Exception as exc:
        errors['at-ktn'] = str(exc)[:240]
        sources['at-ktn'] = [s for s in old_levels if s.get('src') == 'at-ktn']
    try:
        catalogue = (read_json(ROOT / 'assets/data/europe-level.json', {})
                     or read_json(ROOT / 'europe-level.json', {})).get('stations', [])
        sources['at-stmk'] = steiermark_levels(geojson, now, catalogue)
        print('Steiermark Mur Pegel:', len(sources['at-stmk']))
    except Exception as exc:
        errors['at-stmk'] = str(exc)[:240]
        sources['at-stmk'] = [s for s in old_levels if s.get('src') == 'at-stmk']
    try:
        sources['fr-hubeau'] = france_levels(geojson, now, old_levels)
        print('Hub’Eau französische Hauptfluss-Pegel:', len(sources['fr-hubeau']),
              'davon mit historischem Tagesmedian-Vergleich:',
              sum(bool(s.get('history_baseline')) for s in sources['fr-hubeau']))
    except Exception as exc:
        errors['fr-hubeau'] = str(exc)[:240]
        sources['fr-hubeau'] = [{k: v for k, v in s.items() if k != 'reference_band'}
                                for s in old_levels if s.get('src') == 'fr-hubeau']
    try:
        french_temperatures, candidate_count = france_temperatures(geojson, now)
        live_count = sum(s['items'][0]['value'] is not None for s in french_temperatures)
        print('Hub’Eau französische Hauptfluss-Temperatur:', live_count,
              'mit Messwert von', candidate_count, 'registrierten Stationen')
    except Exception as exc:
        errors['fr-hubeau-temperature'] = str(exc)[:240]
        french_temperatures = [s for s in old_temperatures
                               if s.get('src') == 'fr-hubeau-temperature'
                               and has_recent_temperature(s, now)]
        candidate_count = None
        live_count = sum(s['items'][0]['value'] is not None for s in french_temperatures)
    try:
        seine_temperatures = synapses_temperatures(geojson, now)
        print('SYNAPSES Seine Oberflächenstationen:', len(seine_temperatures),
              'mit Messwert:', sum(s['items'][0]['value'] is not None
                                  for s in seine_temperatures))
    except Exception as exc:
        errors['fr-synapses'] = str(exc)[:240]
        seine_temperatures = [s for s in old_temperatures if s.get('src') == 'fr-synapses']
    try:
        duero = duero_temperatures(geojson, now, old_temperatures)
        print('SIRCA/SAICA Duero-Wassertemperatur:', len(duero))
    except Exception as exc:
        errors[DUERO_SAICA_SOURCE] = str(exc)[:240]
        duero = [s for s in old_temperatures if s.get('src') == DUERO_SAICA_SOURCE
                 and has_recent_temperature(s, now)]
    try:
        ebro = collect_ebro(datetime.fromtimestamp(now, timezone.utc), old_temperatures)
        if not ebro:
            raise RuntimeError('No usable CHEbro measurements or cached rows')
        print('CHEbro SAICA temperature stations:', len(ebro))
    except Exception as exc:
        errors[EBRO_SAICA_SOURCE] = str(exc)[:240]
        ebro = [s for s in old_temperatures if s.get('src') == EBRO_SAICA_SOURCE
                and has_recent_temperature(s, now)]
    try:
        sources['it-arpa-lombardia'] = arpa_levels(geojson, now)
        print('ARPA Lombardia Ticino-Pegel:', len(sources['it-arpa-lombardia']))
    except Exception as exc:
        errors['it-arpa-lombardia'] = str(exc)[:240]
        sources['it-arpa-lombardia'] = [s for s in old_levels if s.get('src') == 'it-arpa-lombardia']
    try:
        sources['it-arpav'] = veneto_levels(geojson, now, old_levels)
        print('ARPAV Po/Adige/Piave Pegel:', len(sources['it-arpav']))
    except Exception as exc:
        errors['it-arpav'] = str(exc)[:240]
        sources['it-arpav'] = [s for s in old_levels if s.get('src') == 'it-arpav']
    try:
        sources['it-bolzano'], bolzano_temperatures = south_tyrol_adige(
            geojson, now, old_levels, old_temperatures)
        print('Bozen Adige Pegel/Temperatur:', len(sources['it-bolzano']),
              len(bolzano_temperatures))
    except Exception as exc:
        errors['it-bolzano'] = str(exc)[:240]
        sources['it-bolzano'] = [s for s in old_levels if s.get('src') == 'it-bolzano']
        bolzano_temperatures = [s for s in old_temperatures if s.get('src') == 'it-bolzano']
    try:
        arpae_temperatures = arpae_po_temperatures(geojson, now)
        print('ARPAE Po-Wassertemperatur:', len(arpae_temperatures))
    except Exception as exc:
        errors['it-arpae'] = str(exc)[:240]
        arpae_temperatures = [s for s in old_temperatures
                             if s.get('src') == 'it-arpae' and has_recent_temperature(s, now)]
    try:
        sources['it-sir-toscana'] = tuscany_levels(geojson, now, old_levels)
        print('SIR Toscana Arno/Tevere Pegel:', len(sources['it-sir-toscana']))
    except Exception as exc:
        errors['it-sir-toscana'] = str(exc)[:240]
        sources['it-sir-toscana'] = [s for s in old_levels if s.get('src') == 'it-sir-toscana']
    try:
        sources['it-arpa-piemonte'] = piedmont_po_levels(geojson, now, old_levels)
        print('ARPA Piemonte Po Pegel:', len(sources['it-arpa-piemonte']))
    except Exception as exc:
        errors['it-arpa-piemonte'] = str(exc)[:240]
        sources['it-arpa-piemonte'] = [s for s in old_levels if s.get('src') == 'it-arpa-piemonte']

    # A failed service never erases its last successful readings.
    merged = {str(s.get('id')): s for group in sources.values() for s in group if s.get('id')}
    if len(merged) < 20:
        raise RuntimeError(f'Too few usable gauge stations ({len(merged)}); retaining previous file')
    report = {
        'updated': datetime.now(timezone.utc).isoformat(),
        'level_stations': list(merged.values()),
        'temperature_stations': [s for s in old_temperatures
                                 if s.get('src') not in ('fr-hubeau-temperature', 'fr-synapses',
                                                         'it-bolzano', 'it-arpae', DUERO_SAICA_SOURCE, EBRO_SAICA_SOURCE)]
                                + french_temperatures + seine_temperatures + bolzano_temperatures
                                + arpae_temperatures + duero + ebro,
        'source_report': {
            'at-ktn': {'count': len(sources['at-ktn']), 'url': KTN_URL},
            'at-stmk': {'count': len(sources['at-stmk']), 'url': STMK_BASE},
            'fr-hubeau': {'count': len(sources['fr-hubeau']),
                          'history_baseline_count': sum(bool(s.get('history_baseline'))
                                                      for s in sources['fr-hubeau']),
                          'base_url': HUB_BASE},
            'fr-hubeau-temperature': {'count': len(french_temperatures),
                                      'live_count': live_count,
                                      'candidate_count': candidate_count,
                                      'base_url': HUB_TEMPERATURE},
            'fr-synapses': {'count': len(seine_temperatures),
                            'measured_count': sum(s['items'][0]['value'] is not None
                                                  for s in seine_temperatures),
                            'source_url': SYNAPSES_PAGE},
            EBRO_SAICA_SOURCE: {'count': len(ebro), 'source_url': 'https://saica.chebro.es/json.php'},
            DUERO_SAICA_SOURCE: {'count': len(duero), 'source_url': DUERO_SAICA_TABLE},
            'it-arpa-lombardia': {'count': len(sources['it-arpa-lombardia']), 'dataset': ARPA_DATA},
            'it-arpav': {'count': len(sources['it-arpav']), 'dataset': VENETO_LEVELS},
            'it-bolzano': {'level_count': len(sources['it-bolzano']),
                           'temperature_count': len(bolzano_temperatures),
                           'dataset': SOUTH_TYROL_STATIONS},
            'it-arpae': {'temperature_count': len(arpae_temperatures),
                         'dataset': ARPAE_REALTIME + '/apidoc'},
            'it-sir-toscana': {'count': len(sources['it-sir-toscana']),
                               'dataset': TUSCANY_LEVELS, 'catalogue': TUSCANY_CATALOGUE},
            'it-arpa-piemonte': {'count': len(sources['it-arpa-piemonte']),
                                 'base_url': PIEDMONT_BASE},
        },
        'errors': errors,
        'note': 'Nur gemessene Pegel und Wassertemperaturen. Französische Pegelvergleiche stammen aus mindestens 300 Tagesmedianen amtlicher historischer Messungen derselben Station nach Aktivierung des aktuellen Höhenbezugs; kein amtliches Mittelwasser.',
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    temp = OUT.with_suffix('.tmp')
    temp.write_text(json.dumps(report, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    temp.replace(OUT)
    if errors:
        print('::warning::Ein oder mehrere Sensor-Feeds wurden nicht aktualisiert: ' + json.dumps(errors, ensure_ascii=False))


if __name__ == '__main__':
    main()
