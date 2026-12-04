from datetime import datetime, timezone
import unittest

from pm_scraper.investment.sec_us_share import prior_filing_indexes, verifies_common_shares


class SecShareTests(unittest.TestCase):
    def test_only_uses_filings_accepted_by_the_cutoff(self):
        body = {'cik': '12345', 'filings': {'recent': {
            'form': ['10-K', '10-K'], 'acceptanceDateTime': ['2026-03-01T10:00:00Z', '2025-03-01T10:00:00Z'],
            'accessionNumber': ['0000012345-26-000001', '0000012345-25-000001'],
        }}}
        cutoff = datetime(2026, 2, 1, tzinfo=timezone.utc)
        older, = prior_filing_indexes('0000012345', cutoff, body)
        self.assertIn('0000012345-25-000001-index.htm', older[2])

    def test_future_issue_language_does_not_confirm_existing_paid_shares(self):
        current = b'<p>FIXTURE. All outstanding shares of common stock are fully paid and nonassessable.</p>'
        future = b'<p>FIXTURE. Shares of common stock will be fully paid and nonassessable when issued.</p>'
        self.assertTrue(verifies_common_shares(current, 'FIXTURE'))
        self.assertFalse(verifies_common_shares(future, 'FIXTURE'))
        self.assertFalse(verifies_common_shares(current, 'OTHER'))
