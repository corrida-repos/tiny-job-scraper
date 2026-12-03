from datetime import date
from decimal import Decimal
import unittest

from pm_scraper.investment.ecb_fx import UsdEurReferences
from pm_scraper.investment.us_action_history import ActionHistory
from pm_scraper.investment.us_benchmark import BenchmarkBar, total_return_factor


class BenchmarkTests(unittest.TestCase):
    def test_benchmark_reinvests_entitled_dividends_and_uses_same_window_fx(self):
        thursday, friday, monday = date(2025, 1, 2), date(2025, 1, 3), date(2025, 1, 6)
        cash = {'ex_dividend_date': str(monday), 'cash_amount': '2', 'currency': 'USD',
                'declaration_date': str(thursday), 'pay_date': '2025-01-08'}
        actions = ActionHistory(friday, monday, {(monday, 'SPY'): [cash]})
        fx = UsdEurReferences((thursday, friday, monday),
                              (Decimal('1.10'), Decimal('1.15'), Decimal('1.20')))
        bars = {friday: BenchmarkBar(Decimal(100), Decimal(100)),
                monday: BenchmarkBar(Decimal(100), Decimal(100))}
        self.assertEqual(total_return_factor(bars, actions, fx, friday, monday), Decimal('.935'))

    def test_requires_exact_session_dates(self):
        saturday = date(2025, 1, 4)
        history = ActionHistory(saturday, saturday, {})
        with self.assertRaises(ValueError):
            total_return_factor({}, history, UsdEurReferences((), ()), saturday, saturday)
