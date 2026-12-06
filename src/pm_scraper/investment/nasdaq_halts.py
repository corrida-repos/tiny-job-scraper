"""Read published Nasdaq Trader halt notices without inferring unrestricted status."""

from dataclasses import dataclass
from datetime import date, datetime, time
from email.utils import parsedate_to_datetime
import re
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from .transport import read_url


HOST = 'www.nasdaqtrader.com'
FEED = f'https://{HOST}/rss.aspx?feed=tradehalts'
NAMESPACE = '{http://www.nasdaqtrader.com/}'
EASTERN = ZoneInfo('America/New_York')


@dataclass(frozen=True)
class HaltNotice:
    ticker: str
    market_code: str
    reason: str
    halt_at: datetime
    trade_resumes_at: datetime | None


def _session_time(day: date, clock: str) -> datetime:
    if not re.fullmatch(r'\d{2}:\d{2}:\d{2}(?: *\.\d{1,6})?', clock):
        raise ValueError('Malformed Nasdaq halt time')
    return datetime.combine(day, time.fromisoformat(clock.replace(' ', '')), EASTERN)


def parse_halt_feed(body: bytes, requested: date | None = None) -> tuple[datetime, list[HaltNotice]]:
    root = ElementTree.fromstring(body)
    channel = root.find('channel')
    if root.tag != 'rss' or channel is None or channel.findtext('description') != 'NASDAQ Trade Halts':
        raise ValueError('Unexpected Nasdaq halt feed document')
    count_text = channel.findtext(NAMESPACE + 'numItems', '')
    items = channel.findall('item')
    if not count_text.isdigit() or len(items) != int(count_text):
        raise ValueError('Nasdaq halt feed count does not match the delivered records')
    published = parsedate_to_datetime(channel.findtext('pubDate', ''))
    if published.utcoffset() is None:
        raise ValueError('Nasdaq halt feed publication time is missing its timezone')

    notices = []
    for item in items:
        def field(name):
            return item.findtext(NAMESPACE + name, '').strip()

        day = datetime.strptime(field('HaltDate'), '%m/%d/%Y').date()
        if requested is not None and day != requested:
            raise ValueError('Nasdaq halt feed contains a different halt date')
        ticker = field('IssueSymbol')
        market_code = field('Mkt' if requested is not None else 'Market')
        reason = field('ReasonCode')
        if (not re.fullmatch(r'[A-Z0-9][A-Z0-9. /-]{0,20}', ticker)
                or not re.fullmatch(r'[A-Z0-9]{1,10}', market_code) or not re.fullmatch(r'[A-Z0-9]{1,10}', reason)):
            raise ValueError('Malformed Nasdaq halt notice identity')
        halt = _session_time(day, field('HaltTime'))
        resume_text = field('ResumptionTradeTime')
        resume = None
        if resume_text:
            resume_day = datetime.strptime(field('ResumptionDate'), '%m/%d/%Y').date()
            resume = _session_time(resume_day, resume_text)
            if resume < halt:
                raise ValueError('Nasdaq halt resumption precedes the halt')
        notices.append(HaltNotice(ticker, market_code, reason, halt, resume))
    return published, notices


def read_halt_feed(requested: date | None = None) -> tuple[str, bytes]:
    url = FEED if requested is None else f'{FEED}&haltdate={requested:%m%d%Y}'
    return url, read_url(url, hosts={HOST}, limit=4_000_000, timeout=8)
