"""Archive dated US cash dividends and splits before scoring a holdout."""

import argparse
from datetime import date, datetime, timedelta, timezone
from decimal import InvalidOperation
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from time import sleep
from urllib.error import HTTPError, URLError
from zipfile import ZipFile, ZIP_DEFLATED

from pm_scraper.actions_runner import key_bytes
from .massive_archive import MAX_PACKET_BYTES, fetch_session, page_cursor, write_encrypted_packet
from .massive_check import NEW_YORK
from .portfolio import number


DOMAIN = b'corrida-massive-corporate-actions-v1'
MAX_PAGES = 20
EVENT_DATES = {'splits': 'execution_date', 'dividends': 'ex_dividend_date'}


def action_pages(api_key: str, kind: str, start: date, end: date):
    path = f'/stocks/v1/{kind}'
    date_field = EVENT_DATES[kind]
    filters = {f'{date_field}.gte': str(start), f'{date_field}.lte': str(end),
               'sort': f'{date_field}.asc', 'limit': '5000'}
    params = filters
    ids, cursors = set(), set()
    for page in range(1, MAX_PAGES + 1):
        body = fetch_session(api_key, path, params)
        report = json.loads(body)
        rows = report.get('results')
        if report.get('status') != 'OK' or not isinstance(rows, list) or not rows:
            raise ValueError('Expected a non-empty corporate action page')
        for row in rows:
            day = date.fromisoformat(row[date_field])
            if not start <= day <= end or not row.get('id') or row['id'] in ids or not row.get('ticker'):
                raise ValueError('Missing, duplicate or out-of-range corporate action')
            ids.add(row['id'])
            if kind == 'splits':
                number(row['split_from'], above_zero=True)
                number(row['split_to'], above_zero=True)
            else:
                number(row['cash_amount'])
        yield f'{kind}-{page:02d}.json', path, filters, body
        if not report.get('next_url'):
            return
        cursor = page_cursor(report['next_url'], path)
        if cursor in cursors:
            raise ValueError('Repeated corporate action continuation')
        cursors.add(cursor)
        params = {'cursor': cursor}
        sleep(13)
    raise ValueError('Corporate action history exceeds the page limit')


def collect_actions(api_key: str, key: bytes, start: date, end: date, output: Path) -> None:
    if not start <= end < datetime.now(NEW_YORK).date() or end - start > timedelta(days=380):
        raise ValueError('Choose a range of up to 381 past calendar days')
    if output.exists():
        raise FileExistsError('Archive output already exists')
    packet = BytesIO()
    manifest = {'from': str(start), 'through': str(end), 'sources': []}
    with ZipFile(packet, 'w', compression=ZIP_DEFLATED, compresslevel=5) as archive:
        for kind in EVENT_DATES:
            if manifest['sources']:
                sleep(13)
            for name, path, filters, payload in action_pages(api_key, kind, start, end):
                archive.writestr(name, payload)
                manifest['sources'].append({
                    'path': path, 'filters': filters, 'file': name,
                    'fetched_at': datetime.now(timezone.utc).isoformat(),
                    'sha256': sha256(payload).hexdigest(),
                })
                if packet.tell() > MAX_PACKET_BYTES:
                    raise ValueError('Corporate action packet is too large')
        archive.writestr('manifest.json', json.dumps(manifest, sort_keys=True))
    write_encrypted_packet(packet.getvalue(), key, DOMAIN, output)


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
        collect_actions(api_key, key_bytes(os.environ['STATE_ENCRYPTION_KEY']),
                        args.start, args.end, args.output)
    except HTTPError as error:
        print(f'Massive corporate action request returned HTTP {error.code}.')
    except (TimeoutError, URLError):
        print('Massive could not be reached.')
    except (AttributeError, InvalidOperation, KeyError, OSError, TypeError, ValueError):
        print('Could not validate or write the encrypted corporate action archive.')
    else:
        print('Archived dated corporate actions in an encrypted research packet.')
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
