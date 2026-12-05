from datetime import date
from decimal import Decimal
import unittest

from pm_scraper.investment.ecb_fx import UsdEurReferences
from pm_scraper.investment.us_action_history import ActionHistory
from pm_scraper.investment.us_exit_ledger import ExitEvidenceRequired, ordinary_exit
from pm_scraper.investment.us_weekly_execution import BuyOrder
from pm_scraper.investment.us_weekly_reversal import Candidate, decision_weeks


class UsExitLedgerTests(unittest.TestCase):
    def test_ex_date_entitlements_and_split_use_the_original_share_quantity(self):
        start, end = date(2026, 1, 5), date(2026, 1, 9)
        week, = decision_weeks(start, end)
        order = BuyOrder(Candidate('FIXTURE', 'fixture-id', Decimal(10), Decimal('-.02')),
                         Decimal(2), Decimal(10))
        date_cash = date(2026, 1, 7)
        cash = {'cash_amount': '0.5', 'currency': 'USD', 'pay_date': '2026-01-20',
                'ex_dividend_date': str(date_cash), 'declaration_date': '2026-01-03',
                'distribution_type': 'recurring'}
        split = {'execution_date': '2026-01-06', 'split_from': 1, 'split_to': 2}
        history = ActionHistory(start, end, {
            (start, 'FIXTURE'): [dict(cash, ex_dividend_date=str(start))],
            (date(2026, 1, 6), 'FIXTURE'): [split],
            (date_cash, 'FIXTURE'): [cash],
        })
        refs = UsdEurReferences((end,), (Decimal('1.40'),))
        terms = ordinary_exit(order, week, {'FIXTURE': 'fixture-id'}, history, refs,
                              Decimal('.30'), ordinary_us_source=True)
        self.assertEqual(terms.shares, Decimal(4))
        self.assertEqual(terms.cash_value_eur, Decimal(1))

        with self.assertRaisesRegex(ExitEvidenceRequired, 'identity changed or delisted'):
            ordinary_exit(order, week, {'FIXTURE': 'successor'}, history, refs,
                          Decimal('.30'), ordinary_us_source=True)
        with self.assertRaisesRegex(ExitEvidenceRequired, 'dividend source or special distribution'):
            ordinary_exit(order, week, {'FIXTURE': 'fixture-id'}, history, refs,
                          Decimal('.30'), ordinary_us_source=False)
