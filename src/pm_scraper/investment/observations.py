"""Capture exchange observations as they become available for prospective research."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import csv
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from io import StringIO
from pathlib import Path
import json
import os
import re
import sqlite3
from urllib.parse import urljoin
import zlib

from pm_scraper.htmlutil import document
from .benchmark_workbook import BENCHMARK_ISIN, BENCHMARK_SOURCE
from .calendar import last_sessions, session_bounds
from .execution_evidence import fetch_books, fetch_notices, fetch_routing_fees
from .firds import MAX_AGE, fetch_classifications
from .transport import read_url
from .xetra import parse_trades, session_file

INSTRUMENTS = 'https://www.cashmarket.deutsche-boerse.com/cash-en/trading/Tradable-Instruments-Xetra/'
REFERENCE_HOSTS = {'www.cashmarket.deutsche-boerse.com', 'cashmarket.deutsche-boerse.com'}
MOMENTUM_LOOKBACK = 126


def read_listings(payload, observed_at):
    rows = csv.reader(StringIO(payload.decode('utf-8-sig')), delimiter=';')
    if next(rows, []) != ['Market:', 'XETR']:
        raise ValueError('Unexpected Xetra instrument reference')
    date_row = next(rows, [])
    if len(date_row) != 2 or date_row[0] != 'Date Last Update:':
        raise ValueError('Missing Xetra instrument reference date')
    effective = datetime.strptime(date_row[1], '%d.%m.%Y').date()
    if not observed_at.date() - timedelta(days=4) <= effective <= observed_at.date():
        raise ValueError('Stale or future Xetra instrument reference')
    reference = []
    header = next(rows, [])
    required = {'ISIN', 'Currency', 'Instrument', 'Mnemonic', 'Instrument Type', 'MIC Code',
                'Product Status', 'Instrument Status', 'DisableOnBookTrading', 'First Trading Date',
                'Last Trading Date', 'Reporting Market', 'Primary Market MIC Code'}
    if not required <= set(header) or len(header) != len(set(header)):
        raise ValueError('Unexpected Xetra instrument columns')
    for values in rows:
        if not values:
            continue
        if len(values) != len(header):
            raise ValueError('Malformed Xetra instrument row')
        row = dict(zip(header, values))
        benchmark = row['ISIN'] == BENCHMARK_ISIN and row['Instrument Type'] == 'ETF'
        if ((row['Instrument Type'] != 'CS' and not benchmark) or row.get('Currency') != 'EUR'
                or row.get('MIC Code') != 'XETR' or not re.fullmatch(r'[A-Z]{2}[A-Z0-9]{9}\d', row['ISIN'])
                or not re.fullmatch(r'[A-Z0-9][A-Z0-9._&-]{0,31}', row['Mnemonic'])):
            continue
        first = date.fromisoformat(row['First Trading Date']) if row['First Trading Date'] else None
        last = date.fromisoformat(row['Last Trading Date']) if row['Last Trading Date'] else None
        active = (row['Product Status'] == row['Instrument Status'] == 'Active'
                  and row['DisableOnBookTrading'] == 'N' and first is not None
                  and first <= effective and (last is None or effective <= last))
        reference.append({'isin': row['ISIN'], 'ticker': row['Mnemonic'], 'name': row['Instrument'],
                          'active': active, 'first_trading_day': row['First Trading Date'],
                          'last_trading_day': row['Last Trading Date'], 'segment': row['Reporting Market'],
                          'primary_mic': row['Primary Market MIC Code'], 'instrument_type': row['Instrument Type'],
                          'cum_ex_indicator': row.get('CUM/EX Indicator', '').strip()})
    counts = Counter(row['isin'] for row in reference)
    tickers = Counter(row['ticker'] for row in reference)
    return effective, {row['isin']: row for row in reference if counts[row['isin']] == tickers[row['ticker']] == 1}


def fetch_listings():
    page = read_url(INSTRUMENTS, hosts=REFERENCE_HOSTS)
    links = {urljoin(INSTRUMENTS, href) for href in document(page).xpath('//a/@href')
             if href.endswith('/t7-xetr-allTradableInstruments.csv')}
    if len(links) != 1:
        raise ValueError('Xetra instrument file could not be identified')
    source, = links
    return source, read_url(source, hosts=REFERENCE_HOSTS, limit=12_000_000)


def archived_classifications(path, before):
    if Path(path).exists():
        with closing(sqlite3.connect(path)) as db:
            if db.execute("SELECT 1 FROM sqlite_schema WHERE name = 'research_market_observations'").fetchone():
                rows = db.execute(
                    "SELECT payload FROM research_market_observations "
                    "WHERE exchange = 'XETR' ORDER BY session_date DESC LIMIT 1").fetchone()
                if rows:
                    bundle = json.loads(zlib.decompress(rows[0])).get('execution_evidence', {}).get('classifications')
                    if bundle:
                        age = before.date() - date.fromisoformat(bundle['published_date'])
                        if timedelta(0) <= age < MAX_AGE:
                            return bundle
    return fetch_classifications()


def archive_session(path, cutoff):
    """Write one immutable, dated sample into the encrypted report's SQLite state."""
    # A completed session's evidence is immutable. Weekends and retries can
    # reuse it without downloading the delayed exchange files again.
    expected = last_sessions('XETR', cutoff.date() - timedelta(days=1), 1)[-1]
    if Path(path).exists():
        with closing(sqlite3.connect(path)) as db:
            if db.execute("SELECT 1 FROM sqlite_schema WHERE name = 'research_market_observations'").fetchone():
                stored = db.execute(
                    "SELECT payload FROM research_market_observations WHERE exchange = 'XETR' AND session_date = ?",
                    (str(expected),)).fetchone()
                if stored:
                    sessions, = db.execute(
                        "SELECT COUNT(*) FROM research_market_observations WHERE exchange = 'XETR'").fetchone()
                    evidence = json.loads(zlib.decompress(stored[0])).get('execution_evidence', {})
                    return sessions, {label for label, item in evidence.items() if item is not None}
    listing_source, listing_payload = fetch_listings()
    listing_observed = datetime.now(timezone.utc)
    effective, listings = read_listings(listing_payload, listing_observed)
    benchmark = listings.pop(BENCHMARK_ISIN, None)
    if not listings:
        raise ValueError('No valid Xetra listings')
    day, price_source, payload = session_file(cutoff)
    if day != expected:
        raise ValueError('The latest regular Xetra session file is unavailable')
    segments = {isin: listing['segment'] for isin, listing in listings.items()}
    if benchmark and benchmark['active']:
        segments[BENCHMARK_ISIN] = benchmark['segment']
    market_hours = session_bounds('XETR', day)
    prices = parse_trades(payload, day, cutoff, segments, session_bars=True,
                          regular_session=market_hours, segments=segments)
    benchmark_price = prices.pop(BENCHMARK_ISIN, None)
    if not prices:
        raise ValueError('No Xetra prices matched the listing file')
    observed = datetime.now(timezone.utc)
    snapshot = {'schema_version': 2, 'exchange': 'XETR', 'currency': 'EUR',
                'observed_at': observed.isoformat(), 'listing_observed_at': listing_observed.isoformat(),
                'price_cutoff': cutoff.isoformat(),
                'listing_effective_date': effective.isoformat(), 'price_session': day.isoformat(),
                'listing_source': listing_source, 'listing_sha256': sha256(listing_payload).hexdigest(),
                'price_source': price_source, 'price_sha256': sha256(payload).hexdigest(),
                'listings': listings, 'prices': prices,
                'regular_session': [point.isoformat() for point in market_hours],
                'benchmark': {'isin': BENCHMARK_ISIN, 'source': BENCHMARK_SOURCE, 'listing': benchmark,
                              'observed_price_bar': benchmark_price}}
    segments = {isin: listings[isin]['segment'] for isin in prices}
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = {'order_book': pool.submit(fetch_books, day, cutoff, segments),
                 'commission': pool.submit(fetch_routing_fees),
                 'notices': pool.submit(fetch_notices),
                 'classifications': pool.submit(archived_classifications, path, cutoff)}
        evidence = {}
        for label, task in tasks.items():
            try:
                evidence[label] = task.result()
            except Exception:
                evidence[label] = None
    snapshot['execution_evidence'] = evidence
    snapshot['recorded_at'] = datetime.now(timezone.utc).isoformat()
    encoded = zlib.compress(json.dumps(snapshot, default=str, sort_keys=True).encode())
    with closing(sqlite3.connect(path)) as database, database:
        database.execute('''CREATE TABLE IF NOT EXISTS research_market_observations (
            exchange TEXT NOT NULL, session_date TEXT NOT NULL, observed_at TEXT NOT NULL,
            payload BLOB NOT NULL, PRIMARY KEY (exchange, session_date)
        )''')
        inserted = database.execute('INSERT OR IGNORE INTO research_market_observations VALUES (?, ?, ?, ?)',
                                    ('XETR', day.isoformat(), observed.isoformat(), encoded))
        count, = database.execute('SELECT COUNT(*) FROM research_market_observations WHERE exchange = ?',
                                  ('XETR',)).fetchone()
        if inserted.rowcount == 0:
            previous, = database.execute(
                'SELECT payload FROM research_market_observations WHERE exchange = ? AND session_date = ?',
                ('XETR', day.isoformat())).fetchone()
            evidence = json.loads(zlib.decompress(previous)).get('execution_evidence', {})
        return count, {label for label, item in evidence.items() if item is not None}


def archive_coverage(path, before):
    """Report which dated exchange inputs are present before a report date."""
    expected = last_sessions('XETR', before - timedelta(days=1), MOMENTUM_LOOKBACK + 1)
    first, last = expected[0], expected[-1]
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as database:
        rows = {}
        if database.execute("SELECT 1 FROM sqlite_schema WHERE name = 'research_market_observations'").fetchone():
            rows = dict(database.execute(
                "SELECT session_date, payload FROM research_market_observations "
                "WHERE exchange = 'XETR' AND session_date BETWEEN ? AND ?",
                (str(first), str(last))))
    streak = 0
    streak_open = True
    gaps = {}
    counts = dict.fromkeys(('benchmark_open', 'opening_book', 'commission', 'notices', 'classifications'), 0)
    for day in reversed(expected):
        key = str(day)
        if key not in rows:
            gaps[key] = ['missing_session']
            streak_open = False
            continue
        snapshot = json.loads(zlib.decompress(rows[key]))
        benchmark = snapshot.get('benchmark') or {}
        bar = benchmark.get('observed_price_bar') or {}
        listing = benchmark.get('listing') or {}
        evidence = snapshot.get('execution_evidence') or {}
        benchmark_open = False
        if snapshot.get('schema_version') == 2 and bar.get('venue') and bar['venue'] == listing.get('segment'):
            regular_open, close = session_bounds('XETR', day)
            try:
                opened = datetime.fromisoformat(bar['opened_at'])
                benchmark_open = regular_open <= opened <= min(close, regular_open + timedelta(minutes=5))
            except (KeyError, TypeError, ValueError):
                pass
        available = {'benchmark_open': benchmark_open,
                     'opening_book': bool((evidence.get('order_book') or {}).get('opening')),
                     **{field: bool(evidence.get(field)) for field in ('commission', 'notices', 'classifications')}}
        missing = [field for field, present in available.items() if not present]
        if missing:
            gaps[key] = missing
        for field in available:
            counts[field] += int(available[field])
        streak_open = streak_open and benchmark_open
        if streak_open:
            streak += 1
    return {'latest_expected': str(last), 'required_sessions': len(expected), 'archived_sessions': len(rows),
            'consecutive_benchmark_opens': streak, 'available': counts, 'gaps': gaps}


def read_market_archive(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as database:
        rows = database.execute('SELECT payload FROM research_market_observations ORDER BY exchange, session_date')
        for payload, in rows:
            yield zlib.decompress(payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path, help='Private, decrypted runtime-state SQLite file')
    parser.add_argument('--output', type=Path, required=True, help='Private JSONL export or coverage JSON')
    parser.add_argument('--coverage-as-of', type=date.fromisoformat, help='YYYY-MM-DD report date for archive coverage')
    args = parser.parse_args()
    descriptor = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, 'wb') as stream:
        if args.coverage_as_of:
            stream.write((json.dumps(archive_coverage(args.database, args.coverage_as_of), indent=2) + '\n').encode())
        else:
            for payload in read_market_archive(args.database):
                stream.write(payload + b'\n')


if __name__ == '__main__':
    main()
