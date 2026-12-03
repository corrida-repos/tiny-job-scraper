from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from pm_scraper.investment.envelope import decrypt_payload
from pm_scraper.investment.massive_actions import DOMAIN, MAX_PACKET_BYTES, action_pages, collect_actions


START, END = date(2025, 1, 2), date(2025, 1, 31)


class MassiveActionsTests(unittest.TestCase):
    @patch('pm_scraper.investment.massive_actions.sleep')
    @patch('pm_scraper.investment.massive_actions.fetch_session')
    def test_archive_preserves_separate_raw_split_and_dividend_pages(self, fetch_session, _sleep):
        split = {'id': 'split-1', 'ticker': 'FIXTURE', 'execution_date': '2025-01-15',
                 'split_from': 1, 'split_to': 2}
        dividend = {'id': 'cash-1', 'ticker': 'FIXTURE', 'ex_dividend_date': '2025-01-15',
                    'cash_amount': 0.25}
        fetch_session.side_effect = [
            json.dumps({'status': 'OK', 'results': [row]}).encode() for row in (split, dividend)
        ]
        key = bytes(32)
        with TemporaryDirectory() as temp:
            path = Path(temp, 'archive.enc')
            collect_actions('fixture-token', key, START, END, path)
            plaintext = decrypt_payload(path.read_bytes(), key, DOMAIN, MAX_PACKET_BYTES)
            with ZipFile(BytesIO(plaintext)) as archive:
                manifest = json.loads(archive.read('manifest.json'))
                self.assertEqual(len(manifest['sources']), 2)
                for source in manifest['sources']:
                    body = archive.read(source['file'])
                    self.assertEqual(source['sha256'], sha256(body).hexdigest())
                self.assertEqual(json.loads(archive.read('dividends-01.json'))['results'], [dividend])
        self.assertEqual(fetch_session.call_args_list[0].args[2]['execution_date.gte'], str(START))
        self.assertEqual(fetch_session.call_args_list[1].args[2]['ex_dividend_date.lte'], str(END))

    @patch('pm_scraper.investment.massive_actions.fetch_session')
    def test_action_archive_rejects_an_out_of_range_revision_as_an_event(self, fetch_session):
        row = {'id': 'outside', 'ticker': 'FIXTURE', 'ex_dividend_date': '2025-02-01', 'cash_amount': 0.25}
        fetch_session.return_value = json.dumps({'status': 'OK', 'results': [row]}).encode()
        with self.assertRaises(ValueError):
            list(action_pages('fixture-token', 'dividends', START, END))
