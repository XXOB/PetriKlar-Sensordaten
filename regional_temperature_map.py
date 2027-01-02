"""Small, viewport-addressable Poland/USA temperature packets; no client authority crawl."""
from __future__ import annotations
import argparse
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT=Path(__file__).resolve().parent
IMGW='https://danepubliczne.imgw.pl/api/data/hydro/format/json'
NOAA='https://api.tidesandcurrents.noaa.gov/api/prod/datagetter'
NOAA_SITES={
 'us-superior':[('9099064','Duluth',46.77575,-92.092026),('9099090','Grand Marais',47.748554,-90.34128)],
 'us-michigan':[('9087031','Holland',42.773335,-86.212776),('9087088','Menominee',45.09589,-87.58994),('9087096','Port Inland',45.96989,-85.8715)],
 'us-huron':[('9075014','Harbor Beach',43.84639,-82.64306),('9075065','Alpena',45.063,-83.4286),('9075080','Mackinaw City',45.77722,-84.72111)],
 'us-erie':[('9063020','Buffalo',42.877445,-78.89047),('9063053','Fairport',41.75975,-81.28106),('9063063','Cleveland',41.54086,-81.635475),('9063079','Marblehead',41.54364,-82.73139),('9063085','Toledo',41.693554,-83.472275)],
 'us-ontario':[('9052000','Cape Vincent',44.13028,-76.33222)]}
PL_WATERS={'pl-vistula':{'Wisła'},'pl-oder':{'Odra'},'pl-warta':{'Warta'},'pl-sniardwy':{'Jez. Śniardwy'},'pl-mamry':{'Jez. Mamry'},'pl-lebsko':{'Jez. Łebsko'}}
US_RIVERS={'us-missouri':r'^MISSOURI RIVER\b','us-mississippi':r'^MISSISSIPPI RIVER\b','us-yukon':r'^YUKON RIVER\b','us-rio-grande':r'^RIO GRANDE\b','us-arkansas':r'^ARKANSAS RIVER\b'}

def read(p):
    try:return json.loads(p.read_text(encoding='utf-8'))
    except (OSError,ValueError):return {}
def write(p,d):
    p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_suffix('.tmp');tmp.write_text(json.dumps(d,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8');tmp.replace(p)
def fetch(url):
    with urlopen(Request(url,headers={'User-Agent':'PetriKlar/1.0 (+https://www.petriklar.com)','Accept':'application/json'}),timeout=25) as r:
        raw=r.read(8_000_001)
    if len(raw)>8_000_000:raise ValueError('Regional authority response too large')
    return json.loads(raw)
def number(v):
    if v is None or isinstance(v,(bool,dict,list)) or str(v).strip()=='':return None
    try:n=float(str(v).replace(',','.'));return n if math.isfinite(n) else None
    except ValueError:return None
def stamp(raw):
    try:
        dt=datetime.fromisoformat(str(raw).replace('Z','+00:00'))
        return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).astimezone(timezone.utc)
    except (ValueError,TypeError):return None
def observation(value,time,now,unit='°C'):
    v=number(value);dt=stamp(time)
    if v is not None and unit in ('°F','degF'):v=(v-32)*5/9
    if v is None or not -2<=v<=40 or dt is None or dt>now+timedelta(minutes=15):return None
    return {'value':v,'unit':'°C','time':dt.isoformat()}
def sensor(sid,name,lat,lon,water,source,url,obs,now,**metadata):
    lat,lon=number(lat),number(lon)
    if lat is None or lon is None or abs(lat)>90 or abs(lon)>180 or lat==lon==0:return None
    fresh=obs and now-stamp(obs['time'])<timedelta(hours=24)
    return {'id':sid,'name':name,'lat':lat,'lon':lon,'river':water['name'],'waterbody_id':water['id'],
            'country':water['country'],'src':source,'source_url':url,'water_body_type':water['kind'],
            'measurement_medium':'sea_water' if water['kind']=='coast' else 'inland_water',
            'last_observation':obs,'items':[{'label':'Wassertemperatur',**obs}] if fresh else [],**metadata}
def retain_history(old,rows,now):
    out={}
    for row in rows:
        prior=old.get(row['id'],{})
        points=prior.get('values',[]) if prior.get('source_series')==row.get('source_series') else []
        last=row.get('last_observation');buckets={}
        for p in points+([{'t':last['time'],'v':last['value']}] if last else []):
            dt=stamp(p.get('t'));v=number(p.get('v'))
            if dt and v is not None and now-timedelta(days=8)<=dt<=now+timedelta(minutes=15):
                key=int(dt.timestamp()//3600)
                if key not in buckets or dt>stamp(buckets[key]['t']):buckets[key]={'t':dt.isoformat(),'v':v}
        out[row['id']]={'source_series':row.get('source_series'),'unit':'°C','values':sorted(buckets.values(),key=lambda p:p['t'])}
    return out
def collect(root=ROOT,request=fetch,now=None):
    now=now or datetime.now(timezone.utc)
    definitions=read(root/'assets/data/regional-temperature-geometries.json').get('waters',[])
    if len(definitions)!=17:raise ValueError('Regional geometry manifest incomplete')
    folder=root/'packets/regional-temperature-map';sources={};errors={}
    try:
        sources['PL']=request(IMGW)
        if not isinstance(sources['PL'],list):raise ValueError('Invalid IMGW list')
    except Exception as e:errors['PL']=type(e).__name__;sources['PL']=None
    us=read(root/'packets/app-usgs-current.json').get('stations',[])
    index=[]
    for water in definitions:
        key=water['id'];previous=read(folder/(key+'.json'));rows=[]
        if water['country']=='PL':
            if sources['PL'] is None:rows=previous.get('stations',[])
            else:
                for s in sources['PL']:
                    if not str(s.get('id_stacji','')).isdigit():continue
                    body=str(s.get('rzeka',''));match=body in PL_WATERS.get(key,set()) if key!='pl-coast' else body in {'Bałtyk','Morze Bałtyckie','Zalew Wiślany','Zalew Szczeciński'}
                    if not match:continue
                    obs=observation(s.get('temperatura_wody'),s.get('temperatura_wody_data_pomiaru'),now)
                    # Preserve known-but-seasonal lake/coastal thermometers, not every river gauge.
                    if key!='pl-coast' and water['kind']=='river' and not obs:continue
                    station_water={**water,'kind':'lagoon'} if body.startswith('Zalew') else water
                    row=sensor('pl-imgw-'+str(s['id_stacji']),s.get('stacja') or str(s['id_stacji']),s.get('lat'),s.get('lon'),station_water,'imgw-pib',
                        'https://hydro.imgw.pl/#/station/hydro/'+str(s['id_stacji']),obs,now,source_series='imgw:'+str(s['id_stacji'])+':water-temperature',
                        attribution='Źródłem pochodzenia danych jest Instytut Meteorologii i Gospodarki Wodnej – Państwowy Instytut Badawczy. Dane Instytutu Meteorologii i Gospodarki Wodnej – Państwowego Instytutu Badawczego zostały przetworzone.',license='EU-2023-138 environmental high-value dataset',source_waterbody=body,source_timezone='UTC')
                    if row:rows.append(row)
        elif water['kind']=='river':
            for s in us:
                if not re.search(US_RIVERS[key],s.get('name',''),re.I):continue
                w,south,e,north=water['bbox'];lat,lon=number(s.get('lat')),number(s.get('lon'))
                if lat is None or lon is None or not w-.2<=lon<=e+.2 or not south-.2<=lat<=north+.2:continue
                item=next((i for i in s.get('items',[]) if i.get('label')=='Wassertemperatur'),None)
                if not item:continue
                obs=observation(item.get('value'),item.get('time'),now,item.get('unit','°C'))
                row=sensor(s['id'],s['name'],s.get('lat'),s.get('lon'),water,'usgs',s.get('source_url',''),obs,now,
                           source_series=item.get('source_series'),attribution='U.S. Geological Survey (USGS)',license='Public Domain',source_unit=item.get('source_unit'),provisional=item.get('provisional',True))
                if row:rows.append(row)
        else:
            for sid,name,lat,lon in NOAA_SITES[key]:
                url=NOAA+'?'+urlencode({'date':'recent','station':sid,'product':'water_temperature','units':'metric','time_zone':'gmt','format':'json','application':'PetriKlar'})
                old=next((s for s in previous.get('stations',[]) if s['id']=='us-noaa-'+sid),{})
                try:
                    d=request(url);values=[]
                    if d.get('metadata',{}).get('id',sid)!=sid:raise ValueError('NOAA station identity mismatch')
                    for p in d.get('data',[]):
                        if any(x.strip() not in ('','0') for x in str(p.get('f','')).split(',')):continue
                        obs=observation(p.get('v'),p.get('t'),now)
                        if obs:values.append(obs)
                    obs=max(values,key=lambda o:o['time']) if values else old.get('last_observation')
                    m=d.get('metadata') or {};lat,lon=m.get('lat',lat),m.get('lon',lon)
                except Exception as e:errors[sid]=type(e).__name__;obs=old.get('last_observation')
                row=sensor('us-noaa-'+sid,name,lat,lon,water,'noaa-coops','https://tidesandcurrents.noaa.gov/stationhome.html?id='+sid,obs,now,
                    source_series='noaa:'+sid+':water_temperature',source_timezone='UTC',attribution='NOAA CO-OPS',license='Public Domain',
                    sampling_note='Küsten-/Hafenmesspunkt am See; kein Mittelwert des gesamten Sees')
                if row:rows.append(row)
        # A retained row always keeps its observation clock; a fetch is not a measurement.
        for row in rows:
            obs=row.get('last_observation');row['items']=[{'label':'Wassertemperatur',**obs}] if obs and now-stamp(obs['time'])<timedelta(hours=24) else []
        packet={'schema':1,'generated_at':now.isoformat(),'water':water,'stations':rows,
                'fresh_station_count':sum(bool(s['items']) for s in rows),'notice':'Messpunkte, keine einheitliche Temperatur des gesamten Gewässers'}
        old_history=read(folder/'history'/(key+'.json')).get('stations',{})
        history={'schema':1,'waterbody_id':key,'generated_at':now.isoformat(),'stations':retain_history(old_history,rows,now)}
        write(folder/(key+'.json'),packet);write(folder/'history'/(key+'.json'),history)
        index.append({k:water[k] for k in ('id','name','country','kind','bbox')}|{'url':key+'.json','history_url':'history/'+key+'.json','fresh_station_count':packet['fresh_station_count']})
    write(folder/'index.json',{'schema':1,'generated_at':now.isoformat(),'waters':index,'source_errors':errors})
    print('Regional temperature packets:',json.dumps({w['id']:w['fresh_station_count'] for w in index}),flush=True)
    return index
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,default=ROOT);args=p.parse_args();collect(args.root)
