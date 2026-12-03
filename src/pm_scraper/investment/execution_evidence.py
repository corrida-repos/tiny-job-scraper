"""Public execution evidence for Xetra research."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from gzip import GzipFile
from hashlib import sha256
from io import BytesIO
import json
import re
from time import monotonic
from urllib.parse import urljoin
from zoneinfo import ZoneInfo
import zlib

from pm_scraper.htmlutil import document
from .calendar import last_sessions, session_bounds
from .portfolio import number
from .research import timestamp
from .transport import read_url
from .xetra import DOWNLOAD_HOSTS, HOSTS, ON_BOOK, ORIGIN

IBKR_FEES = 'https://www.interactivebrokers.ie/en/pricing/commissions-stocks.php'
NEWS_HOST = 'www.cashmarket.deutsche-boerse.com'
NEWS = ('https://' + NEWS_HOST + '/cash-en/Stay-Informed/newsroom/Xetra-Frankfurt-Newsboard'
        '/4091644!search?query=XETR%3A')
BOOK_FILE = re.compile(r'DETR-pretrade-(\d{4}-\d{2}-\d{2})T(\d{2})_(\d{2})\.json\.gz')


def text(node):
    return ' '.join(node.text_content().split())


def direct_routing_fees(payload):
    headings = document(payload).xpath('//h3[normalize-space(.)="Germany"]')
    if len(headings) != 1:
        raise ValueError('Germany commission section unavailable')
    tables = headings[0].xpath('./following-sibling::*[1]//table')
    if len(tables) != 1:
        raise ValueError('Germany commission table unavailable')
    rows = [[text(cell) for cell in row.xpath('./th|./td')] for row in tables[0].xpath('.//tr')]
    columns = [i for i, label in enumerate(rows[0]) if re.fullmatch(r'Fixed - Direct Routing\d*', label)]
    if len(columns) != 1:
        raise ValueError('Direct routing commission column unavailable')
    col, = columns
    minimum, = [row[col] for row in rows if row and row[0] == 'Minimum per order (shares)']
    maximum, = [row[col] for row in rows if row and row[0] == 'Maximum per order (shares)']
    venue_fees, = [row[col] for row in rows if row and row[0].startswith('Third Party Fees')]
    minimum_field = re.fullmatch(r'EUR (\d+(?:\.\d+)?)', minimum)
    rate_field = re.fullmatch(r'(\d+(?:\.\d+)?)% of Trade Value', rows[1][col])
    if not minimum_field or not rate_field or maximum != 'None' or venue_fees != 'None':
        raise ValueError('Unsupported direct routing commission structure')
    return {'commission': str(Decimal(rate_field[1]) / 100), 'minimum_eur': minimum_field[1],
            'type': 'IBKR Germany fixed direct routing, whole shares'}


def fetch_routing_fees():
    payload = read_url(IBKR_FEES, hosts={'www.interactivebrokers.ie'}, timeout=6)
    return {**direct_routing_fees(payload), 'source': IBKR_FEES, 'sha256': sha256(payload).hexdigest(),
            'observed_at': datetime.now(timezone.utc).isoformat()}


def book_file(index, day, end, *, window=15):
    if index['SourcePrefix'] != 'DETR-pretrade' or not isinstance(index['CurrentFiles'], list):
        raise ValueError('Unexpected Xetra order-book index')
    choices = []
    for name in index['CurrentFiles']:
        match = BOOK_FILE.fullmatch(name) if isinstance(name, str) else None
        if not match or match[1] != day.isoformat():
            continue
        minute = datetime.combine(day, datetime.min.time(), timezone.utc).replace(
            hour=int(match[2]), minute=int(match[3]))
        if end - timedelta(minutes=window) <= minute < end:
            choices.append((minute, name))
    if not choices:
        raise ValueError('No Xetra order-book file in the requested session window')
    return max(choices)


BOOK_ID = re.compile(rb'"instrumentIdentificationCode"\s*:\s*"([A-Z0-9]{12})"')
BOOK_LINE_LIMIT = 16_384


def book_lines(payload, limit):
    """Stream complete records from a possibly truncated delayed gzip file."""
    pending = b''
    deadline = monotonic() + 16
    with GzipFile(fileobj=BytesIO(payload)) as stream:
        while limit and monotonic() < deadline:
            try:
                chunk = stream.read1(min(limit, 262_144))
            except EOFError:
                return
            if not chunk:
                if pending:
                    yield pending
                return
            limit -= len(chunk)
            *lines, pending = (pending + chunk).split(b'\n')
            if len(pending) > BOOK_LINE_LIMIT:
                raise ValueError('Xetra order-book row exceeds extraction limits')
            yield from lines


def parse_books(payload, minute, cutoff, segments, *, uncompressed_limit=32_000_000):
    """Select the first usable book per listing from a bounded gzip prefix."""
    books = {}
    remaining = {isin.encode() for isin in segments}
    for raw in book_lines(payload, uncompressed_limit):
        if len(raw) > BOOK_LINE_LIMIT:
            raise ValueError('Xetra order-book row exceeds extraction limits')
        match = BOOK_ID.search(raw)
        if not match or match[1] not in remaining:
            continue
        row = json.loads(raw, parse_float=Decimal)
        isin = row.get('instrumentIdentificationCode')
        venue = row.get('venue')
        if (isin in books or venue not in ON_BOOK or segments.get(isin) != venue
                or row.get('priceCurrency') != 'EUR' or row.get('priceNotation') != 'MONE'
                or row.get('tradingSystem') != 'CLOB' or row.get('tradingSystemPhase') != 'COTR'):
            continue
        try:
            published = timestamp(row['publicationDateAndTime'])
            if not (minute <= published < minute + timedelta(minutes=1)
                    and published <= cutoff - timedelta(minutes=15)):
                continue
            bids, asks = row['side']['BUYI'], row['side']['SELL']
            bid, bid_qty = max((number(r['price'], above_zero=True), number(r['quantity'], above_zero=True))
                               for r in bids)
            ask, ask_qty = min((number(r['price'], above_zero=True), number(r['quantity'], above_zero=True))
                               for r in asks)
            if bid >= ask:
                continue
        except (KeyError, ValueError, TypeError, ArithmeticError):
            continue
        books[isin] = {'venue': venue, 'quoted_at': row['publicationDateAndTime'],
                       'bid_eur': bid, 'ask_eur': ask, 'bid_quantity': bid_qty, 'ask_quantity': ask_qty,
                       'half_spread': (ask - bid) / (ask + bid)}
        remaining.discard(isin.encode())
        if not remaining:
            break
    return books


def fetch_books(day, cutoff, segments):
    opened, closed = session_bounds('XETR', day)
    index = json.loads(read_url(ORIGIN + '/api/DETR-pretrade', hosts=HOSTS, limit=1_000_000, timeout=6))

    def capture(end, window, limit):
        minute, name = book_file(index, day, end, window=window)
        source = ORIGIN + '/api/download/' + name
        # A minute file can expand to gigabytes. Collect the first bounded sample.
        payload = read_url(source, hosts=DOWNLOAD_HOSTS, limit=limit, timeout=8, prefix=True)
        books = parse_books(payload, minute, cutoff, segments, uncompressed_limit=16 * limit)
        if not books:
            raise ValueError('No usable Xetra order-book observations')
        return {'source': source, 'compressed_prefix_sha256': sha256(payload).hexdigest(),
                'compressed_prefix_bytes': len(payload), 'minute': minute.isoformat(), 'books': books}

    samples = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = {'opening': pool.submit(capture, opened + timedelta(minutes=5), 5, 96_000_000),
                 'closing': pool.submit(capture, closed, 15, 2_000_000)}
        for label, task in tasks.items():
            try:
                samples[label] = task.result()
            except (OSError, ValueError, zlib.error):
                continue
    if not samples:
        raise ValueError('No usable Xetra book samples')
    return samples


def opening_quote(snapshot, symbol, day):
    sample = snapshot['execution_evidence']['order_book']['opening']
    book = sample['books'][symbol]
    quoted = timestamp(book['quoted_at'])
    minute = timestamp(sample['minute'])
    regular_open, regular_close = session_bounds('XETR', day)
    opening_limit = min(regular_close, regular_open + timedelta(minutes=5))
    if (book['venue'] != snapshot['listings'][symbol]['segment']
            or not minute <= quoted < minute + timedelta(minutes=1)
            or not regular_open <= quoted <= opening_limit
            or quoted > timestamp(snapshot['price_cutoff']) - timedelta(minutes=15)):
        raise ValueError('Opening book does not match the archived session and segment')
    raw = snapshot['prices'][symbol]
    if (raw.get('venue') != book['venue']
            or not regular_open <= timestamp(raw['opened_at']) <= opening_limit):
        raise ValueError('Opening print is outside the regular opening window')
    price = number(raw['open_price_eur'], above_zero=True)
    bid = number(book['bid_eur'], above_zero=True)
    ask = number(book['ask_eur'], above_zero=True)
    if bid >= ask:
        raise ValueError('Opening book is crossed or locked')
    return {'source': sample['source'], 'quoted_at': quoted.isoformat(),
            'bid_quantity': str(number(book['bid_quantity'], above_zero=True)),
            'ask_quantity': str(number(book['ask_quantity'], above_zero=True)),
            'observed_half_spread': str((ask - bid) / (ask + bid)),
            'observed_open_to_mid_move': str(abs((bid + ask) / 2 - price) / price)}


OPENING_COST_LOOKBACK = 5


def decision_order_terms(terms, snapshots, symbol, cutoff):
    """Raise modeled spread and slippage to conservative, prior-session floors."""
    checked = timestamp(terms['available_at'])
    required = last_sessions('XETR', cutoff.date() - timedelta(days=1), OPENING_COST_LOOKBACK)
    if checked > cutoff or len(required) != OPENING_COST_LOOKBACK:
        raise ValueError('Model costs were unavailable at the decision cutoff')

    history = []
    for day in required:
        snapshot = snapshots[day]
        recorded = timestamp(snapshot['recorded_at'])
        if recorded > cutoff:
            raise ValueError('Opening sample arrived after the decision cutoff')
        checked = max(checked, recorded)
        history.append(opening_quote(snapshot, symbol, day))

    floors = {'half_spread': max(number(book['observed_half_spread']) for book in history),
              'slippage': max(number(book['observed_open_to_mid_move']) for book in history)}
    reviewed = {**terms, 'available_at': checked.isoformat(),
                'opening_cost_sources': [book['source'] for book in history],
                'opening_cost_sessions': [str(day) for day in required]}
    for side in ('buy_costs', 'sell_costs'):
        costs = terms[side]
        reviewed[side] = {**costs, **{name: str(max(number(costs[name]), floor)) for name, floor in floors.items()}}
    return reviewed


def fetch_notices():
    payload = read_url(NEWS, hosts={NEWS_HOST}, timeout=6)
    observed = datetime.now(timezone.utc)
    notices = []
    for link in document(payload).xpath('//a[contains(@class,"teasable-search-result-link")]'):
        titles = link.xpath('.//*[contains(@class,"search-result-description")]')
        dates = link.xpath('.//*[contains(@class,"search-result-date")]')
        if len(titles) != 1 or len(dates) != 1 or not link.get('href'):
            continue
        title = text(titles[0])
        if not title.startswith('XETR:'):
            continue
        stamp, zone = text(dates[0]).rsplit(' ', 1)
        published = datetime.strptime(stamp, '%b %d, %Y %I:%M:%S %p').replace(tzinfo=ZoneInfo('Europe/Berlin'))
        if published.tzname() != zone or published > observed:
            continue
        href = urljoin(NEWS, link.get('href'))
        if not href.startswith('https://' + NEWS_HOST + '/cash-en/Stay-Informed/newsroom/Xetra-Frankfurt-Newsboard/'):
            continue
        notices.append({'title': title, 'published_at': published.isoformat(), 'source': href})
    if not notices:
        raise ValueError('No Xetra notice evidence found')
    return {'source': NEWS, 'sha256': sha256(payload).hexdigest(),
            'observed_at': observed.isoformat(), 'notices': notices}
