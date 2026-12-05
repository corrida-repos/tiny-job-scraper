from datetime import date
from decimal import Decimal
import unittest

from pm_scraper.investment.us_review_evidence import EligibilityReview, SettlementReview
from pm_scraper.investment.us_weekly_execution import BuyOrder
from pm_scraper.investment.us_weekly_reversal import Candidate, decision_weeks


START, END = date(2026, 1, 5), date(2026, 1, 9)
SOURCE = 'https://example.test/issuer-share-document'


class UsReviewEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.week, = decision_weeks(START, END)
        self.candidate = Candidate('FIXTURE', 'fixture-id', Decimal(10), Decimal('-.02'))
        self.eligible = {
            'entry_session': str(START), 'share_class': 'fixture-id', 'ticker': 'FIXTURE',
            'listing_status': 'active', 'execution_type': 'fully_paid_cash_equity',
            'currency': 'USD', 'security_type': 'common_stock', 'additional_liability': False,
            'source': SOURCE, 'available_at': '2026-01-05T05:30:00+00:00',
        }

    def test_requires_matching_cash_share_status_before_the_decision(self):
        self.assertTrue(EligibilityReview.from_rows([self.eligible]).can_buy(self.week, self.candidate))
        close_only = dict(self.eligible, listing_status='close_only')
        self.assertFalse(EligibilityReview.from_rows([close_only]).can_buy(self.week, self.candidate))
        future = dict(self.eligible, available_at='2026-01-05T07:00:00+00:00')
        with self.assertRaises(ValueError):
            EligibilityReview.from_rows([future]).can_buy(self.week, self.candidate)

    def test_terminal_cash_and_unsupported_successor_cannot_be_confused(self):
        terminal = {
            'entry_session': str(START), 'through_session': str(END), 'share_class': 'fixture-id',
            'ticker': 'FIXTURE', 'source': SOURCE, 'terminal': True,
            'settled_at': '2026-01-08T17:00:00+00:00', 'evidence_published_at': '2026-01-12T15:00:00+00:00',
            'shares_remaining_per_original': '0', 'cash_value_eur_per_original': '9',
        }
        order = BuyOrder(self.candidate, Decimal(2), Decimal(10))
        terms = SettlementReview.from_rows([terminal]).resolved_exit(self.week, order)
        self.assertEqual(terms.cash_value_eur, Decimal(18))
        self.assertTrue(terms.terminal)
        successor = dict(terminal, terminal=False, shares_remaining_per_original='1', remaining_ticker='OTHER')
        with self.assertRaises(ValueError):
            SettlementReview.from_rows([successor]).resolved_exit(self.week, order)

    def test_opening_minute_variant_distinguishes_unknown_from_known_restriction(self):
        unknown = dict(self.eligible, listing_status='unknown')
        with self.assertRaises(ValueError):
            EligibilityReview.from_rows([unknown])
        self.assertTrue(EligibilityReview.from_rows([unknown], opening_minute=True).can_buy(
            self.week, self.candidate))
        suspended = dict(unknown, listing_status='suspended')
        self.assertFalse(EligibilityReview.from_rows([suspended], opening_minute=True).can_buy(
            self.week, self.candidate))
        unsupported_share = dict(unknown, additional_liability=True)
        self.assertFalse(EligibilityReview.from_rows([unsupported_share], opening_minute=True).can_buy(
            self.week, self.candidate))
