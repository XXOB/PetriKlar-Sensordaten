"""User-facing links are not machine-feed URLs. Preserve both, never fake data."""
import re
from urllib.parse import urlsplit

def present(station):
    s=dict(station);url=str(s.get('station_url') or s.get('source_url') or '')
    source=s.get('src') or s.get('source') or ''
    previous=url;kind=s.get('source_link_kind','station')
    if 'api-weather.services.siag.it/api/v2/station' in url:
        candidate=str(s.get('source_station') or s.get('id',''))
        match=re.search(r'(\d+)$',candidate)
        sid=match[1] if match else ''
        if sid.isdigit():
            temp=any(i.get('label')=='Wassertemperatur' for i in s.get('items',[])) or '-temp-' in str(s.get('id'))
            url=f'https://api-weather.services.siag.it/api/v2/graphics/charts/{sid}/{33 if temp else 4}/it?scat_id=2';kind='chart'
    elif 'dati.lombardia.it/resource/' in url:
        dataset=urlsplit(url).path.rsplit('/',1)[-1].removesuffix('.json')
        url='https://www.dati.lombardia.it/d/'+dataset;kind='network'
    elif 'dati.ambienteveneto.it/stazioni.php?json=' in url:
        url='https://dati.ambienteveneto.it/';kind='network'
    elif 'utility.arpa.piemonte.it/api_realtime/' in url:
        url='https://www.arpa.piemonte.it/';kind='network'
    elif 'apps.arpae.it/REST/' in url:
        url='https://www.arpae.it/it/temi-ambientali/mare';kind='network'
    elif source=='imgw-pib' and 'danepubliczne.imgw.pl/api/' in url:
        url='https://hydro.imgw.pl/#/station/hydro/'+str(s.get('source_station') or str(s.get('id','')).removeprefix('pl-imgw-'))
    elif source=='environment-agency' and '/hydrology/id/stations/' in url:
        url='https://environment.data.gov.uk/hydrology/explore';kind='network'
    elif source=='fr-hubeau-wide' and 'hubeau.eaufrance.fr/api/' in url:
        code=s.get('code_station')
        url='https://www.hydro.eaufrance.fr/stationhydro/'+str(code)+'/fiche' if code else 'https://www.hydro.eaufrance.fr/';kind='station' if code else 'network'
    if url and (urlsplit(url).scheme not in ('http','https') or not urlsplit(url).netloc):url=''
    if previous!=url and previous:s.setdefault('source_api_url',previous)
    s.update(source_url=url,source_link_kind=kind)
    return s
