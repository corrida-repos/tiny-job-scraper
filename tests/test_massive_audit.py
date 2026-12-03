from datetime import date
import unittest
from unittest.mock import patch
from pathlib import Path

from pm_scraper.investment.massive_audit import verify_coverage, verify_listing_chains


DAY = date(2025, 1, 3)


class ArchiveAuditTests(unittest.TestCase):
    @patch('pm_scraper.investment.massive_audit.verified_sessions', return_value={DAY})
    def test_calendar_requires_exact_coverage(self, _verify):
        packet = Path('prices.enc')
        verify_coverage([packet], bytes(32), {DAY}, listings=False)
        with self.assertRaises(ValueError):
            verify_coverage([packet], bytes(32), {DAY, date(2025, 1, 6)}, listings=False)
        with self.assertRaises(ValueError):
            verify_coverage([packet, packet], bytes(32), {DAY}, listings=False)

    def test_listing_page_cannot_be_accepted_if_another_page_is_expected(self):
        row = {'ticker': 'FIXTURE', 'type': 'CS', 'active': True, 'locale': 'us', 'market': 'stocks'}
        last_page = {'status': 'OK', 'count': 1, 'results': [row]}
        name = f'{DAY}-listings-01.json'
        verify_listing_chains({DAY: [(name, last_page)]})
        first_page = dict(last_page, next_url='https://api.massive.com/v3/reference/tickers?cursor=fixture')
        with self.assertRaises(ValueError):
            verify_listing_chains({DAY: [(name, first_page)]})
