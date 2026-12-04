from datetime import date
from decimal import Decimal
from pathlib import Path
import unittest

from pm_scraper.investment.ecb_fx import UsdEurReferences
from pm_scraper.investment.us_execution_archive import Window
from pm_scraper.investment.us_holdout_runner import order_windows
from pm_scraper.investment.us_review_evidence import EligibilityReview
from pm_scraper.investment.us_weekly_plan import load_plan
from pm_scraper.investment.us_weekly_reversal import Candidate, decision_weeks


ROOT = Path(__file__).resolve().parents[1]


class UsHoldoutRunnerTests(unittest.TestCase):
    def test_selects_windows_without_opening_or_closing_prices(self):
        plan = load_plan(ROOT / 'config' / 'us-weekly-reversal.json')
        week, = decision_weeks(date(2025, 12, 1), date(2025, 12, 5))
        refs = UsdEurReferences((date(2025, 11, 28),), (Decimal('1.10'),))
        candidate = Candidate('FIXTURE', 'fixture-id', Decimal(90), Decimal('-.08'))
        review = EligibilityReview.from_rows([{
            'entry_session': str(week.entry), 'share_class': 'fixture-id', 'ticker': 'FIXTURE',
            'listing_status': 'active', 'execution_type': 'fully_paid_cash_equity',
            'security_type': 'common_stock', 'currency': 'USD', 'additional_liability': False,
            'source': 'https://example.test/issuer', 'available_at': '2025-11-28T15:00:00+00:00',
        }])
        windows = order_windows(plan, refs, review, [week], {week.entry: [candidate]})
        self.assertEqual(windows, {Window(week.entry, 'FIXTURE', 'buy'), Window(week.exit, 'FIXTURE', 'sell')})
        self.assertEqual(order_windows(plan, refs, review, [week], {week.entry: []}), set())
