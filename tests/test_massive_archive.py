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
from pm_scraper.investment.massive_archive import DOMAIN, MAX_PACKET_BYTES, collect, validate_session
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
