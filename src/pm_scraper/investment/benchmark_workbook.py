"""Read the issuer's German iShares DAX benchmark workbook for private research."""
from datetime import date
import re

from lxml import etree

from .portfolio import number

BENCHMARK_ISIN = 'DE0005933931'
BENCHMARK_SOURCE = 'https://www.ishares.com/de/privatanleger/de/produkte/251464/ishares-dax-ucits-etf-de-fund'
FUND = 'iShares Core DAX® UCITS ETF (DE)'
ROOT = '{urn:schemas-microsoft-com:office:spreadsheet}'
MONTHS = ('Jan', 'Feb', 'März', 'Apr', 'Mai', 'Juni', 'Juli', 'Aug', 'Sept', 'Okt', 'Nov', 'Dez')
NAV_DATE = re.compile(r'(\d{2})\.([A-Za-zä]+)\.?(\d{4})')
RETURN_DATE = re.compile(r'(?:Mo|Di|Mi|Do|Fr|Sa|So)\., (\d{2}) ([A-Za-zä]+)\.? (\d{4})')
LEVEL = re.compile(r'(?:\d+|\d{1,3}(?:\.\d{3})+),\d{2}')
MAX_WORKBOOK = 6_000_000


def rows(workbook, name):
    sheets = [sheet for sheet in workbook.findall(ROOT + 'Worksheet') if sheet.get(ROOT + 'Name') == name]
    if len(sheets) != 1:
        raise ValueError(f'Expected one {name} worksheet')
    return [[cell.text for cell in row.findall(f'{ROOT}Cell/{ROOT}Data')]
            for row in sheets[0].findall(f'{ROOT}Table/{ROOT}Row')]


def read_series(table, date_format):
    observations = {}
    for row in table:
        if len(row) < 2 or not (row[0] or row[1]):
            continue
        stamp, level = row[:2]
        parsed = date_format.fullmatch(stamp or '')
        if not parsed or not LEVEL.fullmatch(level or ''):
            raise ValueError('Malformed date or level in benchmark worksheet')
        day, month, year = parsed.groups()
        key = date(int(year), MONTHS.index(month) + 1, int(day)).isoformat()
        if key in observations:
            raise ValueError('Duplicate date in benchmark worksheet')
        observations[key] = number(level.replace('.', '').replace(',', '.'), above_zero=True)
    return observations


def read_benchmark_workbook(payload):
    if not payload or len(payload) > MAX_WORKBOOK:
        raise ValueError('Benchmark workbook is empty or exceeds size limit')
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    workbook = etree.fromstring(payload, parser=parser)
    if workbook.tag != ROOT + 'Workbook' or workbook.getroottree().docinfo.doctype:
        raise ValueError('Expected an iShares SpreadsheetML workbook')
    facts = {}
    for key, value, *_ in (row for row in rows(workbook, 'Eckdaten') if len(row) >= 2):
        if key in facts:
            raise ValueError('Duplicate issuer fact in benchmark workbook')
        facts[key] = value
    expected = {'ISIN': BENCHMARK_ISIN, 'Basiswährung': 'EUR', 'Währung der Reihe': 'EUR',
                'Gewinnverwendung': 'thesaurierend'}
    if any(facts.get(key) != value for key, value in expected.items()):
        raise ValueError('Benchmark workbook has the wrong ISIN, currency or distribution policy')
    nav = rows(workbook, 'Historische NAVs')
    total_return = rows(workbook, 'Gesamtrenditen')
    if not nav or nav[0] != ['Historische NAVs'] or not total_return or total_return[0][:2] != [None, FUND]:
        raise ValueError('Benchmark workbook is missing the fund NAV or EUR total-return header')
    nav_levels = read_series(nav[1:], NAV_DATE)
    fund_levels = read_series(total_return[1:], RETURN_DATE)
    common = nav_levels.keys() & fund_levels.keys()
    if not common:
        raise ValueError('Issuer NAV and total-return series have no matching dates')
    return {day: (nav_levels[day], fund_levels[day]) for day in sorted(common)}


def adjusted_open(raw_open, nav, total_return_level):
    """Apply the issuer's same-session NAV adjustment to the exchange opening print."""
    return raw_open * total_return_level / nav
