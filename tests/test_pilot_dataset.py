from datetime import date
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

from pm_scraper.investment.backtest import evaluate_frozen
from pm_scraper.investment.observations import BENCHMARK_ISIN
from pm_scraper.investment.pilot_dataset import compile_dataset, required_sessions

SOURCE = 'https://example.test/fixture'
SYMBOL = 'DE0007164600'
FIRST = date(2026, 11, 6)
START = date(2026, 11, 9)
ENTRY = '2026-11-09'
EXIT = '2026-11-16'
END = date(2026, 11, 20)


class XetraPilotDatasetTests(unittest.TestCase):
    def setUp(self):
        self.snapshots = []
        self.evidence = {
            'coverage_start': str(FIRST), 'coverage_end': str(END), 'research_through': str(FIRST),
            'benchmark': {}, 'executions': {SYMBOL: {}},
            'holdout_plan': {'test_start': str(START), 'test_end': str(END), 'universe': 'market',
                             'version': 'momentum-v1', 'horizon_days': 7, 'budget_eur': '250',
                             'minimum_score': '0.5'},
            'fees': {'fixture': {'source': SOURCE, 'effective': str(FIRST), 'verified_through': str(END),
                                 'zero_turnover_eur': '0', 'commission': '0', 'minimum_eur': '0',
                                 'conversion': '0', 'commission_basis': 'full_order'}},
        }
        costs = dict.fromkeys(('half_spread', 'slippage', 'transaction_tax', 'exchange_fee_eur'), '0')
        for date_value in required_sessions(FIRST, END):
            day = date_value.isoformat()
            raw_price = '100' if day < EXIT else '55'
            factor = '1' if day < EXIT else '2'
            self.snapshots.append({'schema_version': 2, 'exchange': 'XETR', 'price_session': day,
                                   'benchmark': {'isin': BENCHMARK_ISIN, 'observed_price_bar': {'open_price_eur': '200'}},
                                   'prices': {SYMBOL: {'open_price_eur': raw_price, 'opened_at': day + 'T08:01:00Z'}}})
            self.evidence['benchmark'][day] = {'source': SOURCE, 'isin': BENCHMARK_ISIN, 'raw_open_eur': '200',
                                               'total_return_level_eur': '200'}
            self.evidence['executions'][SYMBOL][day] = {
                'isin': SYMBOL, 'source': SOURCE, 'open_eur': raw_price, 'share_factor': factor,
                'prior_monthly_turnover_eur': '0', 'cumulative_net_cash_eur': '0', 'fee_schedule': 'fixture',
                'liquidity_ok': True, 'costs': costs,
            }
        self.signals = [{'cutoff': ENTRY + 'T04:30:00Z', 'rows': [
            dict(market_symbol=f'XETR:STOCK{i}', provider_symbol=SYMBOL if i == 4 else f'fixture{i}',
                 currency='EUR', minimum='1', quantity_step='1', momentum_126=i, region='Germany',
                 sector='Technology', execution_type='fully_paid_cash_equity', additional_liability=False,
                 tradable_at_cutoff=True, available_at=ENTRY + 'T04:00:00Z') for i in range(5)
        ]}]

    def evaluate(self):
        with patch('pm_scraper.investment.pilot_dataset.build_signals', return_value=self.signals):
            dataset = compile_dataset(self.snapshots, {}, self.evidence)
        payload = json.dumps(dataset).encode()
        return evaluate_frozen(payload, expected_sha256=sha256(payload).hexdigest(), start=START, end=END)

    def test_sizes_raw_entry_and_reconciles_split_on_exit(self):
        result = self.evaluate()
        self.assertEqual(result['issues'], [])
        self.assertEqual(result['metrics']['observations'], 1)
        self.assertAlmostEqual(result['metrics']['annualised_return'], (1.08 ** (365 / 11)) - 1)
        self.assertFalse(result['eligible_for_promotion'])

    def test_missing_intended_open_and_wrong_benchmark_do_not_pass(self):
        del self.evidence['executions'][SYMBOL][ENTRY]
        self.evidence['benchmark'][EXIT]['raw_open_eur'] = '201'
        result = self.evaluate()
        self.assertEqual(result['metrics']['observations'], 0)
        self.assertIn('Missing the scheduled Xetra entry session', result['issues'])
        self.assertIn(EXIT + ' · Missing or unmatched EUR total-return benchmark level', result['issues'])

    def test_frozen_forecast_requires_costs_known_at_decision_moment(self):
        from pm_scraper.investment.research import forecast_digest

        model = {'method': 'median-gross-price-return-v1', 'strategy': 'momentum-v1', 'training_sha256': 'a' * 64,
                 'training_start': '2026-01-02', 'training_end': '2026-11-06', 'holding_days': 7,
                 'budget_eur': '250', 'minimum_score': '0.5', 'observations': 25, 'gross_price_return': '0.12'}
        self.evidence['holdout_plan']['forecast'] = model
        top = self.signals[0]['rows'][-1]
        top['reference_price_eur'] = '100'
        self.assertTrue(self.evaluate()['issues'])
        costs = self.evidence['executions'][SYMBOL][ENTRY]['costs']
        top['order_terms'] = {'available_at': ENTRY + 'T04:00:00Z', 'fee_schedule': 'fixture',
                              'monthly_turnover_eur': '0', 'buy_costs': costs, 'sell_costs': costs}
        result = self.evaluate()
        self.assertEqual(result['forecast_sha256'], forecast_digest(model))
        self.assertEqual(result['issues'], [])
        self.assertEqual(result['metrics']['observations'], 1)
        top['order_terms']['available_at'] = ENTRY + 'T09:00:00Z'
        self.assertTrue(self.evaluate()['issues'])

    def test_needs_evidence_for_terminal_value_even_when_zero(self):
        settlement = '2026-11-11'
        self.evidence['executions'][SYMBOL][settlement] = {
            'isin': SYMBOL, 'source': SOURCE, 'share_factor': '1', 'cumulative_net_cash_eur': '0',
            'settled_at': settlement + 'T12:00:00Z', 'delisting_settlement': True,
            'net_settlement_eur_per_share': '0',
        }
        for day in list(self.evidence['executions'][SYMBOL]):
            if day > settlement:
                del self.evidence['executions'][SYMBOL][day]
        self.assertTrue(self.evaluate()['issues'])
        self.evidence['executions'][SYMBOL][settlement]['settlement_documented'] = True
        result = self.evaluate()
        self.assertEqual(result['issues'], [])
        self.assertEqual(result['metrics']['observations'], 1)
        self.assertAlmostEqual(result['metrics']['annualised_return'], (.2 ** (365 / 11)) - 1)
