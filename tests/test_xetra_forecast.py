from decimal import Decimal
from hashlib import sha256
import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pm_scraper.investment.backtest import fit_xetra_forecast
from pm_scraper.investment.report import BUY_XETRA_REVIEW_MISSING, collect, markdown
from pm_scraper.investment.research import (
    EVALUATION_VERSION, XETRA_PILOT_SCOPE, research_digest, market_recommendations,
    promotion_valid, timestamp,
)

START = date(2026, 1, 2)
END = date(2026, 5, 15)
NOW = timestamp('2026-12-01T06:00:00Z')
FORECAST = {'method': 'median-gross-price-return-v1', 'strategy': 'momentum-v1', 'training_sha256': 'a' * 64,
            'training_start': str(START), 'training_end': str(END), 'holding_days': 7, 'budget_eur': '250',
            'minimum_score': '0.5', 'observations': 25, 'gross_price_return': '0.12'}


class XetraForecastTests(unittest.TestCase):
    def setUp(self):
        dates = {'research_cutoff': '2026-05-15T21:00:00Z', 'holdout_start': '2026-06-01T00:00:00Z',
                 'holdout_end': '2026-11-30T00:00:00Z'}
        self.evaluation = {'dataset_scope': XETRA_PILOT_SCOPE, 'forecast_sha256': research_digest(FORECAST),
                           'dataset_sha256': 'c' * 64, 'evaluator_commit': 'b' * 40, 'version': 'momentum-v1',
                           'universe': 'market', 'mode': 'frozen_holdout', 'evaluation_version': EVALUATION_VERSION,
                           'horizon_days': 7, 'budget_eur': '250', 'minimum_score': '0.5',
                           'test_start': '2026-06-01', 'test_end': '2026-11-30',
                           'issues': [], 'metrics': {'observations': 20, 'excess_return': '.03'}}
        self.evaluation.update(holdout_plan_sha256='e' * 64, execution_ledger_sha256='d' * 64, registration={
            'run_id': '123', 'plan_sha256': 'e' * 64, 'registered_at': '2026-05-20T08:30:00Z',
        })
        self.promotion = {
            'version': 'momentum-v1', 'minimum_score': '0.5', 'holding_days': 7,
            'independent_test_report': 'https://example.test/fixture', 'forecast': dict(FORECAST),
            'evidence': {**dates, 'evaluation': self.evaluation, 'point_in_time': True,
                         'survivorship_controlled': True, 'execution_costs_validated': True,
                         'independently_reviewed': True},
        }

    def test_training_refuses_unpinned_or_insufficient_data_and_holdout_overlap(self):
        data = {'dataset_scope': XETRA_PILOT_SCOPE, 'holdout_plan': {'test_start': '2026-06-01'}}
        raw = json.dumps(data).encode()
        digest = sha256(raw).hexdigest()
        opts = dict(start=START, end=END, horizon=7, budget='250', minimum_score='0.5')
        metrics = {'observations': 25, 'excess_return': '.03', 'median_gross_price_return': '0.12'}
        with patch('pm_scraper.investment.backtest.evaluate', return_value={'issues': [], 'metrics': metrics}):
            self.assertEqual(fit_xetra_forecast(raw, expected_sha256=digest, **opts),
                             dict(FORECAST, training_sha256=digest))
            with self.assertRaisesRegex(ValueError, 'digest'):
                fit_xetra_forecast(raw, expected_sha256='0' * 64, **opts)
            with self.assertRaisesRegex(ValueError, 'overlaps'):
                fit_xetra_forecast(raw, expected_sha256=digest, **dict(opts, end=date(2026, 6, 1)))
            metrics['observations'] = 19
            with self.assertRaisesRegex(ValueError, 'checks'):
                fit_xetra_forecast(raw, expected_sha256=digest, **opts)

    def test_promotion_rejects_forecast_changes_or_overlapping_research(self):
        self.assertTrue(promotion_valid(self.promotion, NOW, '250', universe='market'))
        self.promotion['forecast']['gross_price_return'] = '.13'
        self.assertFalse(promotion_valid(self.promotion, NOW, '250', universe='market'))
        self.promotion['forecast']['training_end'] = '2026-06-01'
        self.evaluation['forecast_sha256'] = research_digest(self.promotion['forecast'])
        self.assertFalse(promotion_valid(self.promotion, NOW, '250', universe='market'))

    def test_promotion_rejects_mismatched_or_retrospective_plan_registration(self):
        registration = self.evaluation['registration']
        registration['registered_at'] = '2026-06-01T01:00:00Z'
        self.assertFalse(promotion_valid(self.promotion, NOW, '250', universe='market'))
        registration['registered_at'] = '2026-05-20T08:30:00Z'
        registration['plan_sha256'] = 'f' * 64
        self.assertFalse(promotion_valid(self.promotion, NOW, '250', universe='market'))
        registration['plan_sha256'] = self.evaluation['holdout_plan_sha256']
        del self.evaluation['execution_ledger_sha256']
        self.assertFalse(promotion_valid(self.promotion, NOW, '250', universe='market'))

    @staticmethod
    def fixture_rows():
        fee = {'zero_turnover_eur': '0', 'commission': '0', 'minimum_eur': '0',
               'conversion': '0', 'commission_basis': 'full_order',
               'source': 'https://example.test/costs', 'effective': '2026-01-01'}
        costs = dict.fromkeys(('half_spread', 'slippage', 'transaction_tax', 'exchange_fee_eur'), '0')
        rows = [dict(ticker=f'T{i}', name=f'Test Equity {i}', isin=f'DE00000000{i:02d}', exchange='XETR',
                     issuer_country='DE', currency='EUR', security_type='common_stock', listing_status='active',
                     provider_symbol=f'test{i}', listing_checked_at=NOW.isoformat(),
                     quoted_at='2026-11-30T16:30:00Z', signal_available_at=NOW.isoformat(),
                     price='100', fx_eur='1', region='Germany', sector='Industrials', momentum_126=i,
                     execution_type='fully_paid_cash_equity', additional_liability=False, lot_size='1',
                     minimum_notional='0', expense_verified=True, fee_schedule=fee, monthly_turnover_eur='0',
                     exit_fx_scenario='1', buy_costs=costs, sell_costs=costs, sources=['https://example.test/data'],
                     thesis='Fixture thesis', early_exit='Fixture condition', downside='Fixture downside',
                     risks='Fixture risk') for i in range(6)]
        rows.append(dict(rows[-1], exchange='XNYS', momentum_126=100))
        return rows

    def test_qualified_forecast_outputs_top_xetra_signal_and_no_other_exchange(self):
        rows = self.fixture_rows()
        policy = {'order_size_eur': '250', 'promotion': self.promotion}
        [pick] = market_recommendations(rows, NOW, policy)
        self.assertTrue(pick['forecast_only'])
        self.assertEqual((pick['symbol'], Decimal(pick['target'])), ('XETR:T5', Decimal('112')))
        self.assertFalse(market_recommendations(rows, timestamp('2026-12-01T09:00:00Z'), policy))

    def test_report_uses_reviewed_local_screen_and_never_falls_back_to_external_buy_rows(self):
        with TemporaryDirectory() as folder:
            config = Path(folder) / 'config'
            config.mkdir()
            (config / 'investment.json').write_text(json.dumps({
                'order_size_eur': '250', 'promotion': self.promotion, 'max_buys': 10, 'reconciliation_days': 7,
            }))
            archive = Path(folder) / 'state.sqlite3'
            rows = self.fixture_rows()
            with (patch('pm_scraper.investment.report.fetch_catalog', return_value=None),
                  patch('pm_scraper.investment.report.confirmed_terms', return_value=None),
                  patch('pm_scraper.investment.report.private_portfolio', return_value=([], [], 7, [], None)),
                  patch('pm_scraper.investment.report.market_rows', return_value={'rows': rows}) as feed,
                  patch('pm_scraper.investment.report.archive_session', return_value=(127, set())),
                  patch('pm_scraper.investment.report.archive_coverage', return_value={
                      'consecutive_benchmark_opens': 127, 'required_sessions': 127,
                      'latest_expected': '2026-11-30', 'gaps': {},
                  }),
                  patch('pm_scraper.investment.report.reviewed_market_rows', return_value=None) as local):
                empty = collect(folder, NOW.isoformat(), market_archive=archive)
                self.assertEqual(empty[0], [])
                self.assertIn(BUY_XETRA_REVIEW_MISSING, markdown(empty))
                local.return_value = rows[:-1]
                feed.return_value = None
                qualified = collect(folder, NOW.isoformat(), market_archive=archive)
                self.assertEqual(len(qualified[0]), 1)
                report_body = markdown(qualified)
                self.assertIn('XETR:T5', report_body)
                self.assertIn('Entry range', report_body)
                self.assertIn('Planned exit', report_body)
