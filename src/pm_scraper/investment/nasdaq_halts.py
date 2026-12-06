"""Read published Nasdaq Trader halt notices without inferring unrestricted status."""

import argparse
from dataclasses import dataclass
from datetime import date, datetime, time
from email.utils import parsedate_to_datetime
from pathlib import Path
import re
from subprocess import TimeoutExpired, run
from time import sleep
from urllib.error import HTTPError, URLError
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from .calendar import sessions_between
from .envelope import write_private
from .transport import read_url


HOST = 'www.nasdaqtrader.com'
FEED = f'https://{HOST}/rss.aspx?feed=tradehalts'
NAMESPACE = '{http://www.nasdaqtrader.com/}'
EASTERN = ZoneInfo('America/New_York')
MARKET_CODES = {
    'XNAS': {'Q', 'NASDAQ'},
    'XNYS': {'N', 'NYSE'},
    'XASE': {'A', 'AMEX'},
    'ARCX': {'P', 'ARCA', 'NYSEARCA'},
}


@dataclass(frozen=True)
class HaltNotice:
    ticker: str
    market_code: str
    reason: str
    halt_at: datetime
    trade_resumes_at: datetime | None


def overlapping_halt_notices(
    notices: list[HaltNotice], ticker: str, exchange: str, start: datetime, end: datetime,
) -> list[HaltNotice]:
    """Find source-reported conflicts in a half-open execution window."""
    if start.utcoffset() is None or end.utcoffset() is None or end <= start:
        raise ValueError('Expected a dated Nasdaq halt review window')
    if exchange not in MARKET_CODES:
        raise ValueError('No verified Nasdaq market-code mapping for the primary exchange')
    return [notice for notice in notices
            if notice.ticker == ticker and notice.market_code in MARKET_CODES[exchange]
            and notice.halt_at < end and (notice.trade_resumes_at is None or start < notice.trade_resumes_at)]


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
        if (not re.fullmatch(r'[A-Z0-9][A-Z0-9. /=$#+-]{0,20}', ticker)
                or not re.fullmatch(r'[A-Z0-9]{1,10}', market_code)
                or not re.fullmatch(r'[A-Z0-9]{1,10}(?:/[A-Z0-9]{1,10})?', reason)):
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


def dated_halt_document(day: date) -> bytes:
    for attempt in range(2):
        try:
            _, body = read_halt_feed(day)
            parse_halt_feed(body, day)
            return body
        except HTTPError as error:
            if attempt or not (error.code == 429 or 500 <= error.code < 600):
                raise
        except (URLError, TimeoutError, ValueError, ElementTree.ParseError):
            if attempt:
                raise
        sleep(2)
    raise RuntimeError('Nasdaq dated halt fetch returned no document')


def main() -> int:
    parser = argparse.ArgumentParser(description='Archive validated Nasdaq halt XML for private research')
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--age-recipient', required=True)
    args = parser.parse_args()
    if not 0 <= (args.end - args.start).days <= 400 or not re.fullmatch(r'age1[0-9a-z]+', args.age_recipient):
        parser.error('Choose an ordered date interval up to 400 days and a public age recipient')
    args.output.mkdir(mode=0o700, exist_ok=True)
    if args.output.stat().st_mode & 0o077:
        parser.error('The halt archive directory must be owner-only')
    sessions = tuple(sessions_between('XNYS', args.start, args.end))
    gaps = []
    for day in sessions:
        path = args.output / f'{day.isoformat()}.xml.age'
        if path.is_file():
            continue
        try:
            body = dated_halt_document(day)
        except (OSError, ValueError, ElementTree.ParseError):
            gaps.append(day.isoformat())
        else:
            try:
                encrypted = run(['age', '-r', args.age_recipient], input=body,
                                capture_output=True, timeout=30, check=False)
                if encrypted.returncode:
                    raise ValueError('age could not seal the dated Nasdaq document')
                write_private(path, encrypted.stdout)
            except (OSError, TimeoutExpired, ValueError):
                print('Could not write an encrypted Nasdaq halt document.')
                return 1
        sleep(.35)
    print(f'Archived {len(sessions) - len(gaps)} of {len(sessions)} Nasdaq session documents.')
    if gaps:
        print(f'Unverified session dates: {", ".join(gaps)}')
    return int(bool(gaps) or not sessions)


if __name__ == '__main__':
    raise SystemExit(main())
