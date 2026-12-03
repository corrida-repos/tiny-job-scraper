"""Public delayed Xetra on-book trades for EUR portfolio references."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
import gzip
from io import BytesIO
import json
import re

from .portfolio import number
from .research import timestamp
from .transport import read_url

ORIGIN = 'https://mfs.deutsche-boerse.com'
HOSTS = {'mfs.deutsche-boerse.com'}
# The official file service redirects file bytes to its signed Cloud Storage URL.
DOWNLOAD_HOSTS = HOSTS | {'storage.googleapis.com'}
INDEX = ORIGIN + '/api/DETR-posttrade'
DAILY = re.compile(r'DETR-posttrade-daily-(\d{4}-\d{2}-\d{2})\.json\.gz')
DAILY_INDEX = re.compile(r'DETR-posttrade-(\d{4})-daily-(\d{2}-\d{2})\.json\.gz')
ON_BOOK = {'XETA', 'XETB', 'XETS'}
# Keep ordinary and algorithmic on-book trades.
TRADE_FLAGS = {'ALGO'}


def daily_file(index, cutoff):
    names = index['CurrentFiles']
    if index['SourcePrefix'] != 'DETR-posttrade' or not isinstance(names, list):
        raise ValueError('Unexpected Xetra file index')
    choices = []
    for name in names:
        if not isinstance(name, str):
            continue
        canonical = DAILY.fullmatch(name)
        indexed = DAILY_INDEX.fullmatch(name)
        if not (canonical or indexed):
            continue
        try:
            day = date.fromisoformat(canonical[1] if canonical else f'{indexed[1]}-{indexed[2]}')
        except ValueError:
            continue
        if cutoff.date() - timedelta(days=4) <= day < cutoff.date():
            # The index also publishes year-first names, but the download route expects daily-first.
            choices.append(day)
    if not choices:
        raise ValueError('No recent completed Xetra trading file')
    day = max(choices)
    return day, f'DETR-posttrade-daily-{day}.json.gz'


def parse_trades(payload, day, cutoff, isins, *, session_bars=False, regular_session=None, segments=None):
    trades = defaultdict(dict)
    corrections = defaultdict(set)
    read_bytes = 0
    published_by = cutoff - timedelta(minutes=15)
    with gzip.GzipFile(fileobj=BytesIO(payload)) as stream:
        while raw := stream.readline(4097):
            read_bytes += len(raw)
            if len(raw) > 4096 or read_bytes > 240_000_000:
                raise ValueError('Xetra file exceeds extraction limits')
            row = json.loads(raw, parse_float=Decimal)
            isin = row.get('instrumentIdentificationCode')
            venue = row.get('venueOfExecution')
            if isin not in isins or venue not in ON_BOOK or (segments is not None and segments.get(isin) != venue):
                continue
            if (row.get('priceCurrency') != 'EUR' or row.get('priceNotation') != 'MONE'
                    or row.get('tradingSystem') != 'CLOB'):
                continue
            trade_id = row.get('transactionIdentificationCode')
            if not isinstance(trade_id, str) or not trade_id:
                continue
            quote_time = row.get('tradingDateAndTime')
            publish_time = row.get('publicationDateAndTime')
            try:
                traded = timestamp(quote_time)
                published = timestamp(publish_time)
            except (ValueError, TypeError):
                continue
            if not (quote_time.endswith('Z') and publish_time.endswith('Z')
                    and traded.date() == day and traded <= published <= published_by):
                continue
            flags = set((row.get('flags') or '').replace(',', ' ').split())
            key = venue, trade_id
            if flags & {'CANC', 'AMND'}:
                corrections[isin].add(key)
            if flags - TRADE_FLAGS:
                continue
            if regular_session and not regular_session[0] <= traded <= regular_session[1]:
                continue
            try:
                price = number(row['price'], above_zero=True)
                quantity = number(row['quantity'], above_zero=True)
            except (KeyError, ValueError, TypeError, ArithmeticError):
                continue
            trade = traded, quote_time, price, quantity, venue
            if key in trades[isin] and trades[isin][key] != trade:
                corrections[isin].add(key)
            trades[isin][key] = trade
    latest = {}
    for isin, rows in trades.items():
        remaining = rows.keys() - corrections[isin]
        if remaining:
            executions = [rows[trade_id] for trade_id in remaining]
            close_time, quoted_at, price, _, venue = max(executions)
            if session_bars and any(trade[0] == close_time and trade[2] != price for trade in executions):
                continue
            latest[isin] = {'price_eur': price, 'quoted_at': quoted_at}
            if session_bars:
                open_time, opened_at, opening_price, _, _ = min(executions)
                opening_trades = [trade for trade in executions if trade[0] == open_time]
                if any(trade[2] != opening_price for trade in opening_trades):
                    del latest[isin]
                    continue
                latest[isin].update(open_price_eur=opening_price, opened_at=opened_at, venue=venue,
                                    opening_volume=sum(trade[3] for trade in opening_trades),
                                    volume=sum(trade[3] for trade in executions))
    return latest


def session_file(cutoff):
    index = json.loads(read_url(INDEX, hosts=HOSTS, limit=1_000_000, timeout=6))
    day, name = daily_file(index, cutoff)
    source = ORIGIN + '/api/download/' + name
    payload = read_url(source, hosts=DOWNLOAD_HOSTS, limit=36_000_000, timeout=8)
    return day, source, payload


def fetch_references(cutoff, isins):
    day, _, payload = session_file(cutoff)
    return parse_trades(payload, day, cutoff, isins)
