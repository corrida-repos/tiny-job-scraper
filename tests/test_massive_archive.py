from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from pm_scraper.investment.envelope import decrypt_payload
from pm_scraper.investment.massive_archive import (
    DOMAIN, LISTINGS_PATH, MAX_PACKET_BYTES, collect, collect_range, listing_pages, page_cursor, validate_session,
)
from pm_scraper.investment.massive_check import NEW_YORK


DAY = date(2025, 1, 2)


def fixture(day, rows=None):
    stamp = datetime.combine(day, datetime.min.time(), NEW_YORK)
    if rows is None:
        rows = [{'T': 'FIXTURE', 't': int(stamp.timestamp() * 1000)}]
    return json.dumps({'status': 'OK', 'adjusted': False,
                       'resultsCount': len(rows), 'results': rows}).encode()


class ArchiveTests(unittest.TestCase):
    @patch('pm_scraper.investment.massive_archive.fetch_session', return_value=fixture(DAY))
    def test_archive_round_trip_authenticates_the_date_and_original_payload(self, fetch_session):
        key = bytes(32)
        with TemporaryDirectory() as temp:
            path = Path(temp, 'archive.enc')
            self.assertEqual(collect('fixture-token', key, DAY, DAY, path), 1)
            encrypted = path.read_bytes()
            plaintext = decrypt_payload(encrypted, key, DOMAIN, MAX_PACKET_BYTES)
            with ZipFile(BytesIO(plaintext)) as archive:
                manifest = json.loads(archive.read('manifest.json'))
                item, = manifest['sessions']
                self.assertEqual(item['session'], str(DAY))
                self.assertEqual(item['sha256'], sha256(archive.read(item['file'])).hexdigest())
                self.assertEqual(archive.read(item['file']), fetch_session.return_value)
            with self.assertRaises(ValueError):
                decrypt_payload(encrypted[:-1] + bytes([encrypted[-1] ^ 1]), key, DOMAIN, MAX_PACKET_BYTES)

    def test_rejects_repeated_tickers_and_wrong_session(self):
        row, = json.loads(fixture(DAY))['results']
        with self.assertRaises(ValueError):
            validate_session(fixture(DAY, [row, row]), DAY)
        with self.assertRaises(ValueError):
            validate_session(fixture(date(2025, 1, 3)), DAY)

    def test_only_accepts_a_cursor_for_the_authenticated_listing_endpoint(self):
        prefix = 'https://api.massive.com/v3/reference/tickers'
        self.assertEqual(page_cursor(prefix + '?cursor=fixture', LISTINGS_PATH), 'fixture')
        for url in (prefix + '?cursor=fixture&apiKey=other', prefix + '?cursor=a&cursor=b',
                    'https://different.example/v3/reference/tickers?cursor=fixture'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                page_cursor(url, LISTINGS_PATH)

    @patch('pm_scraper.investment.massive_archive.sleep')
    @patch('pm_scraper.investment.massive_archive.fetch_session')
    def test_listing_snapshot_checks_all_pages_for_duplicate_symbols(self, fetch_session, _sleep):
        row = {'ticker': 'FIXTURE', 'type': 'CS', 'active': True, 'market': 'stocks', 'locale': 'us'}
        last_page = {'status': 'OK', 'count': 1, 'results': [row]}
        first_page = dict(last_page, next_url='https://api.massive.com/v3/reference/tickers?cursor=fixture')
        fetch_session.side_effect = [json.dumps(first_page).encode(), json.dumps(last_page).encode()]
        with self.assertRaises(ValueError):
            list(listing_pages('fixture-token', DAY))
        self.assertEqual(fetch_session.call_args_list[0].args[2]['date'], str(DAY))
        self.assertEqual(fetch_session.call_args_list[1].args[2], {'cursor': 'fixture'})

    @patch('pm_scraper.investment.massive_archive.seal_sessions')
    def test_listing_backfill_uses_the_last_real_session_of_each_week(self, seal):
        start, end = date(2025, 11, 24), date(2025, 12, 5)
        with TemporaryDirectory() as temp:
            target = Path(temp, 'archive')
            self.assertEqual(collect_range('fixture-token', bytes(32), start, end, target, listings=True), 2)
            self.assertEqual(seal.call_args.args[2], [date(2025, 11, 28), date(2025, 12, 5)])
