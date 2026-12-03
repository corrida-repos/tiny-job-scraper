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
from zipfile import ZipFile, ZIP_DEFLATED

from pm_scraper.actions_runner import key_bytes
from .calendar import sessions_between
from .envelope import encrypt_payload, write_private
from .massive_check import NEW_YORK, request_payload, results


DOMAIN = b'corrida-massive-grouped-archive-v1'
MAX_PACKET_BYTES = 60_000_000
MAX_SESSION_BYTES = 4_000_000
PARAMS = {'adjusted': 'false', 'include_otc': 'false'}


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


def fetch_session(api_key: str, path: str) -> bytes:
    try:
        return request_payload(api_key, path, PARAMS, limit=MAX_SESSION_BYTES)
    except HTTPError as error:
        if error.code != 429:
            raise
        sleep(60)
    return request_payload(api_key, path, PARAMS, limit=MAX_SESSION_BYTES)


def collect(api_key: str, key: bytes, start: date, end: date, output: Path) -> int:
    if not start <= end < datetime.now(NEW_YORK).date() or end - start > timedelta(days=70):
        raise ValueError('Choose a range of up to 71 past calendar days')
    sessions = list(sessions_between('XNYS', start, end))
    if not 1 <= len(sessions) <= 50:
        raise ValueError('Choose a range containing 1 to 50 completed US market sessions')
    if output.exists():
        raise FileExistsError('Archive output already exists')
    packet = BytesIO()
    manifest = {'market_calendar': 'XNYS', 'parameters': PARAMS, 'sessions': []}
    with ZipFile(packet, 'w', compression=ZIP_DEFLATED, compresslevel=5) as archive:
        for index, session in enumerate(sessions):
            if index:
                sleep(13)
            path = f'/v2/aggs/grouped/locale/us/market/stocks/{session}'
            payload = fetch_session(api_key, path)
            validate_session(payload, session)
            name = f'{session}.json'
            archive.writestr(name, payload)
            manifest['sessions'].append({
                'session': str(session), 'path': path, 'file': name,
                'fetched_at': datetime.now(timezone.utc).isoformat(),
                'sha256': sha256(payload).hexdigest(),
            })
            if packet.tell() > MAX_PACKET_BYTES:
                raise ValueError('Research packet is too large')
        archive.writestr('manifest.json', json.dumps(manifest, sort_keys=True))
    write_private(output, encrypt_payload(packet.getvalue(), key, DOMAIN, MAX_PACKET_BYTES))
    return len(sessions)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    api_key = os.environ.get('MASSIVE_API_KEY', '').strip()
    if not api_key or not os.environ.get('STATE_ENCRYPTION_KEY'):
        print('The Massive API key and archive encryption key are required.')
        return 1
    try:
        count = collect(api_key, key_bytes(os.environ['STATE_ENCRYPTION_KEY']),
                        args.start, args.end, args.output)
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
