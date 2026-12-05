from datetime import date
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pm_scraper.investment.us_weekly_plan import VERIFIED_UNIVERSE_VERSION, load_plan


PLAN = Path(__file__).resolve().parents[1] / 'config' / 'us-weekly-reversal.json'


class UsPlanTests(unittest.TestCase):
    def test_only_a_distinct_version_can_filter_before_ranking(self):
        baseline = load_plan(PLAN)
        config = baseline.config | {'universe_policy': 'verified_before_ranking'}
        with TemporaryDirectory() as temp:
            path = Path(temp, 'plan.json')
            path.write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError, 'strategy or benchmark'):
                load_plan(path)
            path.write_text(json.dumps(config | {'version': VERIFIED_UNIVERSE_VERSION,
                                                'entry_policy': 'observed_opening_minute'}))
            self.assertNotEqual(load_plan(path).digest, baseline.digest)

    def test_sell_fee_cutovers_and_both_cost_scenarios(self):
        plan = load_plan(PLAN)
        old = plan.costs(date(2025, 12, 31), 'sell', 'base')
        new = plan.costs(date(2026, 1, 2), 'sell', 'base')
        sec = plan.costs(date(2026, 4, 6), 'sell', 'base')
        stress = plan.costs(date(2026, 4, 6), 'buy', 'stress')
        self.assertEqual(old.regulatory_per_share_usd, Decimal('0.000166'))
        self.assertEqual(new.regulatory_per_share_usd, Decimal('0.000195'))
        self.assertEqual(sec.transaction_value_rate, Decimal('0.0000206'))
        self.assertEqual(stress.transaction_value_rate, 0)
        self.assertGreater(stress.price_penalty, sec.price_penalty)
        self.assertEqual(stress.conversion_min_usd, Decimal(2))
        self.assertEqual(stress.conversion_spread, Decimal('.0002'))

    def test_refuses_a_gap_in_the_declared_fee_periods(self):
        plan = json.loads(PLAN.read_bytes())
        plan['sell_fees'][1]['effective'] = '2026-01-02'
        with TemporaryDirectory() as temp:
            path = Path(temp, 'plan.json')
            path.write_text(json.dumps(plan))
            with self.assertRaises(ValueError):
                load_plan(path)
