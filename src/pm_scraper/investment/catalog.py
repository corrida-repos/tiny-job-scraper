"""XTB Portugal's public organised-market shares, fractional rights and held ETFs."""
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from hashlib import sha256
import re
import subprocess
from urllib.parse import urljoin

from pm_scraper.htmlutil import document, norm
from .transport import read_url

DOCUMENTS = 'https://www.xtb.com/pt/especificacao-de-instrumentos/documentos'
ALLOWED = {'www.xtb.com', 'xas-new-cdn.xtb.com', 'xas-cdn.xtb.com'}
ROW = re.compile(
    r'(?P<symbol>[A-Z0-9][A-Z0-9._&-]*\.[A-Z]{2,3})(?P<marked>\*)?\s+'
    r'(?P<name>.+?)\s+(?P<isin>[A-Z]{2}[A-Z0-9]{9}\d)\s+(?P<currency>[A-Z]{3})\s+'
    r'(?:(?P<product>ETF|ETN|ETC)\s+)?'
    r'(?P<minimum>\d+(?:[.,]\d+)?)\s+(?P<minimum_currency>[A-Z]{3})\s+'
    r'(?:(?P<precision>0[.,]\d+)\s+)?(?:(?P<hours>\d\d:\d\d\s*-\s*\d\d:\d\d|-)\s+)?2.*'
)


@dataclass(frozen=True)
class Instrument:
    symbol: str
    name: str
    isin: str
    currency: str
    minimum: Decimal
    hours_cet: str
    close_only: bool
    fraction_step: Decimal | None = None
    fraction_minimum: Decimal | None = None
    minimum_currency: str | None = None


def current_document(index: str, as_of: date) -> tuple[date, str]:
    links = {}
    for link in document(index).xpath('//a[@href]'):
        label = norm(' '.join(link.itertext()))
        if 'instrumentos de mercado organizado' not in label or not re.search(r'\bomi\b', label):
            continue
        match = re.search(r'\b(\d{2})\.(\d{2})\.(\d{4})\b', label)
        if match:
            day, month, year = map(int, match.groups())
            effective = date(year, month, day)
            if effective <= as_of:
                url = urljoin(DOCUMENTS, link.get('href'))
                if effective in links and links[effective] != url:
                    raise ValueError('Conflicting effective OMI documents')
                links[effective] = url
    if not links:
        raise ValueError('Current OMI document could not be identified')
    latest = max(links)
    return latest, links[latest]


def parse_catalog(text: str, excluded=None, *, monitored_etfs=None) -> dict[str, Instrument]:
    instruments = {}
    sections = set()
    ambiguous = set()
    ambiguous_etfs = set()
    section = None
    for raw in text.splitlines():
        line = raw.strip()
        label = norm(line)
        if label == 'acoes':
            section = 'shares'
            sections.add(section)
        elif label == 'direitos fracionados relativos a acoes':
            section = 'fractions'
            sections.add(section)
        elif label == 'etf, etn, etc':
            section = 'funds' if monitored_etfs is not None else None
        elif label in {'direitos fracionarios relativos a etf, etn e etc',
                       'direitos fracionados relativos a etf, etn, etc'}:
            section = None
        if not section or not re.match(r'^[A-Z0-9][A-Z0-9._&-]*\.[A-Z]{2,3}\*?\s', line):
            continue
        row = ROW.fullmatch(line)
        if row is None:
            if excluded is not None and section != 'funds':
                excluded.append(line.split()[0].rstrip('*'))
            continue
        symbol, name, isin, currency, minimum, hours, precision = (
            row[k] for k in ('symbol', 'name', 'isin', 'currency', 'minimum', 'hours', 'precision')
        )
        restricted = bool(row['marked'] or 'fecho apenas' in norm(name) or 'suspens' in norm(name))
        minimum = Decimal(minimum.replace(',', '.'))
        if row['product'] != ('ETF' if section == 'funds' else None):
            continue
        if section in ('shares', 'funds'):
            listings, conflicts = (monitored_etfs, ambiguous_etfs) if section == 'funds' else (instruments, ambiguous)
            if symbol in listings or precision or symbol in conflicts:
                conflicts.add(symbol)
                listings.pop(symbol, None)
                if excluded is not None and section == 'shares':
                    excluded.append(symbol)
                continue
            listings[symbol] = Instrument(symbol, name, isin, currency, minimum, hours or '',
                                          restricted or hours in (None, '-'),
                                          minimum_currency=row['minimum_currency'])
        else:
            share = instruments.get(symbol)
            if share and (share.isin != isin or share.currency != currency or share.fraction_step is not None):
                instruments[symbol] = replace(share, fraction_minimum=None, fraction_step=None)
                if excluded is not None:
                    excluded.append(symbol)
                continue
            if share and precision and not restricted and row['minimum_currency'] == share.minimum_currency:
                instruments[symbol] = replace(share, fraction_minimum=minimum,
                                              fraction_step=Decimal(precision.replace(',', '.')))
    if sections != {'shares', 'fractions'} or not instruments:
        raise ValueError('Missing XTB share or fractional rights table')
    if monitored_etfs is not None:
        for symbol in monitored_etfs.keys() & (instruments.keys() | ambiguous):
            del monitored_etfs[symbol]
    return instruments


def fetch_catalog(as_of: date):
    effective, url = current_document(read_url(DOCUMENTS, hosts=ALLOWED).decode(), as_of)
    pdf = read_url(url, hosts=ALLOWED, limit=30_000_000)
    if not pdf.startswith(b'%PDF-'):
        raise ValueError('XTB specification was not a PDF')
    content = subprocess.run(['pdftotext', '-layout', '-', '-'], input=pdf,
                             capture_output=True, check=True, timeout=15).stdout.decode()
    excluded = []
    monitored_etfs = {}
    instruments = parse_catalog(content, excluded, monitored_etfs=monitored_etfs)
    if len(instruments) < 500 or len(excluded) > len(instruments) // 20:
        raise ValueError('XTB specification coverage is unexpectedly low')
    return {'effective': effective, 'url': url, 'sha256': sha256(pdf).hexdigest(),
            'instruments': instruments, 'monitored_etfs': monitored_etfs, 'excluded': sorted(set(excluded))}
