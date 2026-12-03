"""Collect a bounded batch of US market sessions in an encrypted research packet."""

import argparse
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile, ZIP_DEFLATED

from pm_scraper.actions_runner import key_bytes
from .calendar import sessions_between
from .envelope import encrypt_payload, write_private
from .massive_check import HOST, NEW_YORK, request_payload, results


DOMAIN = b'corrida-massive-grouped-archive-v1'
LISTINGS_DOMAIN = b'corrida-massive-listings-archive-v1'
MAX_PACKET_BYTES = 60_000_000
MAX_SESSION_BYTES = 4_000_000
PARAMS = {'adjusted': 'false', 'include_otc': 'false'}
LISTINGS_PATH = '/v3/reference/tickers'
LISTINGS_PARAMS = {'market': 'stocks', 'locale': 'us', 'type': 'CS', 'active': 'true',
                   'limit': '1000', 'sort': 'ticker', 'order': 'asc'}
MAX_LISTING_PAGES = 12


def validate_session(payload: bytes, session: date) -> None:
    report = json.loads(payload)
    if report.get('status') != 'OK' or report.get('adjusted') is not False:
        raise ValueError('Massive did not return unadjusted daily prices')
    rows = results(report)
    if report.get('resultsCount') != len(rows):
        raise ValueError('Massive reported an incomplete daily packet')
    seen = set()
    for row in rows:
        ticker = row['T']
        stamp = row['t']
        if (not isinstance(ticker, str) or not ticker or ticker in seen or row.get('otc')
                or type(stamp) is not int
                or datetime.fromtimestamp(stamp / 1000, tz=NEW_YORK).date() != session):
            raise ValueError('Massive daily packet contains an inconsistent session or symbol')
        seen.add(ticker)


def fetch_session(api_key: str, path: str, params: dict = PARAMS) -> bytes:
    try:
        return request_payload(api_key, path, params, limit=MAX_SESSION_BYTES)
    except HTTPError as error:
        if error.code != 429 and error.code not in (500, 502, 503, 504):
            raise
        sleep(60 if error.code == 429 else 13)
    except (TimeoutError, URLError):
        sleep(13)
    return request_payload(api_key, path, params, limit=MAX_SESSION_BYTES)


def page_cursor(url: str, path: str) -> str:
    parsed = urlsplit(url)
    query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=4)
    if (parsed.scheme != 'https' or parsed.netloc != HOST or parsed.path != path
            or parsed.fragment or set(query) != {'cursor'} or len(query['cursor']) != 1
            or not query['cursor'][0] or len(query['cursor'][0]) > 4096):
        raise ValueError('Unsafe Massive continuation')
    return query['cursor'][0]


def listing_pages(api_key: str, session: date):
    seen_tickers, seen_cursors = set(), set()
    params = LISTINGS_PARAMS | {'date': str(session)}
    for page in range(1, MAX_LISTING_PAGES + 1):
        payload = fetch_session(api_key, LISTINGS_PATH, params)
        response = json.loads(payload)
        rows = response.get('results')
        if (response.get('status') != 'OK' or not isinstance(rows, list) or not rows
                or response.get('count') != len(rows)):
            raise ValueError('Missing or incomplete Massive listing page')
        for row in rows:
            ticker = row.get('ticker')
            if (not isinstance(ticker, str) or not ticker or ticker in seen_tickers
                    or row.get('type') != 'CS' or row.get('active') is not True
                    or row.get('market') != 'stocks' or row.get('locale') != 'us'):
                raise ValueError('Unexpected or duplicate Massive listing')
            seen_tickers.add(ticker)
        yield f'{session}-listings-{page:02d}.json', LISTINGS_PATH, payload
        if not response.get('next_url'):
            return
        cursor = page_cursor(response['next_url'], LISTINGS_PATH)
        if cursor in seen_cursors:
            raise ValueError('Repeated Massive listing continuation')
        seen_cursors.add(cursor)
        params = {'cursor': cursor}
        sleep(13)
    raise ValueError('Massive listing snapshot exceeds the page limit')


def daily_prices(api_key: str, session: date):
    path = f'/v2/aggs/grouped/locale/us/market/stocks/{session}'
    payload = fetch_session(api_key, path)
    validate_session(payload, session)
    yield f'{session}.json', path, payload


def collect(api_key: str, key: bytes, start: date, end: date, output: Path, *, listings=False) -> int:
    if not start <= end < datetime.now(NEW_YORK).date() or end - start > timedelta(days=70):
        raise ValueError('Choose a range of up to 71 past calendar days')
    sessions = list(sessions_between('XNYS', start, end))
    if not 1 <= len(sessions) <= (4 if listings else 50):
        raise ValueError('The request exceeds the session limit for this packet type')
    return seal_sessions(api_key, key, sessions, output, listings=listings)


def collect_range(api_key: str, key: bytes, start: date, end: date, directory: Path, *, listings=False) -> int:
    if not start <= end < datetime.now(NEW_YORK).date() or end - start > timedelta(days=380):
        raise ValueError('Choose a range of up to 381 past calendar days')
    sessions = list(sessions_between('XNYS', start, end))
    if listings:
        sessions = list({day.isocalendar()[:2]: day for day in sessions}.values())
    if not sessions:
        raise ValueError('The requested range contains no US market sessions')
    directory.mkdir(mode=0o700, exist_ok=False)
    prefix, size = ('listings', 4) if listings else ('prices', 25)
    for index in range(0, len(sessions), size):
        if index:
            sleep(13)
        chunk = sessions[index:index + size]
        output = directory / f'{prefix}-{chunk[0]}-{chunk[-1]}.enc'
        seal_sessions(api_key, key, chunk, output, listings=listings)
        print(f'Sealed an encrypted {prefix} packet for {chunk[0]} through {chunk[-1]}.', flush=True)
    return len(sessions)


def seal_sessions(api_key: str, key: bytes, sessions: list[date], output: Path, *, listings: bool) -> int:
    if output.exists():
        raise FileExistsError('Archive output already exists')
    packet = BytesIO()
    fetch = listing_pages if listings else daily_prices
    manifest = {'market_calendar': 'XNYS', 'parameters': LISTINGS_PARAMS if listings else PARAMS,
                'sessions': []}
    with ZipFile(packet, 'w', compression=ZIP_DEFLATED, compresslevel=5) as archive:
        for index, session in enumerate(sessions):
            if index:
                sleep(13)
            for name, path, payload in fetch(api_key, session):
                archive.writestr(name, payload)
                manifest['sessions'].append({
                    'session': str(session), 'path': path, 'file': name,
                    'fetched_at': datetime.now(timezone.utc).isoformat(),
                    'sha256': sha256(payload).hexdigest(),
                })
                if packet.tell() > MAX_PACKET_BYTES:
                    raise ValueError('Research packet is too large')
        archive.writestr('manifest.json', json.dumps(manifest, sort_keys=True))
    write_encrypted_packet(packet.getvalue(), key, LISTINGS_DOMAIN if listings else DOMAIN, output)
    return len(sessions)


def write_encrypted_packet(packet: bytes, key: bytes, domain: bytes, output: Path) -> None:
    temporary = output.with_name(output.name + '.tmp')
    write_private(temporary, encrypt_payload(packet, key, domain, MAX_PACKET_BYTES))
    os.link(temporary, output)
    temporary.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--output', type=Path)
    target.add_argument('--batch-directory', type=Path)
    parser.add_argument('--listings', action='store_true', help='Archive dated active common-share listings')
    args = parser.parse_args()
    api_key = os.environ.get('MASSIVE_API_KEY', '').strip()
    if not api_key or not os.environ.get('STATE_ENCRYPTION_KEY'):
        print('The Massive API key and archive encryption key are required.')
        return 1
    try:
        key = key_bytes(os.environ['STATE_ENCRYPTION_KEY'])
        if args.batch_directory:
            count = collect_range(api_key, key, args.start, args.end, args.batch_directory, listings=args.listings)
        else:
            count = collect(api_key, key, args.start, args.end, args.output, listings=args.listings)
    except HTTPError as error:
        print(f'Massive data archive request returned HTTP {error.code}.')
    except (TimeoutError, URLError):
        print('Massive could not be reached.')
    except (AttributeError, KeyError, OSError, TypeError, ValueError, OverflowError):
        print('Could not validate or write the encrypted session archive.')
    else:
        print(f'Archived {count} completed US sessions in an encrypted research packet.')
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
