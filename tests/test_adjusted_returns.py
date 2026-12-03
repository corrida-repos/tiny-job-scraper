from decimal import Decimal
import unittest

from pm_scraper.investment.adjusted_returns import reviewed_series

SYMBOL = 'DE0007164600'
SOURCE = 'https://example.test/issuer'
MONDAY = '2026-11-09'
TUESDAY = '2026-11-10'
WEDNESDAY = '2026-11-11'


class AdjustedReturnsTests(unittest.TestCase):
    def setUp(self):
        self.snapshots = [
            {'schema_version': 2, 'exchange': 'XETR', 'price_session': day, 'price_source': SOURCE,
             'recorded_at': day + 'T20:00:00Z', 'prices': {SYMBOL: {
                 'price_eur': price, 'quoted_at': day + 'T16:30:00Z', 'venue': 'XETA',
             }}, 'listings': {SYMBOL: {'segment': 'XETA', 'active': True}}}
            for day, price in ((MONDAY, '100'), (TUESDAY, '50'), (WEDNESDAY, '55'))
        ]
        self.plan = {'start': MONDAY, 'through': WEDNESDAY, 'classification': {
            'available_at': MONDAY + 'T10:00:00Z', 'source': SOURCE, 'common_stock': True,
            'issuer_country': 'DE', 'fully_paid_cash_equity': True, 'additional_liability': False,
            'issuer_lei': '529900D6BF99LW9R2E68', 'sector': 'Technology', 'minimum_notional_eur': '1',
        }, 'coverage': [
            {'start': day, 'through': day, 'available_at': day + 'T18:00:00Z', 'source': SOURCE}
            for day in (MONDAY, TUESDAY, WEDNESDAY)
        ], 'actions': {TUESDAY: {'share_multiplier': '2', 'cash_eur_per_prior_share': '2',
                                 'available_at': WEDNESDAY + 'T21:00:00Z', 'source': SOURCE}}}

    def compile(self):
        return reviewed_series(self.snapshots, {SYMBOL: self.plan})[SYMBOL]

    def test_links_split_and_dividend_using_prior_share_units_and_no_backdating(self):
        rows = self.compile()
        self.assertEqual(Decimal(rows[TUESDAY]['total_return_level']), Decimal('102'))
        self.assertEqual(Decimal(rows[WEDNESDAY]['total_return_level']), Decimal('112.2'))
        self.assertEqual(rows[TUESDAY]['available_at'], '2026-11-11T21:00:00+00:00')
        self.assertEqual(rows[WEDNESDAY]['available_at'], rows[TUESDAY]['available_at'])

    def test_requires_continuous_review_and_matching_segment(self):
        old = self.plan['coverage'].pop()
        with self.assertRaisesRegex(ValueError, 'Missing archived close or corporate-action review'):
            self.compile()
        self.plan['coverage'].append(old)
        self.snapshots[2]['prices'][SYMBOL]['venue'] = 'XETB'
        with self.assertRaisesRegex(ValueError, 'unmatched segment'):
            self.compile()

    def test_requires_review_of_cum_ex_flag(self):
        snapshot = self.snapshots[1]
        snapshot.update(listing_source=SOURCE, listing_effective_date=TUESDAY)
        snapshot['listings'][SYMBOL]['cum_ex_indicator'] = 'E'
        with self.assertRaisesRegex(ValueError, 'Unresolved corporate-action evidence'):
            self.compile()
