from datetime import date
from decimal import Decimal
import unittest

from pm_scraper.investment.ecb_fx import UsdEurReferences
from pm_scraper.investment.us_weekly_evaluation import (
    ExitTerms, WeekResult, simulate_week, summarize_holdout, weekly_excess_interval,
)
from pm_scraper.investment.us_weekly_execution import BuyOrder, ExecutionPrint, LegCosts
from pm_scraper.investment.us_weekly_reversal import Candidate, decision_weeks


ZERO = Decimal(0)
BUDGET = Decimal(250)
SOURCE = 'https://example.test/settlement'


class WeeklyEvaluationTests(unittest.TestCase):
    def test_block_interval_retains_a_constant_weekly_excess(self):
        self.assertEqual(weekly_excess_interval([Decimal('.02')] * 24), (Decimal('.02'), Decimal('.02')))

    def test_simulation_uses_cash_accounting_and_stops_at_missing_exit_evidence(self):
        start, end = date(2026, 1, 5), date(2026, 1, 9)
        week, = decision_weeks(start, end)
        rates = UsdEurReferences((date(2026, 1, 2), end), (Decimal(1), Decimal(1)))
        fees = LegCosts(start, end, SOURCE, ZERO, Decimal(1), ZERO, ZERO, ZERO, ZERO, ZERO)
        candidate = Candidate('FIXTURE', 'verified-cash', Decimal(100), Decimal('-.05'))

        def prices(_ticker, _day, side):
            return ExecutionPrint(Decimal(100 if side == 'buy' else 120), Decimal(1000))

        args = (week, [candidate], {'verified-cash'}, BUDGET, rates, fees, fees, Decimal('.01'), prices)
        result = simulate_week(*args, lambda order, _: ExitTerms(order.quantity, ZERO, SOURCE))
        self.assertEqual((result.cash_outlay_eur, result.sale_net_eur), (Decimal(201), Decimal(239)))
        self.assertEqual(result.factor(BUDGET), Decimal('1.152'))
        with self.assertRaises(ValueError):
            simulate_week(*args, lambda *_: ExitTerms(ZERO, ZERO, SOURCE))

    def test_completed_trade_count_and_both_benchmarks_gate_positive_results(self):
        start, end = date(2025, 12, 1), date(2026, 10, 30)
        weeks = list(decision_weeks(start, end))
        order = BuyOrder(Candidate('FIXTURE', 'verified-cash', Decimal(10), Decimal('-.05')),
                         Decimal(10), Decimal(10))
        rows = [WeekResult(week.entry, week.exit, 'closed', order, Decimal(100), Decimal(110), ZERO)
                if index < 20 else WeekResult(week.entry, week.exit, 'no_candidate', None, ZERO, ZERO, ZERO)
                for index, week in enumerate(weeks)]
        by_week = {week.entry: Decimal('1.001') for week in weeks}
        passing = summarize_holdout(start, end, rows, BUDGET, by_week, Decimal('1.1'))
        self.assertTrue(passing['passes_numeric_gates'])
        self.assertEqual(passing['closed_trades'], 20)
        self.assertEqual(passing['distinct_traded_share_classes'], 1)
        self.assertEqual(passing['largest_share_class_trade_count'], 20)
        failing = summarize_holdout(start, end, rows, BUDGET, by_week, Decimal('4'))
        self.assertFalse(failing['passes_numeric_gates'])
        with self.assertRaises(ValueError):
            summarize_holdout(start, end, rows[:-1], BUDGET, by_week, Decimal('1.1'))
