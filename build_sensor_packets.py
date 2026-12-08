"""Small map payloads and station-specific histories; no network requests."""
import argparse
import hashlib
import json
import math
from datetime import datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from temperature_plausibility import screen as screen_temperatures, timestamp as temperature_timestamp
from collection_control import measurement_health
from station_presentation import present


def read(path):
    return json.loads(path.read_text(encoding='utf8')) if path.exists() else {}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary=path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf8')
    temporary.replace(path)


def numeric(value):
    if value is None or isinstance(value,bool):
        return None
    try:
        parsed=float(str(value).replace(',','.'))
        return parsed if math.isfinite(parsed) else None
    except (TypeError,ValueError):
        return None


def current_temperature_packet(stations, updated, generated_at):
    """First paint: station metadata and measured values, never history."""
    return {'data': {'stations': [{k: v for k, v in station.items() if k != 'history'}
                                  for station in stations]},
            'archive': None, 'updated': updated, 'generated_at': generated_at,
            'initialOnly': True,
            'measurement_status': measurement_health(stations, 'temperature', datetime.now(timezone.utc).timestamp())}


def current_level_packet(levels, generated_at):
    """Keep native gauge units/references; defer the week-long histories."""
    return {**{k: v for k, v in levels.items()
               if k in ('schema', 'fetched_at', 'source_url')},
            'stations': [{k: v for k, v in station.items() if k != 'history'}
                         for station in levels.get('stations', [])],
            'generated_at': generated_at, 'initialOnly': True,
            'measurement_status': measurement_health(
                [s for s in levels.get('stations', []) if not s.get('catalogue_only')],
                'level', datetime.now(timezone.utc).timestamp())}


def retain(points, now):
    """Keep real observation times: 30 days hourly, remainder of year every 4h."""
    buckets={}
    for point in points:
        try:
            dt=datetime.fromisoformat(str(point['t']).replace('Z','+00:00'))
            if dt.tzinfo is None:
                dt=dt.replace(tzinfo=ZoneInfo('Europe/Berlin'))
            stamp=dt.timestamp()
            value=float(str(point['v']).replace(',','.'))
        except (KeyError,TypeError,ValueError):
            continue
        if not math.isfinite(value) or not now-366*86400<=stamp<=now+900:
            continue
        interval=3600 if stamp>=now-30*86400 else 14400
        bucket=(interval,int(stamp//interval))
        if bucket not in buckets or stamp>buckets[bucket][0]:
            buckets[bucket]=(stamp,{**point,'t':dt.isoformat(),'v':value})
    return [p for _,p in sorted(buckets.values(),key=lambda pair:pair[0])]


def app_packet(quality, temperatures, levels, generated_at, stamp_of):
    """One current-only app feed, including off-map waters. No catalogue guesses."""
    rows={}
    try:asof=datetime.fromisoformat(str(generated_at).replace('Z','+00:00')).timestamp()
    except (ValueError,TypeError):asof=None
    cutoff=asof-8*86400 if asof else 0
    until=asof+900 if asof else float('inf')
    metadata=('id','name','river','lat','lon','country','src','source','source_url',
              'license','license_url','provider_terms_url','reuse_basis','attribution','source_station','measure_id','water_body_type',
              'source_waterbody','source_timezone','level_series_id','level_reference',
              'measurement_medium','station_class','level_datum','code_systeme_alti_serie','refs',
              'statistics','references','reference_source','reference_source_url','reference_derived','reference_issue',
              'thresholds','characteristics','history_baseline','params','sampling_height','sampling_reference',
              'source_api_url','source_link_kind','external_measurements','marine_temperature_depth_m','marine_temperature_depth_class')
    for group,kind in ((quality,'quality'),(temperatures,'temperature'),(levels,'level')):
        for s in group:
            s=present(s)
            key=str(s.get('id') or '')
            lat,lon=numeric(s.get('lat')),numeric(s.get('lon'))
            if not key or s.get('periodic') or s.get('catalogue_only') or lat is None or lon is None:continue
            items=[dict(i) for i in s.get('items',[]) if not i.get('periodic') and i.get('label')
                   and (kind!='quality' or ('wassertemperatur' not in i['label'].lower()
                       and not (i['label']=='Pegelstand' and s.get('src')=='fr-hubeau-wide')))]
            if kind=='level' and s.get('current'):
                items=[i for i in items if i['label']!='Pegelstand']
                cp=s['current']
                level_item=next((i for i in s.get('items',[]) if i.get('label')=='Pegelstand'),{})
                items.append({**level_item,'label':'Pegelstand','unit':s.get('unit') or 'cm','value':cp.get('v',cp.get('value')),
                              'time':cp.get('t'), 'provisional':level_item.get('provisional',s.get('src') in ('fr-hubeau-wide','bafu','it-bolzano-wide'))})
            items=[i for i in items if numeric(i.get('value')) is not None and cutoff<stamp_of(i.get('time'))<=until
                   and not (i['label']=='Pegelstand' and numeric(i['value'])==-777)]
            if not items:continue
            result=rows.setdefault(key,{'items':{}})
            result.update({k:s[k] for k in metadata if s.get(k) is not None and s[k]!=''})
            result.update(lat=lat,lon=lon)
            for i in items:
                old=result['items'].get(i['label'])
                if not old or stamp_of(i['time'])>=stamp_of(old['time']):
                    result['items'][i['label']]={**i,'value':numeric(i['value'])}
    return {'schema':1,'generated_at':generated_at,
            'stations':[{**s,'items':list(s['items'].values())} for s in rows.values()]}


def build(root, output):
    water=read(root/'wasserwerte.json')
    extra=read(root/'temperatur_zusatz.json')
    niz=read(root/'niz_temperature.json')
    # Brandenburg publishes current Havel/Spree readings in 31-day charts;
    # its downloadable hourly CSV can lag behind. The updater stores only the
    # explicitly printed latest value, never a value inferred from the graph.
    brandenburg_snapshot=read(root/'assets/data/lfu-brandenburg-current.json')
    # The UK collector publishes its own source file. It must be part of the
    # canonical packet BEFORE first paint, not only a later browser-side merge.
    uk_temperature=read(root/'assets/data/uk-river-temperatures.json')
    uk_levels=read(root/'assets/data/uk-river-sensors.json')
    marine_extra=read(root/'assets/data/expanded-marine-current.json')
    open_water=read(root/'assets/data/open-water-stations-current.json')
    spanish_water=read(root/'assets/data/spanish-water-current.json')
    open_rows=open_water.get('stations',[])+spanish_water.get('stations',[])
    gb_curated={s.get('id') for s in uk_temperature.get('stations',[])}
    # Die Nachbarnetze holen eigene Laeufe (Messwerte AT/CH/NL). Ohne sie
    # fehlen dem Paket die Stationen von Land Tirol, Vorarlberg, BAFU und
    # Rijkswaterstaat, und jede Karte muesste sie im Browser nachladen.
    europe=read(root/'europe-temperature.json') or read(root/'assets/data/europe-temperature.json')
    nl_waters=read(root/'assets/data/nl-gewaesser.json').get('waters',{})
    archive=read(root/'wassertemperatur_verlauf.json')
    levels=read(root/'pegelkarte.json') or read(root/'assets/data/water-levels.json')
    europe_levels=read(root/'europe-level.json') or read(root/'assets/data/europe-level.json')
    river_additions=read(root/'assets/data/river-sensor-additions.json')
    # Mur (ARSO) und Donau unterhalb Oesterreichs (DHMZ, RHMZ, AFDJ, APPD):
    # tools/fetch_extra_sensors.py bzw. fetch_extra_sensors.py im Sensordaten-Repository.
    extra_sensors=read(root/'assets/data/extra-sensors.json')
    now=datetime.now(timezone.utc).timestamp()
    def recent(points):
        # Last real observation in each UTC six-hour bucket; never average
        # or relabel readings. Keep an extra day for the seven-day viewport.
        buckets={}
        for p in points:
            try:
                dt=datetime.fromisoformat(str(p['t']).replace('Z','+00:00'))
                if dt.tzinfo is None: dt=dt.replace(tzinfo=ZoneInfo('Europe/Berlin'))
                stamp=dt.timestamp()
                if not now-8*86400<=stamp<=now: continue
                bucket=int(stamp//21600)
                if bucket not in buckets or stamp>buckets[bucket][0]:
                    buckets[bucket]=(stamp,p)
            except (KeyError,TypeError,ValueError):
                continue
        return [p for _,p in sorted(buckets.values())]
    def stamp_of(value):
        try:
            dt=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        except (TypeError,ValueError):
            try:
                dt=datetime.strptime(str(value), '%d.%m.%Y %H:%M').replace(tzinfo=ZoneInfo('Europe/Berlin'))
            except (TypeError,ValueError):
                return 0.0
        if dt.tzinfo is None: dt=dt.replace(tzinfo=ZoneInfo('Europe/Berlin'))
        return dt.timestamp()
    def merge_temperature_rows(known, incoming):
        # Separate snapshots are produced at different times. A failed OCR/NIZ
        # refresh must not overwrite the newer measurement from the main feed.
        by_label={i.get('label'):i for i in known.get('items',[])}
        for item in incoming.get('items',[]):
            old=by_label.get(item.get('label'))
            valid=numeric(item.get('value'))
            if item.get('label')=='Wassertemperatur' and valid is not None and not -2<=valid<=40:
                valid=None
            if old is None or valid is not None and (numeric(old.get('value')) is None or stamp_of(item.get('time'))>=stamp_of(old.get('time'))):
                by_label[item.get('label')]=item
        history={}
        for source in (known,incoming):
            for label,points in (source.get('history') or {}).items():
                history.setdefault(label,{}).update({str(p['t']):p for p in points if isinstance(p,dict) and p.get('t')})
        # Preserve the provenance of the selected temperature, not the last
        # loaded (possibly stale) snapshot's source URL.
        selected=by_label.get('Wassertemperatur')
        provenance=known if selected is not None and any(selected is i for i in known.get('items',[])) else incoming
        metadata={**known,**incoming}
        for key in ('source_url','data_source_url','data_note','attribution','src'):
            if key in provenance: metadata[key]=provenance[key]
        return {**metadata,'items':list(by_label.values()),
                'history':{k:sorted(v.values(),key=lambda p:stamp_of(p['t'])) for k,v in history.items()}}
    rows={}
    for snapshot in (extra,water,niz,brandenburg_snapshot,uk_temperature):
        for station in snapshot.get('stations',[]):
            key=str(station.get('id') or '')
            if key: rows[key]=merge_temperature_rows(rows[key],station) if key in rows else station

    def rws_series_key(station):
        if station.get('src') != 'rijkswaterstaat' or not station.get('source_station'):
            return None
        return (str(station['source_station']).casefold(),
                str(station.get('sampling_height') or ''),
                str(station.get('sampling_reference') or ''))

    def level_timestamp(station):
        current=station.get('current') or {}
        # Some feeds leave a plausible timestamp beside a null/no-data value.
        # It must not outrank an older but real measurement from another source.
        if numeric(current.get('v',current.get('value'))) is None:
            return 0.0
        return stamp_of(current.get('t'))

    def merge_level(old, new):
        """Keep the newest real reading, and union history by timestamp/value."""
        old_time,new_time=level_timestamp(old),level_timestamp(new)
        winner={**old,**new} if new_time>=old_time else {**new,**old}
        winner['current']=(new.get('current') if new_time>=old_time else old.get('current')) or {}
        points=[]
        for station in (old,new):
            history=station.get('history') or []
            if isinstance(history,dict):
                history=history.get('Pegelstand') or []
            if isinstance(history,list):
                points.extend(history)
            current=station.get('current') or {}
            if current.get('t') is not None:
                points.append(current)
        by_key={}
        for point in points:
            if not isinstance(point,dict) or point.get('t') is None:
                continue
            value=numeric(point.get('v',point.get('value')))
            if value is None:
                continue
            key=(str(point['t']),value)
            by_key[key]={'t':point['t'],'v':value}
        winner['history']=sorted(by_key.values(),key=lambda p:stamp_of(p['t']))
        return winner

    # Build the first-paint level packet from both the local WSV snapshot and
    # the published European snapshot. Previously the browser merged Europe
    # only after load, so Austria (including most Mur/Drau gauges) was absent
    # from the static packet.
    level_rows={str(s.get('id')):s for s in levels.get('stations',[])
                if s.get('id') and numeric((s.get('current') or {}).get('v',(s.get('current') or {}).get('value')))!=-777}
    curated_fr={(s.get('code_station'),s.get('code_systeme_alti_serie')):s
                for s in river_additions.get('level_stations',[]) if s.get('src')=='fr-hubeau' and s.get('code_station')
                and s.get('code_systeme_alti_serie') is not None}
    open_levels=[]
    for s in open_rows:
        if not any(i.get('label')=='Pegelstand' for i in s.get('items',[])):continue
        known=curated_fr.get((s.get('code_station'),s.get('code_systeme_alti_serie')))
        if known:
            # Update the same instrument/datum without losing its reference
            # levels. Another gauge or datum remains a distinct measurement.
            open_levels.append({**s,**known,'items':s['items'],'history':s['history']})
        else:open_levels.append(s)
    for source in (europe_levels.get('stations',[]),river_additions.get('level_stations',[]),extra_sensors.get('level_stations',[]),uk_levels.get('stations',[]),open_levels):
        for raw in source:
            station=dict(raw)
            if not station.get('id'):
                continue
            item=next((i for i in station.get('items',[]) if i.get('label')=='Pegelstand'),None)
            current=station.get('current') or {}
            if item:
                current={'v':numeric(item.get('value')),'t':item.get('time')}
                station['unit']=item.get('unit') or station.get('unit')
            else:
                current={'v':numeric(current.get('v',current.get('value'))),'t':current.get('t')}
            if current['v'] is None or not current.get('t'):
                continue
            # Tirol's -777 is a documented missing-value sentinel, not a level.
            if current['v']==-777:
                continue
            source_id=station.get('src') or station.get('source')
            station['source']=station.get('source') or source_id
            station['current']=current
            history=station.get('history') or []
            if isinstance(history,dict):
                history=history.get('Pegelstand') or []
            station['history']=history if isinstance(history,list) else []
            key=str(station['id'])
            level_rows[key]=merge_level(level_rows[key],station) if key in level_rows else station
    # The Spanish MITECO catalogue describes the measurement sites, not the
    # measurements. Keep these clickable but separate from actual readings.
    spanish_catalogue=read(root/'assets/data/spanish-river-stations.json')
    for row in spanish_catalogue.get('stations', []):
        if row.get('id') and row.get('catalogue_only') is True:
            level_rows.setdefault(str(row['id']), {
                **row, 'current': {}, 'history': [],
                'attribution': spanish_catalogue.get('attribution'),
                'license': spanish_catalogue.get('license'),
            })
    level_updates=[value for value in (levels.get('fetched_at'),europe_levels.get('updated'),river_additions.get('updated'),extra_sensors.get('updated'),uk_levels.get('updated'),open_water.get('updated'),spanish_water.get('updated')) if value]
    newest_level_update=max(level_updates,key=stamp_of) if level_updates else levels.get('fetched_at')
    levels={**levels,'fetched_at':newest_level_update,'stations':[present(s) for s in level_rows.values()]}

    # Dieselbe RWS-Messreihe kann in Live- und Auslandssnapshot unter leicht
    # verschiedenen IDs stehen. Ueber Stationscode und Messhorizont zusammen-
    # fuehren, sonst entstehen Duplikate statt dass der frischere Wert gewinnt.
    rws_keys={rws_series_key(station): key for key,station in rows.items() if rws_series_key(station)}
    # Dieselbe Station kann in beiden Laeufen stehen; die Laeufe starten zu
    # verschiedenen Minuten. Es gewinnt der juengere Messwert, nicht die
    # zuletzt gelesene Datei.
    for station in (europe.get('stations',[])+extra_sensors.get('temperature_stations',[])
                    +river_additions.get('temperature_stations',[])+marine_extra.get('stations',[])):
        station=dict(station)
        if station.get('country')=='NL' and not station.get('river'):
            station['river']=nl_waters.get(station.get('name',''), '')
            # Die Karte zeichnet Bovenrijn als niederlaendischen Rheinabschnitt.
            if station['river']=='Bovenrijn':
                station['river']='Rhein'
        key=str(station.get('id') or '')
        if not key: continue
        series_key=rws_series_key(station)
        key=rws_keys.get(series_key,key)
        known=rows.get(key)
        if known is None:
            rows[key]=station
            if series_key:
                rws_keys[series_key]=key
            continue
        by_label={i.get('label'):i for i in (known.get('items') or [])}
        for item in (station.get('items') or []):
            old=by_label.get(item.get('label'))
            if old is None or stamp_of(item.get('time'))>stamp_of(old.get('time')):
                by_label[item.get('label')]=item
        history=dict(known.get('history') or {})
        for label,points in (station.get('history') or {}).items():
            if not history.get(label): history[label]=points
        rows[key]={**known,'river':known.get('river') or station.get('river'),
                   'items':list(by_label.values()),'history':history}
    for station in open_rows:
        key=station['id']
        if key in gb_curated:
            # Keep curated UK reach identity, without discarding a newer
            # observation from that exact measurement series.
            old=rows.get(key)
            if old and old.get('measure_id')==station.get('measure_id'):
                rows[key]=merge_temperature_rows(old,{**station,'river':old.get('river'),
                    'river_assignment':old.get('river_assignment')})
            elif old:
                # Oxygen/turbidity are separate instruments, not competing
                # temperature series. Keep the curated thermometer but add
                # those exact ancillary channels from its agency station.
                addition={**station,'river':old.get('river'),'measure_id':old.get('measure_id'),
                    'items':[i for i in station.get('items',[]) if i.get('label')!='Wassertemperatur'],
                    'history':{k:v for k,v in station.get('history',{}).items() if k!='Wassertemperatur'}}
                rows[key]=merge_temperature_rows(old,addition)
            continue
        if key in rows:
            rows[key]=merge_temperature_rows(rows[key],station)
        else:
            rows[key]=station
    temperatures=[]
    for row in rows.values():
        row=present(row)
        items=[i for i in row.get('items',[]) if 'wassertemperatur' in i.get('label','').lower()]
        history={k:recent(v) for k,v in row.get('history',{}).items() if 'wassertemperatur' in k.lower()}
        if not items and (row.get('params') or {}).get('wt'):
            # A known thermometer is not a current reading. Keep the station
            # visible/clickable even during an outage (e.g. Saale/Hof), without
            # colouring any reach or stamping a fabricated value with 'now'.
            items=[{'label':'Wassertemperatur','value':None,'unit':'°C','time':None,'quality':'unavailable'}]
        if items or history:
            temperatures.append({**{k:v for k,v in row.items() if k not in ('items','history')},'items':items,'history':history})
    rejected_intervals=screen_temperatures(temperatures,archive)
    def accepted(station_id, point):
        intervals=rejected_intervals.get(str(station_id),[])
        stamp=temperature_timestamp(point.get('t'))
        return stamp is None or not any(start<=stamp<=end for start,end in intervals)
    short_archive={**archive,'stations':[{**s,'values':[p for p in recent(s.get('values',[])) if accepted(s.get('id'),p)]}
                                          for s in archive.get('stations',[])]}
    update_candidates=[(stamp_of(value),value) for value in
        (water.get('updated'),niz.get('updated'),brandenburg_snapshot.get('updated'),europe.get('updated'),
         europe_levels.get('updated'),river_additions.get('updated'),extra_sensors.get('updated'),
         uk_temperature.get('updated'),marine_extra.get('updated'),open_water.get('updated')) if value]
    latest_update=max(update_candidates,default=(0,water.get('updated')),key=lambda item:item[0])[1]
    # The river geometry, not a second hard-coded name list, decides which
    # readings can colour a line. Keep every thermometer in the packet so the
    # optional station layer and nearby-station search do not silently lose
    # real stations on tributaries, canals or newly added rivers.
    write(output/'temperature-map.json',{'data':{'stations':temperatures},'archive':short_archive,'updated':latest_update})
    generated_at=datetime.now(timezone.utc).isoformat()
    write(output/'temperature-map-current.json',current_temperature_packet(temperatures,latest_update,generated_at))
    def compact_time(value):
        try:
            dt=datetime.fromisoformat(str(value).replace('Z','+00:00'))
            return int(dt.timestamp()*1000) if dt.tzinfo else value
        except ValueError:
            return value
    write(output/'level-map.json',{**{k:v for k,v in levels.items() if k in ('schema','fetched_at','source_url')},'packed_history':True,'stations':[{**s,'history':[[compact_time(p['t']),p['v']] for p in recent(s.get('history',[]))]} for s in levels.get('stations',[])]})
    write(output/'level-map-current.json',current_level_packet(levels,generated_at))
    write(output/'app-water-current.json',app_packet(rows.values(),temperatures,levels['stations'],generated_at,stamp_of))
    # Publication, collection and measurement clocks are deliberately separate.
    collection=read(root/'collection-status.json')
    write(output/'data-health.json',{'schema':1,'generated_at':generated_at,'collection':collection,
        'temperature':measurement_health(temperatures,'temperature',now),
        'level':measurement_health([s for s in levels.get('stations',[]) if not s.get('catalogue_only')],'level',now)})
    # Monatsverlauf der Pegel getrennt ablegen: die Wochenkarte bleibt klein,
    # die 30-Tage-Ansicht laedt diese Datei nur bei Bedarf.
    write(output/'level-history.json',{'fetched_at':levels.get('fetched_at'),'packed_history':True,
        'stations':[{'id':s['id'],'history':[[compact_time(p['t']),p['v']] for p in s.get('history',[])]}
                    for s in levels.get('stations',[]) if s.get('history')]})
    # Stable opaque filenames avoid source IDs becoming filesystem paths.
    index=[]
    archive_by_id={str(s['id']):s.get('values',[]) for s in archive.get('stations',[])}
    for kind,stations in [('temperature',temperatures),('level',levels.get('stations',[]))]:
        for station in stations:
            if station.get('catalogue_only'):
                continue
            key=hashlib.sha256(str(station['id']).encode()).hexdigest()[:24]
            route=f'{kind}/{key}.json'
            write(output/route,station)
            history_path=f'archive/{kind}/{key}.json'
            previous=read(output/history_path)
            channel='Wassertemperatur' if kind=='temperature' else 'Pegelstand'
            source_series=next((str(i['source_series']) for i in station.get('items',[])
                                if i.get('label')==channel and i.get('source_series')),None)
            points=list(previous.get('values',[])) if not source_series or previous.get('source_series')==source_series else []
            if kind=='temperature':
                points=[p for p in points if accepted(station['id'],p)]
                points += [p for p in archive_by_id.get(str(station['id']),[]) if accepted(station['id'],p)]
                # The map history is intentionally reduced to six-hour points.
                # The station archive must retain the original hourly history,
                # otherwise the app loses fine day/week curves at publication.
                original=rows.get(str(station['id']),{})
                original_series=next((str(i['source_series']) for i in original.get('items',[])
                                      if i.get('label')==channel and i.get('source_series')),None)
                if original_series==source_series:
                    raw_history=original.get('history') or {}
                    if isinstance(raw_history,dict):
                        points += [p for p in raw_history.get(channel,[]) if accepted(station['id'],p)]
                for values in station.get('history',{}).values():points+=values
                points += [{'t':i.get('time'),'v':i.get('value')} for i in station.get('items',[])]
            else:
                points+=station.get('history',[])
                points.append(station.get('current') or {})
            write(output/history_path,{'id':station['id'],'kind':kind,**({'source_series':source_series} if source_series else {}),'retention_days':366,'fine_days':30,'values':retain(points,datetime.now(timezone.utc).timestamp())})
            index.append({'id':station['id'],'kind':kind,'river':station.get('river'),'path':route,'archive':history_path})
    # Ancillary channels use the same station-specific, lazy archive contract.
    # Do not silently drop oxygen/turbidity histories from international sites.
    for station in rows.values():
        if station.get('periodic') or station.get('catalogue_only') or station.get('latest_only'):continue
        channels={}
        key=hashlib.sha256(str(station['id']).encode()).hexdigest()[:24]
        history_path=f'archive/quality/{key}.json'
        previous=read(output/history_path).get('parameters',{})
        for item in station.get('items',[]):
            label=item.get('label')
            if not label or label in ('Wassertemperatur','Pegelstand') or item.get('latest_only') or item.get('periodic'):continue
            old=previous.get(label,{})
            same=old.get('unit')==item.get('unit') and old.get('source_series')==item.get('source_series')
            points=list(old.get('values',[])) if same else []
            hist=station.get('history') or {}
            if isinstance(hist,dict):points+=hist.get(label,[])
            points.append({'t':item.get('time'),'v':item.get('value')})
            retained=retain(points,datetime.now(timezone.utc).timestamp())
            if retained:channels[label]={'unit':item.get('unit'),'source_series':item.get('source_series'),'values':retained}
        if channels:write(output/history_path,{'id':station['id'],'kind':'quality','retention_days':366,'fine_days':30,'parameters':channels})
    write(output/'index.json',{'schema':1,'stations':index})


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--output',type=Path,default=None)
    args=parser.parse_args()
    build(args.root,args.output or args.root/'assets/data/packets')
