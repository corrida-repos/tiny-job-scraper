import unittest

from pm_scraper.investment.congress_reference import reference_events
from pm_scraper.investment.research import timestamp


class CongressReferenceTests(unittest.TestCase):
    def setUp(self):
        self.term = {'bioguide_id': 'T000001', 'chamber': 'house', 'role': 'majority_leader',
                     'start': '2025-01-03', 'end_exclusive': '2027-01-03',
                     'source': 'https://history.house.gov/People/Office/Majority-Leaders/'}
        self.trade = {'bioguide_id': 'T000001', 'chamber': 'house', 'trade_id': 'sample:1',
                      'trade_date': '2026-11-06', 'public_at': '2026-11-25T19:00:00Z',
                      'observed_at': '2026-11-25T20:00:00Z',
                      'filing_url': 'https://disclosures-clerk.house.gov/sample.pdf',
                      'security_source': 'https://example.test/issuer', 'exchange': 'XNAS',
                      'currency': 'USD', 'ticker': 'FIXTURE', 'isin': 'US0000000001',
                      'asset_type': 'common_stock', 'action': 'purchase',
                      'fully_paid_cash_equity': True, 'additional_liability': False, 'owner': 'spouse'}

    def test_waits_until_observed_and_uses_next_us_session_after_holiday(self):
        self.assertEqual(reference_events([self.trade], [self.term], timestamp('2026-11-25T19:59:00Z')), [])
        [event] = reference_events([self.trade], [self.term], timestamp('2026-11-25T20:00:00Z'))
        self.assertEqual(event['first_test_session'], '2026-11-27')
        self.assertEqual(event['owner'], 'spouse')
        self.assertEqual(event['filed_trade_date'], '2026-11-06')

    def test_later_amendment_never_rewrites_earlier_cutoff(self):
        amended = {**self.trade, 'action': 'sale', 'public_at': '2026-12-01T14:00:00Z',
                   'observed_at': '2026-12-01T15:00:00Z'}
        rows = [amended, self.trade]
        self.assertEqual(len(reference_events(rows, [self.term], timestamp('2026-12-01T14:59:00Z'))), 1)
        self.assertEqual(reference_events(rows, [self.term], timestamp('2026-12-01T15:00:00Z')), [])

    def test_rejects_nonleadership_derivatives_and_unofficial_filing_sources(self):
        cutoff = timestamp('2026-11-30T06:00:00Z')
        self.assertEqual(reference_events([self.trade], [{**self.term, 'start': '2026-11-20'}], cutoff), [])
        self.assertEqual(reference_events([{**self.trade, 'asset_type': 'option'}], [self.term], cutoff), [])
        self.assertEqual(reference_events([{**self.trade, 'additional_liability': True}], [self.term], cutoff), [])
        with self.assertRaisesRegex(ValueError, 'verified HTTPS'):
            reference_events([{**self.trade, 'filing_url': 'https://example.test/file'}], [self.term], cutoff)
        with self.assertRaisesRegex(ValueError, 'Ambiguous versions'):
            reference_events([self.trade, {**self.trade}], [self.term], cutoff)
