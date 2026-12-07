"""Public Spanish water observations, independent of the displayed river list.

No login/guessed sensors, air temperatures, sample archives or model values.
Only public SAICA water channels and explicitly identified gauge units enter
the live packet. Provider observation times, quality and instrument IDs survive.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import html
import json
import math
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

EBRO='https://saica.chebro.es/'
DUERO='https://sirca.chduero.es/geoserver/intranet-mysql/ows?'+urlencode({
 'service':'WFS','version':'1.1.0','request':'GetFeature','typename':'intranet-mysql:INTRANET_TiempoRealSaica',
 'outputFormat':'application/json','srsname':'EPSG:4326'})
DUERO_LEVEL=DUERO.replace('INTRANET_TiempoRealSaica','INTRANET_TiempoRealAforos_duero')
TAJO='https://saihtajo.chtajo.es/'
ROME=ZoneInfo('Europe/Madrid')
TEMP,LEVEL,FLOW='Wassertemperatur','Pegelstand','Durchfluss'
REUSE='https://eur-lex.europa.eu/eli/reg_impl/2023/138/oj'
REUSE_NAME='EU 2023/138, Anhang 2 – gesetzliche Weiterverwendung'
NATIONAL='https://gis.miteco.gob.es/geoserver/agua/wfs?service=WFS&version=2.0.0&request=GetFeature&typeNames=agua:caudales_et&outputFormat=application/json&srsName=EPSG:4326'

def get(url):
    with urlopen(Request(url,headers={'User-Agent':'PetriKlar/1.0 (+https://www.petriklar.com)'}),timeout=18) as response:
        raw=response.read(12_000_001)
    if len(raw)>12_000_000:raise ValueError('Water response exceeds limit')
    return raw.decode('utf-8-sig')

def number(v):
    if v is None or isinstance(v,bool) or str(v).strip()=='':return None
    try:n=float(str(v).replace(',','.'))
    except (ValueError,TypeError):return None
    return n if math.isfinite(n) else None

def norm(v):
    return ''.join(c for c in unicodedata.normalize('NFD',str(v).lower()) if unicodedata.category(c)!='Mn')

def timestamp(raw):
    try:
        if isinstance(raw,(int,float)):return datetime.fromtimestamp(raw,timezone.utc)
        try:at=datetime.fromisoformat(str(raw).replace('Z','+00:00'))
        except ValueError:at=datetime.strptime(str(raw),'%d/%m/%Y %H:%M')
        return (at if at.tzinfo else at.replace(tzinfo=ROME)).astimezone(timezone.utc)
    except (ValueError,TypeError,OverflowError):return None

def observation(label,unit,value,rawtime,now,series=None):
    v,t=number(value),timestamp(rawtime)
    if v is None or t is None or not now-timedelta(days=8)<=t<=now+timedelta(minutes=10):return None
    if label==TEMP and not -2<=v<=40:return None
    if label=='pH-Wert' and not 0<=v<=14:return None
    if label not in (TEMP,LEVEL,'pH-Wert') and v<0:return None
    if v in (-99999,-9999,-999,-777,99999):return None
    return {'label':label,'unit':unit,'value':v,'time':t.isoformat(),'provisional':True,
            **({'source_series':str(series)} if series is not None else {})}

def station(ident,name,water,lon,lat,source,url,items,**extra):
    a,b=number(lat),number(lon);items=[i for i in items if i]
    if a is None or b is None or not 27<a<44.5 or not -19<b<5 or not items:return None
    return {'id':ident,'name':name,'river':water,'lat':a,'lon':b,'country':'ES','src':source,
      'source_url':url,'measurement_medium':'inland_water','water_body_type':'river',
      'attribution':{'es-chebro-saica':'Confederación Hidrográfica del Ebro · SAICA',
                     'es-chd-saica':'Confederación Hidrográfica del Duero · SIRCA/SAICA',
                     'es-chtajo':'Confederación Hidrográfica del Tajo · SAIH/SAICA'}[source],
      'license':REUSE_NAME,'license_url':REUSE,'reuse_basis':'EU-2023-138-annex-2-environment',
      'items':items,'history':{},**extra}

def duero(payload,now):
    rows=[]
    for f in payload.get('features',[]):
        p=f.get('properties') or {};sid=str(p.get('id') or '');xy=(f.get('geometry') or {}).get('coordinates') or []
        if not re.fullmatch('EC[0-9]+',sid) or p.get('comm')!=0 or len(xy)!=2 or not p.get('river'):continue
        items=[]
        # id_ta / ta_value is AIR temperature and is deliberately never read.
        for field,signal,label,unit in [('te_value','id_te',TEMP,'°C'),('od_value','id_od','Sauerstoff','mg/l'),
           ('tu_value','id_tu','Trübung','NTU'),('ph_value','id_oh','pH-Wert',''),
           ('ce_value','id_ce','Leitfähigkeit','µS/cm'),('nh_value','id_nh','Ammonium','mg/l'),
           ('ni_value','id_ni','Nitrat','mg/l')]:
            if not str(p.get(signal) or '').startswith(sid+'_'):continue
            measured=observation(label,unit,p.get(field),p.get('timestamp'),now,p[signal])
            if measured:items.append(measured)
        r=station('es-chd-saica-'+sid.lower(),p.get('station') or sid,p['river'],*xy,'es-chd-saica',
                  'https://www.saihduero.es/saica/'+sid,items,source_station=sid,source_api_url=DUERO,
                  water_body_type='canal' if norm(p['river']).startswith('canal') else 'river')
        if r:rows.append(r)
    return rows

def duero_gauges(payload,now):
    result=[]
    for f in payload.get('features',[]):
        p=f.get('properties') or {};sid=str(p.get('id') or '');xy=(f.get('geometry') or {}).get('coordinates') or []
        if not re.fullmatch('EA[0-9]+',sid) or p.get('comm')!=0 or len(xy)!=2 or not p.get('river'):continue
        values=[]
        for field,signal,label,unit in [('data_1','id_1',LEVEL,'m'),('data_2','id_2',FLOW,'m³/s')]:
            suffix='_EANI01' if label==LEVEL else '_EAQU01'
            if p.get(signal)!=sid+suffix:continue
            measured=observation(label,unit,p.get(field),p.get('tstamp'),now,p[signal])
            if measured:values.append(measured)
        r=station('es-chd-gauge-'+sid.lower(),p.get('station') or sid,p['river'],*xy,'es-chd-saica',
            'https://www.saihduero.es/risr/datos-tiempo-real',values,source_station=sid,source_api_url=DUERO_LEVEL,
            source_link_kind='network')
        if r:result.append(r)
    return result

def ebro_channel(description):
    d=norm(description)
    if re.search(r'temperatura (?:del |de )?agua',d):return TEMP,'°C'
    if d.startswith('oxigeno disuelto') and 'mg/l' in d:return 'Sauerstoff','mg/l'
    if d.startswith('turbidez') and 'ntu' in d:return 'Trübung','NTU'
    if d=='ph':return 'pH-Wert',''
    if d.startswith('conductividad') and ('µs/cm' in d or 'μs/cm' in d):return 'Leitfähigkeit','µS/cm'
    if d.startswith('nivel') and '(cm)' in d:return LEVEL,'cm'
    if d.startswith('caudal') and ('m3/s' in d or 'm³/s' in d):return FLOW,'m³/s'
    if d.startswith('amonio') and 'mg/l' in d:return 'Ammonium','mg/l'
    if d.startswith('nitratos') and 'mg/l' in d:return 'Nitrat','mg/l'
    if d.startswith('fosfatos') and 'mg/l' in d:return 'Phosphat','mg/l'
    return None

def collect_ebro(now,getter=get):
    from expanded_river_sources import station_water
    sites={str(s['estacion_codigo']):s for s in json.loads(getter(EBRO+'query_estaciones_json.php'),strict=False)['data']
           if s.get('estacion_activa')==1}
    tags={}
    for tag in json.loads(getter(EBRO+'query_tags_json.php'),strict=False)['data']:
        sid=str(tag['tag_estacion']);channel=ebro_channel(tag.get('tag_descripcion',''))
        if tag.get('tag_activo')==1 and channel and sid in sites:tags.setdefault((sid,channel[0]),[]).append((tag,channel))
    # Keep ambiguous duplicate instruments separate rather than choose by value.
    jobs=[(sid,entries[0][0],entries[0][1]) for (sid,_),entries in tags.items() if len(entries)==1]
    begin=(now-timedelta(hours=6)).isoformat();end=now.isoformat()
    def one(job):
        sid,tag,channel=job
        try:
            data=json.loads(getter(EBRO+'query_data_json_v2.php?'+urlencode({'tag':tag['tag_codigo'],
                'fini':begin,'ffin':end,'stats':'raw'})),strict=False)
            if ebro_channel(data.get('criteria',{}).get('tagDescription',''))!=channel:return sid,[]
            values=[]
            for value in data.get('data',[]):
                if value.get('validation') not in (0,1):continue
                # This API promises ISO dates WITH offset; never guess one.
                t=timestamp(value.get('date'))
                if not re.search(r'(Z|[+-]\d\d:\d\d)$',str(value.get('date',''))):continue
                i=observation(*channel,value.get('value'),t.isoformat() if t else None,now,tag['tag_codigo'])
                if i:values.append(i)
            return sid,values
        except Exception as e:
            print('::warning::Ebro channel',tag['tag_codigo'],str(e)[:80]);return sid,[]
    combined={}
    with ThreadPoolExecutor(max_workers=4) as worker:
        for sid,values in worker.map(one,jobs):
            pool=combined.setdefault(sid,{})
            for i in values:
                old=pool.get(i['label'])
                if not old or i['time']>old['time']:pool[i['label']]=i
    result=[]
    for sid,items in combined.items():
        s=sites[sid];water,medium=station_water(s)
        if not water:water=s.get('estacion_descripcion') or 'Cuenca del Ebro';medium='unknown'
        r=station('es-chebro-saica-'+sid,s['estacion_descripcion'],water,s['estacion_longitud'],s['estacion_latitud'],
            'es-chebro-saica',EBRO+'listaestaciones.php',list(items.values()),source_station=sid,water_body_type=medium)
        if r:result.append(r)
    return result

def tajo_catalogue(payload):
    rows={}
    for group in payload['response']['cuenca']['tipos']:
        if group['id'] not in ('AR','MC','C','E'):continue
        for catchment in group.get('subcuencas',[]):
            for s in catchment.get('estaciones',[]):
                if s.get('publica') is True:rows[s['codigo']]={**s,'station_type':group['id']}
    return list(rows.values())

def tajo_channel(signal,quality):
    name=norm(signal.get('nombre'));unit=norm(signal.get('unidad')).replace(' ','')
    if quality:
        if name=='temperatura' and unit in ('°c','ºc','c'):return TEMP,'°C'
        if name=='oxigeno disuelto' and unit in ('ppm','mg/l'):return 'Sauerstoff','mg/l'
        if name=='turbidez' and unit=='ntu':return 'Trübung','NTU'
        if name=='ph':return 'pH-Wert',''
        if name=='conductividad' and unit in ('micrs/cm','us/cm','µs/cm'):return 'Leitfähigkeit','µS/cm'
        if name=='amonio' and unit=='mg/l':return 'Ammonium','mg/l'
    if name.startswith('nivel') and unit in ('m','cm','msnm','m.s.n.m.','m.s.n.m'):return LEVEL,('m s.n.m.' if 'snm' in unit.replace('.','') else unit)
    if name.startswith('caudal') and unit in ('m3/s','m³/s'):return FLOW,'m³/s'
    return None

def tajo_station(meta,payload,now):
    from pyproj import Transformer
    s=payload.get('response',{})
    if not s.get('ok') or s.get('codigo')!=meta.get('codigo'):return None
    utm=s.get('utm') or meta.get('utm') or {};x,y=number(utm.get('x')),number(utm.get('y'))
    zone=int(utm.get('huso',30))
    if x is None or y is None or zone not in (29,30,31):return None
    lon,lat=Transformer.from_crs(25800+zone,4326,always_xy=True).transform(x,y)
    best={};hist={}
    for signal in s.get('senales',[]):
        if signal.get('publica') is not True:continue
        channel=tajo_channel(signal,meta['station_type']=='C')
        if not channel:continue
        for value in signal.get('valores',[]):
            i=observation(*channel,value.get('valor'),value.get('tiempo'),now,signal.get('tag'))
            if not i:continue
            if channel[0] not in best or i['time']>best[channel[0]]['time']:best[channel[0]]=i
            hist.setdefault(channel[0],[]).append({'t':i['time'],'v':i['value']})
    water='Cuenca del Tajo'
    # Name-based identity is safe for explicitly named mainstem gauges. Other
    # stations retain their basin identity until geometry can verify the reach.
    name=s.get('nombre') or meta['nombre']
    # Mainstem sites cross-checked against the CHT SAICA map (2026), its
    # drought operational document and the Estiviel station description.
    # Never substitute a basin name for a tributary's waterbody identity.
    mainstem={'C302','C312','C316','C320','C310','C315','C333'}
    if re.search(r'\bTAJO\b',name,re.I) or meta['codigo'] in mainstem:water='Tajo'
    r=station('es-chtajo-'+meta['codigo'].lower(),name,water,lon,lat,'es-chtajo',
        'https://www.chtajo.es/es/red-saica' if meta['station_type']=='C' else TAJO,list(best.values()),
        source_station=meta['codigo'],source_link_kind='network',source_waterbody=water,
        river_assignment='agency-station-name' if water=='Tajo' else 'basin-only',
        water_body_type='reservoir' if meta['station_type']=='E' else 'river')
    if r:
        r['history']=hist
        if any(i['unit']=='m s.n.m.' for i in r['items']):r['level_datum']='official-altitude'
    return r

def collect_tajo(now,getter=get):
    landing=getter(TAJO)
    match=re.search(r"accAjax\('([^']*get-wrapperentorno[^']*)'",landing)
    if not match:raise ValueError('Public Tajo bootstrap changed')
    def public(url):
        resolved=urljoin(TAJO,html.unescape(url))
        if urlsplit(resolved).netloc!=urlsplit(TAJO).netloc:raise ValueError('Unexpected public Tajo link')
        return json.loads(getter(resolved))
    wrapper=public(match[1]);menu=public(wrapper['response']['urlmenu'])
    link=next(c['link'] for top in menu['response']['items'] for c in top.get('items2',[]) if c['name']=='SAICA')
    catalogue=tajo_catalogue(public(link))
    def one(meta):
        try:return tajo_station(meta,public(meta['url']),now)
        except Exception as e:print('::warning::Tajo',meta['codigo'],str(e)[:90]);return None
    with ThreadPoolExecutor(max_workers=3) as worker:return [r for r in worker.map(one,catalogue) if r]

def collect(now):
    jobs={'Ebro':lambda:collect_ebro(now),'Duero':lambda:duero(json.loads(get(DUERO)),now),
          'Duero-Pegel':lambda:duero_gauges(json.loads(get(DUERO_LEVEL)),now),'Tajo':lambda:collect_tajo(now)}
    rows=[];report={}
    with ThreadPoolExecutor(max_workers=3) as worker:
        for name,future in [(k,worker.submit(v)) for k,v in jobs.items()]:
            try:
                values=future.result();rows+=values;report[name]={'status':'ok','stations':len(values)}
            except Exception as e:report[name]={'status':'unavailable','error':str(e)[:200]};print('::warning::Spain',name,str(e)[:130])
    return rows,report

def inventory(payload,now):
    """Nationwide discovery, never presented as a live measurement packet."""
    rows={}
    for f in payload.get('features',[]):
        p=f.get('properties') or {};xy=(f.get('geometry') or {}).get('coordinates') or []
        if p.get('baja')!='N' or len(xy)!=2 or not p.get('idpunto') or not p.get('idsaih'):continue
        lon,lat=map(number,xy)
        if lat is None or lon is None or not 27<lat<44.5 or not -19<lon<5:continue
        key='es-miteco-'+str(p['idsaih']).lower()+'-'+str(p['idpunto']).lower()
        rows[key]={'id':key,'name':p.get('descripcion') or p['idpunto'],'country':'ES','lat':lat,'lon':lon,
           'network':p['idsaih'],'source_station':p['idpunto'],'catalogue_only':True,
           'parameters':['Durchfluss'] if p.get('idtipo')=='Q' else ['Pegelstand'] if p.get('idtipo')=='N' else [],
           'source_url':'https://catalogo.datosabiertos.miteco.gob.es/catalogo/dataset/cb91c17b-525c-4b4d-8cc6-baa005c4c21d'}
    return {'schema':1,'catalogue_updated':now.isoformat(),'source_api_url':NATIONAL,
            'data_note':'Amtlicher Stationskatalog, keine aktuellen Messwerte. Nicht als Live-Sensoren anzeigen.',
            'stations':list(rows.values())}

if __name__=='__main__':
    from open_water_networks import merge
    cli=argparse.ArgumentParser();cli.add_argument('--out',type=Path,default=Path('assets/data/spanish-water-current.json'));args=cli.parse_args()
    now=datetime.now(timezone.utc);current,report=collect(now)
    if not current:raise SystemExit('No current Spanish observations; keep previous snapshot')
    old=json.loads(args.out.read_text(encoding='utf-8'))['stations'] if args.out.exists() else []
    rows=merge(current,old,now)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    temp=args.out.with_suffix('.tmp');temp.write_text(json.dumps({'updated':now.isoformat(),'source_report':report,'stations':rows},ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8');temp.replace(args.out)
    print(len(current),'current Spanish stations;',len(rows),'in the dated packet;',report)
    inv=args.out.with_name('spanish-stations-inventory.json')
    try:
        previous=json.loads(inv.read_text(encoding='utf-8')) if inv.exists() else {}
        checked=timestamp(previous.get('catalogue_updated'))
        if checked is None or now-checked>timedelta(days=1):
            data=inventory(json.loads(get(NATIONAL)),now)
            inv.write_text(json.dumps(data,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8')
    except Exception as e:print('::warning::Spanish discovery inventory unchanged:',str(e)[:120])
