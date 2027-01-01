"""USGS inland continuous observations, exclusively for the PetriKlar app.

No input of the public European maps/catalogues is modified. Source units,
timestamps, series IDs and qualifiers are retained; Fahrenheit is a UI choice.
Uses the modern USGS OGC API v1, not the retiring WaterServices API.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, HTTPRedirectHandler, build_opener

API = 'https://api.waterdata.usgs.gov/ogcapi/v1/'
ROOT = Path(__file__).resolve().parent
PARAMETERS = {'00010': ('Wassertemperatur', '°C'), '00011': ('Wassertemperatur', '°F'),
              '00060': ('Durchfluss', 'ft³/s'), '00065': ('Pegelstand', 'ft'),
              '00300': ('Sauerstoff', 'mg/l'), '00301': ('O₂-Sättigung', '%'),
              '00076': ('Trübung', 'NTU'), '63675': ('Trübung', 'NTU'),
              '63676': ('Trübung', 'NTRU'), '63680': ('Trübung', 'FNU')}
INLAND = {'ST': 'river', 'LK': 'lake', 'ST-CA': 'canal', 'ST-DCH': 'canal'}
UNITS = {'degC': '°C', 'degF': '°F', 'ft3/s': 'ft³/s', 'ft^3/s': 'ft³/s', 'ft': 'ft',
         'mg/l': 'mg/l', 'mg/L': 'mg/l', '% saturatn': '%', '%': '%', 'percent': '%',
         'FNU': 'FNU', '_FNU': 'FNU', 'NTU': 'NTU', '_NTU': 'NTU', 'NTRU': 'NTRU', '_NTRU': 'NTRU'}
LICENSE = 'https://api.waterdata.usgs.gov/ogcapi/v1/'


def timestamp(value):
    try:
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return dt.astimezone(timezone.utc) if dt.tzinfo else None
    except (ValueError, TypeError):
        return None


def read(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        return {}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    temporary.replace(path)


def safe_url(url):
    parsed = urlparse(url)
    return parsed.scheme == 'https' and parsed.netloc == 'api.waterdata.usgs.gov' and parsed.path.startswith('/ogcapi/v1/')


class USGSRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not safe_url(newurl):
            raise ValueError('Unsafe USGS redirect; API key not forwarded')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Client:
    def __init__(self, key='', timeout=150):
        self.key, self.timeout = key, timeout

    def request(self, url):
        if not safe_url(url):
            raise ValueError('Unsafe USGS pagination URL')
        headers = {'Accept': 'application/json', 'User-Agent': 'PetriKlar/1.0 (+https://www.petriklar.com)'}
        if self.key:
            headers['X-Api-Key'] = self.key
        for attempt in range(3):
            try:
                with build_opener(USGSRedirect()).open(Request(url, headers=headers), timeout=self.timeout) as response:
                    raw = response.read(40_000_001)
                if len(raw) > 40_000_000:
                    raise ValueError('USGS page exceeds size limit')
                return json.loads(raw)
            except HTTPError as error:
                if error.code not in (429, 500, 502, 503, 504) or attempt == 2:
                    raise RuntimeError(f'USGS HTTP {error.code}; previous app data kept') from None
                delay = error.headers.get('Retry-After', '15')
                time.sleep(min(120, max(2, int(delay) if delay.isdigit() else 15)) * (attempt + 1))

    def features(self, collection, query):
        url = API + 'collections/' + collection + '/items?' + urlencode({'f': 'json', 'limit': 10000, **query})
        seen, rows = set(), []
        while url:
            if url in seen or len(seen) >= 30:
                raise ValueError('USGS pagination loop/limit; refusing partial data')
            seen.add(url)
            page = self.request(url)
            if not isinstance(page.get('features'), list):
                raise ValueError('Invalid USGS feature collection')
            rows.extend(page['features'])
            print(f'USGS {collection}: page {len(seen)}, {len(rows)} records', flush=True)
            url = next((x['href'] for x in page.get('links', []) if x.get('rel') == 'next'), None)
        return rows


def filters():
    return ("parameter_code IN (" + ",".join("'"+code+"'" for code in PARAMETERS) + ") "
            "AND statistic_id = '00011' AND site_type_code IN ('ST','LK','ST-CA','ST-DCH') "
            "AND country_code = 'US' AND agency_code = 'USGS'")


def normalize(observations, metadata, now=None):
    now = now or datetime.now(timezone.utc)
    meta = {str(f.get('id') or f.get('properties', {}).get('id')): f for f in metadata}
    groups, candidates = {}, {}
    for feature in observations:
        p = feature.get('properties') or {}
        sid, code = str(p.get('monitoring_location_id', '')), str(p.get('parameter_code', ''))
        tsid = str(p.get('time_series_id', ''))
        source = meta.get(tsid)
        if not source or code not in PARAMETERS or p.get('statistic_id') != '00011':
            continue
        m = source.get('properties') or {}
        if m.get('monitoring_location_id') != sid or m.get('parameter_code') != code or m.get('statistic_id') != '00011':
            continue
        if m.get('country_code') != 'US' or m.get('agency_code') != 'USGS' or m.get('site_type_code') not in INLAND:
            continue
        stamp = timestamp(p.get('time'))
        if stamp is None or not now-timedelta(days=3) <= stamp <= now+timedelta(minutes=15):
            continue
        value = p.get('value')
        try:
            value = float(value) if value is not None and not isinstance(value, bool) and str(value).strip() else math.nan
        except (ValueError, TypeError):
            continue
        if not math.isfinite(value) or abs(value) >= 999999:
            continue
        if code in {'00300', '00301', '00076', '63675', '63676', '63680'} and value < 0:
            continue
        if UNITS.get(p.get('unit_of_measure')) != PARAMETERS[code][1]:
            continue
        if not sid.startswith('USGS-') or not sid[5:].isdigit():
            continue
        geom = feature.get('geometry') or source.get('geometry') or {}
        coords = geom.get('coordinates') or []
        if geom.get('type') != 'Point' or len(coords) < 2:
            continue
        lon, lat = coords[:2]
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in [lat, lon]) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        qualifiers = p.get('qualifier') or []
        qualifiers = qualifiers if isinstance(qualifiers, list) else [qualifiers]
        if any(str(q).lower() in {'ice', 'dry', 'eqp', 'mnt'} for q in qualifiers):
            continue
        sub = str(m.get('sublocation_identifier') or '').strip()
        siteid = 'us-usgs-' + sid[5:] + ('-' + hashlib.sha256(sub.encode()).hexdigest()[:10] if sub else '')
        if siteid not in groups:
            name = m.get('monitoring_location_name') or sid
            groups[siteid] = {
                'id': siteid, 'name': name + (' · ' + sub if sub else ''), 'river': name, 'country': 'US', 'src': 'usgs', 'source': 'usgs',
                'lat': lat, 'lon': lon, 'app_only': True, 'source_station': sid,
                'source_url': f'https://waterdata.usgs.gov/monitoring-location/{sid}/',
                'attribution': 'U.S. Geological Survey (USGS)', 'license': 'Public Domain (US Government work)',
                'license_url': LICENSE, 'source_api_url': API,
                'water_body_type': INLAND[m['site_type_code']], 'measurement_medium': 'inland_water',
                'state_name': m.get('state_name', ''), 'source_timezone': m.get('time_zone_abbreviation', ''),
                # This is the site's altitude datum, NOT the reference for gage height.
                'site_altitude_datum': m.get('vertical_datum'), 'level_datum': 'local-gage-datum',
                'reference_issue': 'missing-references', 'items': [],
                **({'sampling_horizon': 'usgs:' + sub} if sub else {})}
        label, unit = PARAMETERS[code]
        item = {'label': label, 'value': value, 'unit': unit, 'time': stamp.isoformat(),
                'source_id': siteid, 'source_series': tsid, 'parameter_code': code,
                'source_unit': p.get('unit_of_measure'), 'qualifiers': qualifiers,
                'approval_status': p.get('approval_status'),
                'provisional': str(p.get('approval_status', '')).lower() != 'approved'}
        # A primary instrument wins; otherwise keep the most recent real reading.
        # Distinct sublocations are separate stations, never fused by name/proximity.
        rank = (str(m.get('primary', '')).lower() in ('primary', 'true'), stamp, code == '00010', tsid)
        key = siteid, label
        if key not in candidates or rank > candidates[key][0]:
            candidates[key] = rank, item
    for (siteid, _), (_, item) in candidates.items():
        groups[siteid]['items'].append(item)
    for station in groups.values():
        labels = {i['label'] for i in station['items']}
        station['params'] = {'wt': 'Wassertemperatur' in labels, 'pegel': bool(labels & {'Pegelstand', 'Durchfluss'}),
                             'o2': bool(labels & {'Sauerstoff', 'O₂-Sättigung'}), 'tr': 'Trübung' in labels}
        station['updated'] = max(i['time'] for i in station['items'])
        station['items'].sort(key=lambda i: i['label'])
    return sorted(groups.values(), key=lambda s: s['id'])


def archive(root, stations, now):
    folder = root/'packets/app-usgs/archive'
    for station in stations:
        digest = hashlib.sha256(station['id'].encode()).hexdigest()[:24]
        packets = {}
        for item in station['items']:
            kind = {'Wassertemperatur': 'temperature', 'Pegelstand': 'level'}.get(item['label'], 'quality')
            dest = folder/kind/(digest + '.json')
            old = packets.get(dest) or read(dest)
            if kind == 'quality':
                channel = (old.get('parameters') or {}).get(item['label'], {})
            else:
                channel = old
            points = channel.get('values', []) if channel.get('source_series') == item['source_series'] and channel.get('unit') == item['unit'] else []
            # Keep the actual observation timestamp, not the collection time.
            by_time = {}
            for point in points + [{'t': item['time'], 'v': item['value']}]:
                dt = timestamp(point.get('t'))
                value = point.get('v')
                if dt and now-timedelta(days=30) <= dt <= now+timedelta(minutes=15) and isinstance(value, (int, float)) and math.isfinite(value):
                    bucket = int(dt.timestamp() // (3600 if dt >= now-timedelta(days=7) else 14400))
                    if bucket not in by_time or dt > timestamp(by_time[bucket]['t']):
                        by_time[bucket] = {'t': dt.isoformat(), 'v': value}
            channel = {'unit': item['unit'], 'source_series': item['source_series'],
                       'values': sorted(by_time.values(), key=lambda x: x['t'])}
            packet = {'schema': 1, 'id': station['id'], 'kind': kind, 'app_only': True, 'retention_days': 30, 'fine_days': 7}
            packet.update({'parameters': {**(old.get('parameters') or {}), item['label']: channel}} if kind == 'quality' else channel)
            packets[dest] = packet
        for dest, packet in packets.items():
            write(dest, packet)


def collect(root=ROOT, client=None, now=None):
    now = now or datetime.now(timezone.utc)
    client = client or Client(os.environ.get('USGS_API_KEY', ''))
    cutoff = (now-timedelta(days=3)).isoformat()
    shared = {'filter-lang': 'cql2-text', 'filter': filters()}
    observations = client.features('latest-continuous', {**shared, 'datetime': cutoff + '/..'})
    if not observations:
        raise ValueError('USGS returned no current inland observations; previous app data kept')
    # Combined metadata supplies the series' primary/sublocation flags and the
    # official monitoring-location name, type, country and coordinates.
    metadata = client.features('combined-metadata', {**shared, 'filter': filters() + f' AND "end" >= \'{cutoff}\''})
    metadata_ids = {f.get('id') for f in metadata}
    missing = {f.get('properties', {}).get('time_series_id') for f in observations} - metadata_ids
    if missing:
        # New time series may not have their last-observation bound indexed yet.
        # Fetch only missing IDs; never ingest a station with guessed metadata.
        ordered = sorted(str(x) for x in missing if x)
        for pos in range(0, len(ordered), 100):
            chunk = ordered[pos:pos+100]
            if any(not x.isalnum() for x in chunk):
                raise ValueError('Invalid USGS series ID')
            metadata += client.features('combined-metadata', {'filter-lang': 'cql2-text', 'filter': 'id IN (' + ','.join("'"+x+"'" for x in chunk) + ')'})
    stations = normalize(observations, metadata, now)
    if not stations:
        raise ValueError('No valid USGS app stations; previous data kept')
    source_counts = Counter(PARAMETERS[p['properties']['parameter_code']][0] for p in observations if p.get('properties', {}).get('parameter_code') in PARAMETERS)
    measured_counts = Counter(i['label'] for s in stations for i in s['items'])
    lost = [label for label, n in source_counts.items() if n >= 5 and not measured_counts[label]]
    if lost:
        raise ValueError('USGS measurement channels lost during validation; previous data kept: ' + ', '.join(lost))
    old = read(root/'packets/app-usgs-current.json')
    if len(stations) < .7*len(old.get('stations', [])):
        raise ValueError('USGS station count dropped unexpectedly; refusing partial replacement')
    packet = {'schema': 1, 'app_only': True, 'source': 'USGS OGC API v1',
              'source_url': API, 'fetched_at': now.isoformat(), 'measurement_counts': dict(measured_counts), 'stations': stations}
    archive(root, stations, now)
    write(root/'assets/data/usgs-app-current.json', packet)
    write(root/'packets/app-usgs-current.json', packet)
    print(f'USGS app-only: {len(stations)} inland sites; original units/times retained.', flush=True)
    return packet


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args()
    collect(args.root)
