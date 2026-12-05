"""Read dated leads from the SEC's public Commission suspension index."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import re
from subprocess import run
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from lxml import html

from .calendar import session_bounds
from .research import timestamp
from .sec_us_share import ARCHIVES, USER_AGENT
from .transport import read_url


INDEX = f'https://{ARCHIVES}/enforcement-litigation/trading-suspensions'
EASTERN = ZoneInfo('America/New_York')
ORDER_TIME = r'(\d{1,2}:\d{2} [AP]M) ET on ([A-Z][a-z]+ \d{1,2}, \d{4})'


@dataclass(frozen=True)
class SuspensionLead:
    release: str
    published: datetime
    respondent: str
    order_url: str


@dataclass(frozen=True)
class SuspensionOrder:
    lead: SuspensionLead
    symbol: str
    cik: str
    starts_at: datetime
    through: datetime

    def known_restriction(self, *, symbol: str, cik: str, cutoff: datetime, execution_at: datetime) -> bool:
        """Match a known order covering the planned execution time."""
        if cutoff.utcoffset() is None or execution_at.utcoffset() is None or execution_at < cutoff:
            raise ValueError('Expected a dated cutoff and execution time at or after the cutoff')
        return (self.symbol == symbol and self.cik == cik and self.lead.published <= cutoff
                and self.starts_at <= execution_at <= self.through)


def parse_order_text(lead: SuspensionLead, text: str) -> SuspensionOrder:
    """Extract explicit ticker and effective dates from a single-issuer order."""
    normalized = ' '.join(text.split())
    release = lead.release.removeprefix('34-')
    if not re.search(rf'Release No\. {re.escape(release)}\s*/', normalized):
        raise ValueError('SEC order release does not match the index')
    symbols = set(re.findall(r'under the symbol [“"]([A-Z](?:[A-Z0-9.\-]*[A-Z0-9])?)\.?[”"]', normalized))
    ciks = set(re.findall(r'\bCIK No\. (\d{10})\b', normalized))
    ranges = re.findall(rf'period from {ORDER_TIME},? through {ORDER_TIME}', normalized)
    if len(symbols) != 1 or len(ciks) != 1 or len(ranges) != 1:
        raise ValueError('SEC order requires manual identity or effective-date review')
    start_clock, start_date, end_clock, end_date = ranges[0]
    starts_at = datetime.strptime(f'{start_date} {start_clock}', '%B %d, %Y %I:%M %p').replace(tzinfo=EASTERN)
    through = datetime.strptime(f'{end_date} {end_clock}', '%B %d, %Y %I:%M %p').replace(tzinfo=EASTERN)
    if through <= starts_at:
        raise ValueError('SEC suspension dates are out of sequence')
    return SuspensionOrder(lead, symbols.pop(), ciks.pop(), starts_at, through)


def parse_index(payload: bytes, year: int) -> list[SuspensionLead]:
    page = html.fromstring(payload)
    leads = []
    seen = set()
    if page.xpath('//*[contains(@class, "pager__item--next")]'):
        raise ValueError('SEC suspension results require additional pages')
    for row in page.xpath('//tr[contains(@class, "pr-list-page-row")]'):
        date_text, = row.xpath('.//time/@datetime')
        published = timestamp(date_text)
        releases = row.xpath('.//*[contains(@class, "view-table_subfield_release_number")]'
                             '//*[contains(@class, "view-table_subfield_value")]/text()')
        release, = (value.strip() for value in releases)
        link, = row.xpath('.//*[contains(@class, "release-view__respondents")]/a')
        url = urljoin(INDEX, link.attrib['href'])
        parsed = urlsplit(url)
        if (abs(published.year - year) > 1 or release in seen or parsed.scheme != 'https'
                or parsed.netloc != ARCHIVES or not parsed.path.startswith('/files/litigation/suspensions/')):
            raise ValueError('Unexpected SEC suspension index row')
        seen.add(release)
        leads.append(SuspensionLead(release, published, ' '.join(link.text_content().split()), url))
    if not leads:
        raise ValueError('SEC suspension index returned no interpretable orders')
    return leads


def fetch_index(year: int) -> list[SuspensionLead]:
    payload = read_url(f'{INDEX}?year={year:d}', hosts={ARCHIVES},
                       headers={'User-Agent': USER_AGENT}, limit=2_000_000)
    return parse_index(payload, year)


def fetch_orders(year: int) -> list[SuspensionOrder]:
    orders = []
    for lead in fetch_index(year):
        pdf = read_url(lead.order_url, hosts={ARCHIVES},
                       headers={'User-Agent': USER_AGENT}, limit=4_000_000)
        converted = run(['pdftotext', '-layout', '-', '-'], input=pdf,
                        capture_output=True, timeout=10)
        if converted.returncode:
            raise ValueError('SEC suspension PDF requires manual review')
        orders.append(parse_order_text(lead, converted.stdout.decode('utf-8')))
    return orders


def annotate_opening_restrictions(rows: list[dict], orders: list[SuspensionOrder]) -> list[dict]:
    by_issuer = {}
    for order in orders:
        by_issuer.setdefault((order.cik, order.symbol), []).append(order)
    opening_by_session = {day: session_bounds('XNYS', date.fromisoformat(day))[0]
                          for day in {row['entry_session'] for row in rows}}
    annotated = []
    for row in rows:
        opening = opening_by_session[row['entry_session']]
        cutoff = timestamp(row['cutoff'])
        restrictions = [
            {'source': order.lead.order_url,
             'published_at': order.lead.published.isoformat(),
             'known_at_cutoff': order.known_restriction(symbol=row['ticker'], cik=row['cik'],
                                                        cutoff=cutoff, execution_at=opening)}
            for order in by_issuer.get((row.get('cik'), row['ticker']), ())
            if order.starts_at <= opening <= order.through
        ]
        annotated.append(row | {'sec_opening_restrictions': restrictions})
    return annotated


def review_opening_restrictions(rows: list[dict], start: date, end: date) -> list[dict]:
    first_year = (start - timedelta(days=30)).year
    orders = [order for year in range(first_year, end.year + 1) for order in fetch_orders(year)]
    return annotate_opening_restrictions(rows, orders)
