"""Public ESMA equity reference evidence for fully paid Xetra common shares."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import re
from time import monotonic
from urllib.parse import urlencode
from zipfile import ZipFile

from lxml import etree

from .research import timestamp
from .transport import read_url
from .xetra import ON_BOOK

INDEX_HOST = 'registers.esma.europa.eu'
FILES_HOST = 'firds.esma.europa.eu'
INDEX = f'https://{INDEX_HOST}/solr/esma_registers_firds_files/select?' + urlencode({
    'q': 'file_name:FULINS_E_*', 'sort': 'publication_date desc,file_name asc',
    'fl': 'file_name,publication_date,download_link', 'rows': 12, 'wt': 'json',
})
NAME = re.compile(r'FULINS_E_(\d{8})_(\d{2})of(\d{2})\.zip')
ISIN = re.compile(r'[A-Z]{2}[A-Z0-9]{9}\d')
LEI = re.compile(r'[A-Z0-9]{18}\d{2}')
CFI = re.compile(r'ES[A-Z]UF[A-Z]')
XML = '{urn:iso:std:iso:20022:tech:xsd:auth.017.001.02}'
HEADER = '{urn:iso:std:iso:20022:tech:xsd:head.001.001.01}'
MAX_AGE = timedelta(days=7)


def equity_files(index, now):
    dates = {}
    for row in index['response']['docs']:
        name = row['file_name']
        match = NAME.fullmatch(name)
        if not match:
            continue
        published = timestamp(row['publication_date'])
        if not now.date() - MAX_AGE <= published.date() <= now.date() or published > now:
            continue
        if match[1] != published.strftime('%Y%m%d'):
            raise ValueError('FIRDS filename and index date disagree')
        url = f'https://{FILES_HOST}/firds/{name}'
        if row['download_link'] != url:
            raise ValueError('FIRDS equity file uses an unexpected source')
        dates.setdefault(published.date(), []).append((name, url, int(match[2]), int(match[3])))
    if not dates:
        raise ValueError('No recent FIRDS equity files')
    day = max(dates)
    parts = sorted(dates[day])
    if not 1 <= len(parts) <= 4 or [(part, total) for _, _, part, total in parts] != [
            (number, len(parts)) for number in range(1, len(parts) + 1)]:
        raise ValueError('FIRDS equity release is missing a part')
    return day, parts


def read_equities(payload, name, day, cutoff, deadline):
    rows = {}
    header = {}
    with ZipFile(BytesIO(payload)) as archive:
        entries = archive.infolist()
        if (len(entries) != 1 or entries[0].filename != name.removesuffix('.zip') + '.xml'
                or not 0 < entries[0].file_size <= 425_000_000):
            raise ValueError('Unexpected FIRDS equity ZIP content')
        with archive.open(entries[0]) as stream:
            tags = (XML + 'RefData', HEADER + 'BizMsgIdr', HEADER + 'CreDt')
            for i, (_, node) in enumerate(etree.iterparse(
                    stream, events=('end',), tag=tags, resolve_entities=False, no_network=True)):
                if i % 2048 == 0 and monotonic() > deadline:
                    raise TimeoutError('FIRDS equity extraction exceeded its time budget')
                if node.tag != XML + 'RefData':
                    header[node.tag] = node.text
                    continue
                venue = node.findtext(f'{XML}TradgVnRltdAttrbts/{XML}Id')
                if venue in ON_BOOK:
                    general = node.find(XML + 'FinInstrmGnlAttrbts')
                    isin = general.findtext(XML + 'Id')
                    if ISIN.fullmatch(isin or ''):
                        key = f'{venue}:{isin}'
                        row = {'cfi': general.findtext(XML + 'ClssfctnTp'), 'issuer_lei': node.findtext(XML + 'Issr'),
                               'currency': general.findtext(XML + 'NtnlCcy'),
                               'first_trading_at': node.findtext(f'{XML}TradgVnRltdAttrbts/{XML}FrstTradDt'),
                               'termination_at': node.findtext(f'{XML}TradgVnRltdAttrbts/{XML}TermntnDt')}
                        rows[key] = row if key not in rows or rows[key] == row else None
                node.clear()
                parent = node.getparent()
                while node.getprevious() is not None:
                    del parent[0]
    created = timestamp(header[HEADER + 'CreDt'])
    if (header[HEADER + 'BizMsgIdr'] != name.removesuffix('.zip') or created.date() != day
            or created > cutoff):
        raise ValueError('FIRDS equity header does not match the release date')
    return rows


def fetch_classifications():
    now = datetime.now(timezone.utc)
    payload = read_url(INDEX, hosts={INDEX_HOST}, limit=150_000, timeout=6)
    day, parts = equity_files(json.loads(payload), now)
    deadline = monotonic() + 28

    def load(part):
        name, url, _, _ = part
        data = read_url(url, hosts={FILES_HOST}, limit=20_000_000, timeout=8)
        return {'source': url, 'sha256': sha256(data).hexdigest()}, read_equities(data, name, day, now, deadline)

    merged = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(load, parts))
    for _, rows in results:
        for key, row in rows.items():
            merged[key] = row if key not in merged or merged[key] == row else None
    if not merged:
        raise ValueError('FIRDS equity release has no Xetra classifications')
    return {'published_date': str(day), 'observed_at': datetime.now(timezone.utc).isoformat(),
            'files': [source for source, _ in results], 'rows': merged}


def verified_classification(bundle, isin, segment, cutoff):
    published = date.fromisoformat(bundle['published_date'])
    observed = timestamp(bundle['observed_at'])
    row = bundle['rows'][f'{segment}:{isin}']
    if (segment not in ON_BOOK or row is None or
            not cutoff.date() - MAX_AGE <= published <= observed.date() or observed > cutoff or
            row['currency'] != 'EUR' or not CFI.fullmatch(row['cfi'] or '') or not LEI.fullmatch(row['issuer_lei'] or '') or
            timestamp(row['first_trading_at']) > cutoff or
            (row['termination_at'] and timestamp(row['termination_at']) <= cutoff)):
        raise ValueError('FIRDS does not confirm a fully paid unrestricted common share')
    return row
