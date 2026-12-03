"""Verify encrypted US price and listing coverage before research evaluation."""

import argparse
from collections import defaultdict
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from pm_scraper.actions_runner import key_bytes
from .calendar import sessions_between
from .envelope import decrypt_payload, envelope_limit
from .massive_archive import (
    DOMAIN, LISTINGS_DOMAIN, LISTINGS_PARAMS, LISTINGS_PATH, MAX_LISTING_PAGES,
    MAX_PACKET_BYTES, MAX_SESSION_BYTES, PARAMS, page_cursor, validate_session,
)


def verified_sessions(path: Path, key: bytes, *, listings: bool, consume=None) -> set[date]:
    domain = LISTINGS_DOMAIN if listings else DOMAIN
    with path.open('rb') as stream:
        packet = stream.read(envelope_limit(domain, MAX_PACKET_BYTES) + 1)
    with ZipFile(BytesIO(decrypt_payload(packet, key, domain, MAX_PACKET_BYTES))) as archive:
        members = archive.infolist()
        names = {member.filename for member in members}
        if (len(members) != len(names) or len(members) > 51
                or any(member.file_size > MAX_SESSION_BYTES for member in members)):
            raise ValueError('Malformed research packet members')
        manifest = json.loads(archive.read('manifest.json'))
        if (manifest.get('market_calendar') != 'XNYS'
                or manifest.get('parameters') != (LISTINGS_PARAMS if listings else PARAMS)):
            raise ValueError('Unexpected research packet configuration')
        records = manifest['sessions']
        if (not records or len(records) + 1 != len(names)
                or {record['file'] for record in records} | {'manifest.json'} != names):
            raise ValueError('Research packet does not match its manifest')

        pages = defaultdict(list)
        for record in records:
            session = date.fromisoformat(record['session'])
            fetched = datetime.fromisoformat(record['fetched_at'])
            if fetched.utcoffset() is None or fetched.date() < session:
                raise ValueError('Research packet has an invalid capture timestamp')
            name = record['file']
            payload = archive.read(name)
            if sha256(payload).hexdigest() != record['sha256']:
                raise ValueError('Research packet contents differ from the manifest digest')
            if listings:
                if record['path'] != LISTINGS_PATH:
                    raise ValueError('Unexpected listing archive endpoint')
                pages[session].append((name, json.loads(payload)))
            else:
                if (session in pages or name != f'{session}.json'
                        or record['path'] != f'/v2/aggs/grouped/locale/us/market/stocks/{session}'):
                    raise ValueError('Unexpected price packet date or endpoint')
                validate_session(payload, session)
                pages[session] = []
                if consume is not None:
                    consume(session, payload)
        if listings:
            verify_listing_chains(pages)
            if consume is not None:
                for session, chain in pages.items():
                    consume(session, [row for _, page in chain for row in page['results']])
    return set(pages)


def verify_listing_chains(pages: dict) -> None:
    for session, chain in pages.items():
        if not 1 <= len(chain) <= MAX_LISTING_PAGES:
            raise ValueError('Listing page count exceeds packet limits')
        seen_tickers, cursors = set(), set()
        for index, (name, report) in enumerate(chain, start=1):
            rows = report['results']
            if (name != f'{session}-listings-{index:02d}.json'
                    or report['status'] != 'OK' or not isinstance(rows, list) or not rows
                    or report['count'] != len(rows)):
                raise ValueError('Invalid listing page in research packet')
            tickers = {row['ticker'] for row in rows
                       if row.get('type') == 'CS' and row.get('active') is True
                       and row.get('locale') == 'us' and row.get('market') == 'stocks'}
            if len(tickers) != len(rows) or tickers & seen_tickers:
                raise ValueError('Invalid or overlapping tickers in listing snapshot')
            seen_tickers.update(tickers)
            next_url = report.get('next_url')
            if bool(next_url) != (index < len(chain)):
                raise ValueError('Listing packet ends before the complete snapshot')
            if next_url:
                cursor = page_cursor(next_url, LISTINGS_PATH)
                if cursor in cursors:
                    raise ValueError('Repeated cursor in listing snapshot')
                cursors.add(cursor)


def verify_coverage(paths: list[Path], key: bytes, expected: set[date], *, listings: bool, consume=None) -> None:
    recorded = set()
    for path in paths:
        observed = verified_sessions(path, key, listings=listings, consume=consume)
        if recorded & observed:
            raise ValueError('Research packets overlap')
        recorded.update(observed)
    if not expected or recorded != expected:
        raise ValueError('Research packets differ from the required session calendar')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prices', type=Path, required=True)
    parser.add_argument('--listings', type=Path, required=True)
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True)
    parser.add_argument('--listing-start', type=date.fromisoformat)
    parser.add_argument('--normalize', action='store_true', help='Also verify that ranking inputs can be built')
    args = parser.parse_args()
    try:
        key = key_bytes(os.environ['STATE_ENCRYPTION_KEY'])
        dates = list(sessions_between('XNYS', args.start, args.end))
        first_listing = args.listing_start or args.start
        weeks = {day.isocalendar()[:2]: day for day in dates if day >= first_listing}
        price_paths = sorted(args.prices.rglob('*.enc'))
        listing_paths = sorted(args.listings.rglob('*.enc'))
        if args.normalize:
            from .us_research_inputs import load_inputs
            load_inputs(price_paths, listing_paths, key, set(dates), set(weeks.values()))
        else:
            verify_coverage(price_paths, key, set(dates), listings=False)
            verify_coverage(listing_paths, key, set(weeks.values()), listings=True)
    except (ArithmeticError, AttributeError, BadZipFile, KeyError, OSError, TypeError, ValueError):
        print('Encrypted US research packets did not pass the session coverage and integrity checks.')
        return 1
    print(f'Verified {len(dates)} price sessions and {len(weeks)} weekly listing snapshots.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
