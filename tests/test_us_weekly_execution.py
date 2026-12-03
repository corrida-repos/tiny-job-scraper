from dataclasses import replace
from datetime import date
from decimal import Decimal
import unittest

from pm_scraper.investment.us_weekly_execution import (
    BuyOrder, ExecutionPrint, LegCosts, buy_outlay, choose_order, sale_proceeds,
)
from pm_scraper.investment.us_weekly_reversal import Candidate


DAY = date(2026, 1, 5)
MONEY = Decimal('250')
FX = Decimal('1.10')
PARTICIPATION = Decimal('.01')


class WeeklyExecutionTests(unittest.TestCase):
    def setUp(self):
        self.fees = LegCosts(
            DAY, DAY, 'https://example.test/fees', Decimal('.001'),
            Decimal(1), Decimal('.001'), Decimal(0), Decimal(0), Decimal('.001'), Decimal(0),
        )
        self.candidate = Candidate('FIXTURE', 'fixture-id', Decimal(90), Decimal('-.08'))

    def test_selects_one_affordable_cash_order_at_the_limit(self):
        too_expensive = replace(self.candidate, share_class='expensive', last_close_usd=Decimal(300))
        order = choose_order([too_expensive, self.candidate], {'fixture-id', 'expensive'}, MONEY, FX, DAY, self.fees)
        self.assertEqual(order, BuyOrder(self.candidate, Decimal(3), Decimal('90.90')))
        outlay = buy_outlay(order, ExecutionPrint(Decimal(90), Decimal(2000)),
                            MONEY, FX, DAY, self.fees, PARTICIPATION)
        self.assertLess(outlay, MONEY)
        self.assertIsNone(choose_order([self.candidate], set(), MONEY, FX, DAY, self.fees))

    def test_gap_thin_open_or_fx_move_can_reject_the_order(self):
        order = BuyOrder(self.candidate, Decimal(3), Decimal('90.90'))
        for price, volume, fx in ((91, 2000, FX), (90, 200, FX), (90, 2000, Decimal(1))):
            with self.subTest(price=price, volume=volume, fx=fx):
                self.assertIsNone(buy_outlay(order, ExecutionPrint(Decimal(price), Decimal(volume)),
                                              MONEY, fx, DAY, self.fees, PARTICIPATION))

    def test_stale_fees_and_unresolved_exits_do_not_create_trades(self):
        at_close = ExecutionPrint(Decimal(100), Decimal(2000))
        with self.assertRaises(ValueError):
            sale_proceeds(Decimal(3), at_close, FX, date(2026, 1, 6), self.fees, PARTICIPATION)
        with self.assertRaises(ValueError):
            sale_proceeds(Decimal('3.5'), at_close, FX, DAY, self.fees, PARTICIPATION)
        net = sale_proceeds(Decimal(3), at_close, FX, DAY, self.fees, PARTICIPATION)
        self.assertLess(net, Decimal(300) / FX)

    def test_entry_quantity_must_be_positive_and_whole(self):
        for shares in ('0', '-1', '0.5'):
            with self.subTest(shares=shares), self.assertRaises(ValueError):
                BuyOrder(self.candidate, Decimal(shares), Decimal('90.90'))
