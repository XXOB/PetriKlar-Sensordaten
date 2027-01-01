"""Broad current surface-water catalogues; retain measurement type, clock and source.

This adapter never assigns a geographically nearby sensor to a different water
body. A mapped river is only a rendering concern, not a station filter.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from time import sleep
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
import argparse
import json
import math
import re

IMGW = 'https://danepubliczne.imgw.pl/api/data/hydro'
IMGW_TERMS = 'https://danepubliczne.imgw.pl/regulations'
SPW = 'https://hydrometrie.wallonie.be/services/KiWIS/KiWIS'
SPW_TERMS = 'https://hydrometrie.wallonie.be/mentions-legales.html'
REUSE_BASIS = 'https://eur-lex.europa.eu/eli/reg_impl/2023/138/oj'
# This is PetriKlar's documented statutory reuse basis, not a claim that the
# operators have granted a bespoke permission or labelled the feed CC-BY.
REUSE_LABEL = 'EU 2023/138, Anhang 2 – gesetzliche Weiterverwendung'
SPW_FIELDS = 'station_id,station_no,station_name,station_latitude,station_longitude,river_name,custom_attributes'
SPW_ATTRIBUTES = 'STA_PUBINT,TYPE_STATION,PAYS,GAUGE_DATUM,station_gauge_datum_unit,station_gauge_datum_postfix'
SPW_SERIES_FIELDS = 'station_no,station_id,ts_id,ts_name,ts_unitsymbol,parametertype_name'
SPW_CHANNELS = {
    '05-Hauteur.Complet': ('Pegelstand', 'm', 0),
    '05-Hauteur absolue.Complet': ('Pegelstand', 'm', 1),
    '05-Debit.Complet': ('Durchfluss', 'm³/s', 0),
    '05-Debit ultrason.Complet': ('Durchfluss', 'm³/s', 1),
    '05-Temperature.Complet': ('Wassertemperatur', '°C', 0),
}
CH_LIVE = 'https://api.existenz.ch/apiv1/hydro/latest'
CH_META = 'https://api.existenz.ch/apiv1/hydro/locations'
CH_LICENCE = 'https://www.bafu.admin.ch/de/aktuelle-hydrologische-daten-beziehen'
BOLZANO = 'https://api-weather.services.siag.it/api/v2/station?categoryId=2&format=json&lang=it'
HUB = 'https://hubeau.eaufrance.fr/api/v2/hydrometrie/'
HUB_H = HUB+'observations_tr?grandeur_hydro=H&size=5000&sort=desc'
HUB_SITES = HUB+'referentiel/sites?size=5000'
EA_STATIONS = 'https://environment.data.gov.uk/hydrology/id/stations.json?observedProperty=temperature&status.label=Active&_limit=10000'
EA_LATEST = 'https://environment.data.gov.uk/hydrology/data/readings.json?observedProperty=temperature&latest=&_limit=10000'
EA_QUALITY = 'https://environment.data.gov.uk/hydrology/data/readings.json?observedProperty={parameter}&latest=&_limit=10000'
OGL = 'https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/'
TEMP, LEVEL, FLOW = 'Wassertemperatur', 'Pegelstand', 'Durchfluss'


def fetch(url):
    with urlopen(Request(url, headers={'User-Agent':'PetriKlar/1.0 (+https://www.petriklar.com)',
                                       'Accept':'application/json'}),timeout=25) as response:
        body=response.read(12_000_001)
    if len(body)>12_000_000: raise ValueError('Measurement response too large')
    return json.loads(body)


def number(v):
    if v is None or isinstance(v,bool):return None
    try: n=float(str(v).replace(',','.'))
    except (TypeError,ValueError):return None
    return n if math.isfinite(n) else None


def observed(value,zone=None):
    try:
        if isinstance(value,(int,float)):return datetime.fromtimestamp(value,timezone.utc)
        n=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        if n.tzinfo is None:
            if zone is None:return None
            n=n.replace(tzinfo=zone)
        return n.astimezone(timezone.utc)
    except (ValueError,TypeError,OverflowError,OSError):return None


def item(label,unit,raw,when,now,zone=None,provisional=True):
    n,t=number(raw),observed(when,zone)
    if n is None or t is None or not now-timedelta(days=8)<=t<=now+timedelta(minutes=10):return None
    if label==TEMP and not -2<=n<=40 or label==FLOW and n<0 or label==LEVEL and n in (-99999,-9999,-999,-777):return None
    return {'label':label,'unit':unit,'value':n,'time':t.isoformat(),'provisional':provisional}


def row(ident,name,water,lat,lon,country,source,url,credit,license_name,license_url,items,**extra):
    a,b=number(lat),number(lon); items=[i for i in items if i]
    if not items or a is None or b is None or not 34<a<72 or not -15<b<33:return None
    return {'id':ident,'name':name,'river':water,'lat':a,'lon':b,'country':country,'src':source,
            'source_url':url,'license':license_name,'license_url':license_url,'attribution':credit,
            'items':items,'history':{},**extra}


def bolzano(payload,now):
    stations=[]
    for s in payload['rows']:
        sid=str(s.get('id') or '')
        match=re.match(r'^(.+?)\s+(?:A|-)\s+.+$',str(s.get('name') or ''),re.I)
        if not sid.isdigit() or not match:continue
        water=match.group(1).title()
        if water in ('Drava','Drau'):water='Drau'
        if water=='Adige':continue  # already maintained, including its own histories
        codes={x.get('code') for x in s.get('measurements',[])}
        charts={m.get('code'):m.get('imageUrl') for m in s.get('measurements',[])}
        measures=[]
        for code,label,unit,field in [('W',LEVEL,'cm','w'),('WT',TEMP,'°C','wt'),('Q',FLOW,'m³/s','q')]:
            if code not in codes:continue
            measured=item(label,unit,s.get(field),s.get('lastUpdated'),now,ZoneInfo('Europe/Rome'))
            if measured:
                measured['chart_url']=charts.get(code)
                measures.append(measured)
        chart=charts.get('WT') or charts.get('W') or charts.get('Q') or BOLZANO
        v=row('it-bolzano-wide-'+sid,s['name'].title(),water,s.get('latitude'),s.get('longitude'),'IT','it-bolzano-wide',chart,
              'Provincia autonoma di Bolzano – Agenzia per la protezione civile','CC0-1.0',
              'https://creativecommons.org/publicdomain/zero/1.0/',measures,source_station=sid,source_api_url=BOLZANO,
              source_link_kind='chart',external_measurements=[{'label':'Schwebstoff','chart_url':charts['SSTF']}] if charts.get('SSTF') else [])
        if v:stations.append(v)
    return stations


def swiss(payload,metadata,now):
    if not payload.get('source','').startswith('Swiss Federal Office for the Environment') or not metadata.get('license'):return []
    items={}
    parameter={'temperature':(TEMP,'°C',1),'height':(LEVEL,'m',1),'flow':(FLOW,'m³/s',1),'flow_ls':(FLOW,'m³/s',.001),
               'acidity':('pH-Wert','',1)}
    # Keep ancillary channels with a documented unit. Discharge in l/s is
    # converted to the app's m³/s; never mix height_abs and level datum.
    for m in payload['payload']:
        sid=str(m.get('loc') or ''); par=m.get('par'); n=number(m.get('val'))
        if not sid.isdigit() or n is None or par not in parameter:continue
        name,unit,factor=parameter[par]; i=item(name,unit,n*factor,m.get('timestamp'),now)
        pool=items.setdefault(sid,{})
        if i and (name not in pool or i['time']>pool[name]['time']):pool[name]=i
    stations=[]
    for sid,by_label in items.items():
        m=metadata.get('payload',{}).get(sid,{}).get('details',{})
        water=m.get('water-body-name') or ''
        if not water:continue
        v=row('bafu-'+sid,m.get('name') or sid,water,m.get('lat'),m.get('lon'),'CH','bafu',
            'https://www.hydrodaten.admin.ch/de/'+sid+'.html','Bundesamt für Umwelt BAFU, Abteilung Hydrologie · via Existenz.ch',
            'BAFU Open-Use',CH_LICENCE,list(by_label.values()),level_datum='LN02',
            water_body_type=m.get('water-body-type'),source_station=sid)
        if v:stations.append(v)
    return stations


def france(payload,sites,now):
    metadata={s.get('code_site'):s for s in (sites or {}).get('data',[])}
    picks={}
    for s in payload['data']:
        site,gauge,datum=s.get('code_site'),s.get('code_station'),s.get('code_systeme_alti_serie')
        n=number(s.get('resultat_obs'))
        if not site or not gauge or s.get('grandeur_hydro')!='H' or s.get('code_methode_obs') not in (0,'0') or n is None or n==-777:continue
        if re.search(r'incorrect|invalid',str(s.get('libelle_qualification_obs') or ''),re.I):continue
        # H is mm. Preserve the gauge code and vertical datum; never combine two
        # instruments in one time series just because they share a site.
        i=item(LEVEL,'cm',n/10,s.get('date_obs'),now)
        if not i or abs(n)>200000:continue
        picks.setdefault((site,gauge,datum),[]).append((s,i))
    winner={}
    for (site,gauge,datum),obs in picks.items():
        s,i=max(obs,key=lambda x:x[1]['time'])
        best=winner.get(site)
        if best and best['items'][0]['time']>=i['time']:continue
        meta=metadata.get(site,{})
        name=meta.get('libelle_site') or 'HydroPortail '+gauge
        water=meta.get('libelle_cours_eau') or ''
        if water=='La Meuse':water='Maas'
        elif water in ('La Moselle','La Seine','Le Rhône','La Loire','La Dordogne','La Garonne','La Saône','La Marne','La Lahn'):
            water=water.split(' ',1)[1]
        v=row('fr-hubeau-wide-'+gauge,name,water,s.get('latitude'),s.get('longitude'),'FR','fr-hubeau-wide',
              HUB+'observations_tr?'+urlencode({'code_entite':gauge,'grandeur_hydro':'H','size':1,'sort':'desc'}),
              "Hub’Eau / SCHAPI – HydroPortail",'Licence Ouverte 2.0','https://www.etalab.gouv.fr/licence-ouverte-open-licence/',[i],
              code_site=site,code_station=gauge,code_systeme_alti_serie=datum)
        if v:
            v['history'][LEVEL]=[{'t':p['time'],'v':p['value']} for _,p in obs]
            winner[site]=v
    return list(winner.values())


def england(stations,latest,now):
    from fetch_uk_river_temperatures import station_code_from_measure
    meta={str(s.get('notation') or s.get('stationGuid')):s for s in stations.get('items',[])}
    picks={}
    measures={m.get('@id'):sid for sid,s in meta.items() for m in s.get('measures',[])}
    for m in latest.get('items',[]):
        measure=m.get('measure'); mid=measure.get('@id') if isinstance(measure,dict) else measure
        sid=measures.get(mid) or station_code_from_measure(mid)
        s=meta.get(sid)
        if not s:continue
        # Hydrology temperature series (not the flood API air-temperature series).
        label=str(s.get('label') or '')
        if not label or re.search(r'outfall|wastewater|effluent|sewage|borehole|groundwater|rain',label,re.I):continue
        if any(str(x.get('label','')).lower()=='closed' for x in s.get('status',[]) if isinstance(x,dict)):continue
        tail=str(mid).rsplit('/',1)[-1]
        channel=next(((label,unit) for suffix,label,unit in [
            ('-do-i-subdaily-mgL','Sauerstoff','mg/l'),('-do-i-subdaily-pct','O₂-Sättigung','%'),
            ('-turb-i-subdaily-ntu','Trübung','NTU'),('-ph-i-subdaily-pH','pH-Wert',''),
            ('-cond-i-subdaily-uS','Leitfähigkeit','µS/cm')] if tail.endswith(suffix)),None)
        if channel is None:
            if not station_code_from_measure(mid):continue
            channel=(TEMP,'°C')
        v=item(*channel,m.get('value'),m.get('dateTime'),now,timezone.utc)
        if not v or str(m.get('quality') or '').lower() in ('suspect','rejected','invalid'):continue
        if channel[0] in ('Sauerstoff','O₂-Sättigung','Trübung') and v['value']<0:continue
        v['source_series']=mid
        old=picks.get(sid)
        if old is not None:
            previous=next((x for x in old['items'] if x['label']==v['label']),None)
            if previous and previous['time']>=v['time']:continue
        z=row('ea-water-temp-'+sid,label,s.get('riverName') or '',s.get('lat'),s.get('long'),'GB','environment-agency',
              'https://environment.data.gov.uk/hydrology/id/stations/'+sid,'Environment Agency Hydrology Data API','OGL-3.0',OGL,[v],
              source_station=sid,measure_id=mid if channel[0]==TEMP else (old or {}).get('measure_id'),river_assignment='agency-catalogue')
        if z:
            if old:z['items']=[x for x in old['items'] if x['label']!=v['label']]+[v]
            picks[sid]=z
    return list(picks.values())


def poland(payload,now):
    """Public IMGW observations; preserve UTC clocks and native gauge centimetres."""
    credit='Źródłem pochodzenia danych jest Instytut Meteorologii i Gospodarki Wodnej – Państwowy Instytut Badawczy. Dane Instytutu Meteorologii i Gospodarki Wodnej – Państwowego Instytutu Badawczego zostały przetworzone.'
    stations=[]
    for s in payload:
        sid=str(s.get('id_stacji') or '')
        if not sid.isdigit() or not s.get('rzeka'):continue
        measures=[item(label,unit,s.get(key),s.get(date),now,timezone.utc)
                  for key,date,label,unit in [('stan_wody','stan_wody_data_pomiaru',LEVEL,'cm'),
                  ('przeplyw','przeplyw_data',FLOW,'m³/s'),('temperatura_wody','temperatura_wody_data_pomiaru',TEMP,'°C')]]
        water={'Odra':'Oder','Wisła':'Weichsel','Warta':'Warta'}.get(s['rzeka'],s['rzeka'])
        v=row('pl-imgw-'+sid,s.get('stacja') or sid,water,s.get('lat'),s.get('lon'),'PL','imgw-pib',
              IMGW+'/id/'+sid,credit,REUSE_LABEL,REUSE_BASIS,measures,source_station=sid,
              provider_terms_url=IMGW_TERMS,reuse_basis='EU-2023-138-annex-2-environment',
              source_timezone='UTC',source_waterbody=s['rzeka'],river_assignment='agency-catalogue',
              water_body_type='coast' if s['rzeka'] in {'Bałtyk','Morze Bałtyckie'} else 'lake' if s['rzeka'].startswith('Jez.') else 'lagoon' if s['rzeka'].startswith('Zalew') else 'river',
              measurement_medium='sea_water' if s['rzeka'] in {'Bałtyk','Morze Bałtyckie'} else 'inland_water')
        if v:stations.append(v)
    return stations



def spw_url(request,**parameters):
    return SPW+'?'+urlencode(dict(service='kisters',type='queryServices',datasource=0,
                                  format='json',request=request,**parameters))


def tabular(payload):
    """KiWIS may return rows with a separate header or JSON object records."""
    if not isinstance(payload,list):raise ValueError('Invalid KiWIS table')
    if not payload:return []
    if isinstance(payload[0],dict):return payload
    if not isinstance(payload[0],list) or not all(isinstance(k,str) for k in payload[0]):
        raise ValueError('Invalid KiWIS columns')
    return [dict(zip(payload[0],values)) for values in payload[1:] if isinstance(values,list)]


def public_spw_stations(metadata):
    return {str(s['station_no']):s for s in tabular(metadata) if s.get('station_no')
            and s.get('TYPE_STATION') in ('Limnimètre','Debitmètre')
            and str(s.get('STA_PUBINT') or '').strip().casefold() not in ('no','false','non','0')}


def wallonia(metadata,latest,now):
    sites=public_spw_stations(metadata)
    picks={}
    for m in latest:
        sid=str(m.get('station_no') or '')
        s=sites.get(sid); channel=SPW_CHANNELS.get(m.get('ts_name'))
        if not s or not channel:continue
        label,unit,priority=channel
        if str(m.get('ts_unitsymbol') or '')!=unit:continue
        # The response's offset is authoritative. When absent, KiWIS metadata
        # specifies fixed UTC+01:00 throughout the year, not Europe/Brussels DST.
        value=item(label,unit,m.get('ts_value'),m.get('timestamp'),now,timezone(timedelta(hours=1)))
        if not value:continue
        if m['ts_name']=='05-Hauteur absolue.Complet':value['unit']='m DNG'
        value.update(source_series=str(m['ts_id']),aggregation='instantaneous',
                     source_url=spw_url('getTimeseriesValueLayer',ts_id=m['ts_id'],metadata='true'))
        code=m.get('quality_code',m.get('ts_qualitycode'))
        if code is not None:value['source_quality_code']=code
        pool=picks.setdefault(sid,{})
        old=pool.get(label)
        # Native level vs absolute elevation and discharge vs ultrasound are
        # distinct series: never merge two instruments into the same archive.
        if old is None or priority<old[0] or priority==old[0] and value['time']>old[1]['time']:
            pool[label]=(priority,value,m)
    out=[]
    for sid,channels in picks.items():
        s=sites[sid]
        water=s.get('river_name') or ''
        # Official names can qualify upper/lower reaches; do not attach a
        # tributary to the nearest mapped main stream.
        river=water
        if re.fullmatch(r'(?:Haute |Basse )?Meuse(?: moyenne)?(?: \(.*\))?',water):river='Maas'
        elif water=='Escaut':river='Schelde'
        elif re.fullmatch(r'(?:Haute |Moyenne |Basse )?Semois',water):river='Semois'
        elif re.fullmatch(r'Ourthe (?:inférieure|moyenne|supérieure)',water):river='Ourthe'
        elif re.fullmatch(r'(?:Haute |Basse )Sambre',water):river='Sambre'
        level=channels.get(LEVEL)
        metadata_extra={}
        if level:
            metadata_extra['level_series_id']=level[1]['source_series']
            if level[0]==1:metadata_extra.update(level_datum='DNG',level_reference='absolute')
            else:metadata_extra['level_reference']='local_gauge'
        country='FR' if s.get('PAYS')=='France' else 'BE'
        v=row('be-spw-'+sid+('-dng' if level and level[0]==1 else ''),s['station_name'],river,s.get('station_latitude'),s.get('station_longitude'),
              country,'spw-wallonie','https://hydrometrie.wallonie.be/home/observations/hauteur.html?station='+sid,
              'Sources des données : Service public de Wallonie (SPW) · hydrometrie.wallonie.be',
              REUSE_LABEL,REUSE_BASIS,[i for _,i,_ in channels.values()],source_station=sid,
              provider_terms_url=SPW_TERMS,reuse_basis='EU-2023-138-annex-2-environment',
              source_waterbody=water,river_assignment='agency-catalogue',source_timezone='UTC+01:00 (fixed)',
              water_body_type='lake' if sid in ('5997','640601','656601','7836','9216') else 'river',**metadata_extra)
        if v:out.append(v)
    return out


def collect_wallonia(now):
    metadata=fetch(spw_url('getStationList',returnfields=SPW_FIELDS,ca_sta_returnfields=SPW_ATTRIBUTES))
    public=public_spw_stations(metadata)
    series=tabular(fetch(spw_url('getTimeseriesList',ts_name='05-*.Complet',returnfields=SPW_SERIES_FIELDS)))
    selected=[s for s in series if str(s.get('station_no')) in public and s.get('ts_name') in SPW_CHANNELS]
    latest=[]
    for start in range(0,len(selected),80):
        batch=selected[start:start+80]
        try:
            latest+=fetch(spw_url('getTimeseriesValueLayer',ts_id=','.join(str(s['ts_id']) for s in batch),metadata='true'))
        except Exception as error:print(f'::warning::SPW batch {start//80}: {str(error)[:120]}')
        sleep(.35)  # Bounded batches, no request per gauge and no parallel SPW crawl.
    return wallonia(metadata,latest,now)


def merge(current,old,now):
    horizon=(now-timedelta(days=8)).isoformat()
    quality_horizon=(now-timedelta(days=31)).isoformat()
    history_cutoff=lambda label: horizon if label in (TEMP,LEVEL) else quality_horizon
    result={}
    for raw in [*old,*current]:
        old=result.get(raw['id'],{})
        if old and (old.get('measure_id')!=raw.get('measure_id') or old.get('code_systeme_alti_serie')!=raw.get('code_systeme_alti_serie')):old={}
        series={i['label']:i.get('source_series') for i in raw.get('items',[]) if i.get('source_series')}
        if old and series:
            old=dict(old)
            old_items={i['label']:i for i in old.get('items',[])}
            changed={label for label,sid in series.items() if old_items.get(label,{}).get('source_series') not in (None,sid)}
            old['history']={label:points for label,points in old.get('history',{}).items() if label not in changed}
            old['items']=[i for i in old.get('items',[]) if i['label'] not in changed]
        merged={**old,**raw}; picks={}; history={}
        for s in (old,raw):
            for i in s.get('items',[]):
                k=i['label']; t=i['time']
                if t>=horizon and (k not in picks or t>=picks[k]['time']):picks[k]=i
                if t>=history_cutoff(k):history.setdefault(k,{})[t]=i['value']
            for kind,points in s.get('history',{}).items():
                history.setdefault(kind,{}).update({p['t']:p['v'] for p in points if p['t']>=history_cutoff(kind)})
        merged['items']=list(picks.values())
        if not picks:
            result.pop(raw['id'],None);continue
        merged['history']={}
        for k,points in history.items():
            by_hour={}
            for t,v in sorted(points.items()): by_hour[t[:13]]={'t':t,'v':v}
            if by_hour:merged['history'][k]=list(by_hour.values())
        result[raw['id']]=merged
    return list(result.values())


def collect(now):
    tasks={'FR':lambda: france(fetch(HUB_H),optional(HUB_SITES),now),
           'CH':lambda: swiss(fetch(CH_LIVE),fetch(CH_META),now),
           'IT':lambda: bolzano(fetch(BOLZANO),now),
           'GB':lambda: england(fetch(EA_STATIONS),{'items':fetch(EA_LATEST)['items']+
               sum([fetch(EA_QUALITY.format(parameter=p))['items'] for p in ('dissolved-oxygen','turbidity')],[])},now),
           'PL':lambda: poland(fetch(IMGW),now),
           'BE':lambda: collect_wallonia(now)}
    out=[]
    with ThreadPoolExecutor(max_workers=4) as worker:
        for k,fut in [(key,worker.submit(task)) for key,task in tasks.items()]:
            try:out+=fut.result()
            except Exception as e:print(f'::warning::{k}: {str(e)[:160]}')
    return out


def optional(url):
    try:return fetch(url)
    except Exception as error:
        print(f'::warning::Optional hydrology metadata: {str(error)[:120]}');return None


if __name__=='__main__':
    cli=argparse.ArgumentParser();cli.add_argument('--out',type=Path,default=Path('assets/data/open-water-stations-current.json'));args=cli.parse_args()
    now=datetime.now(timezone.utc); measured=collect(now)
    if not measured:raise SystemExit('No current responses; retain the previous snapshot')
    old=json.loads(args.out.read_text('utf8'))['stations'] if args.out.exists() else []
    rows=merge(measured,old,now);args.out.parent.mkdir(parents=True,exist_ok=True)
    temp=args.out.with_suffix('.tmp');temp.write_text(json.dumps({'updated':now.isoformat(),'stations':rows},ensure_ascii=False,separators=(',',':'))+'\n','utf8');temp.replace(args.out)
    print(len(measured),'current open surface-water stations;',len(rows),'in the dated packet')
