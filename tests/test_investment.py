from datetime import date, datetime, timezone
from decimal import Decimal
import json
import os
import runpy
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pm_scraper.investment.backtest import evaluate
from pm_scraper.investment.catalog import current_document, parse_catalog
from pm_scraper.investment.portfolio import exits, replay
from pm_scraper.investment.report import attach
from pm_scraper.investment.research import recommendations, trading_cost, scores

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 1)
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
CATALOG = """
Ações
AAPL.US Apple Inc US0378331005 USD 1 USD 15:30 - 22:00 2ª feira a 6ª feira
HALT.US* Closed Inc US0378331005 USD 1 USD - 2ª feira a 6ª feira
ETF, ETN, ETC
ETF.US An ETF US0000000001 USD ETF 1 USD 15:30 - 22:00 2ª feira a 6ª feira
ETN.US An ETN US0000000002 USD ETN 1 USD 15:30 - 22:00 2ª feira a 6ª feira
direitos fracionados relativos a ações
AAPL.US Apple Inc US0378331005 USD 5 USD 0.0001 15:30 - 22:00 2ª feira a 6ª feira
Direitos fracionários relativos a ETF, ETN e ETC
"""


class InvestmentTests(unittest.TestCase):
    def test_pages_package_excludes_private_files_and_rejects_privileged_keys(self):
        packager = runpy.run_path(str(ROOT / 'scripts/investment-ui/package-pages.py'))
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
            dashboard = root / packager['DASHBOARD']
            paths = [dashboard / name for name in packager['DASHBOARD_FILES']]
            paths.extend(dashboard / 'reader-assets' / name for name in packager['READER_FILES'])
            paths.extend([root / 'site/index.html', dashboard / 'review.xlsx', dashboard / 'settings.json',
                          root / 'site/local-portfolio.csv', dashboard / 'reader-assets/private.csv'])
            for path in paths:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('fixture', encoding='utf-8')
            subprocess.run(['git', 'add', 'site/index.html', 'site/investment/review.xlsx'], cwd=root, check=True)
            public = root / 'public'
            with self.assertRaisesRegex(ValueError, 'publishable key'):
                packager['stage'](root, public, 'https://fixture.supabase.co', 'sb_secret_fixture')
            self.assertFalse(public.exists())
            packager['stage'](root, public, 'https://fixture.supabase.co', 'sb_publishable_fixture')
            self.assertTrue((public / 'index.html').is_file())
            self.assertTrue((public / 'investment/reader-assets/languages/por.traineddata.gz').is_file())
            self.assertFalse((public / 'local-portfolio.csv').exists())
            self.assertFalse((public / 'investment/review.xlsx').exists())
            self.assertFalse((public / 'investment/reader-assets/private.csv').exists())
            self.assertEqual(json.loads((public / 'investment/settings.json').read_text()),
                             {'url': 'https://fixture.supabase.co', 'key': 'sb_publishable_fixture'})

    def test_scoped_reporter_authenticates_once_and_reuses_the_session(self):
        from pm_scraper.investment.report import private_portfolio, reporter_session, save_daily

        self.addCleanup(reporter_session.cache_clear)
        variables = {'INVESTMENT_SUPABASE_URL': 'https://fixture.supabase.co',
                     'INVESTMENT_SUPABASE_PUBLISHABLE_KEY': 'sb_publishable_fixture',
                     'INVESTMENT_REPORTER_EMAIL': 'fixture@example.com', 'INVESTMENT_REPORTER_PASSWORD': 'fixture'}
        with patch.dict(os.environ, variables, clear=True), patch('pm_scraper.investment.report.read_url') as request:
            request.side_effect = [b'{"access_token":"fixture.token"}',
                                   b'{"accounts":[],"archived":[],"reminder":14,"previous_sells":[]}', b'']
            self.assertEqual(private_portfolio(TODAY), ([], [], 14, [], None))
            save_daily(([], [], [], None, None, {}, [], None), NOW.isoformat())
        login, read, save = request.call_args_list
        self.assertTrue(login.args[0].endswith('/auth/v1/token?grant_type=password'))
        self.assertTrue(read.args[0].endswith('/rpc/read_corrida_daily_inputs'))
        self.assertEqual(read.kwargs['headers']['Authorization'], 'Bearer fixture.token')
        self.assertEqual(json.loads(read.kwargs['payload']), {'p_before': TODAY.isoformat()})
        self.assertTrue(save.args[0].endswith('/rpc/save_corrida_daily_report'))
        self.assertEqual(save.kwargs['headers']['Authorization'], 'Bearer fixture.token')
        self.assertEqual(json.loads(save.kwargs['payload'])['p_report_date'], TODAY.isoformat())

    def test_incomplete_reporter_does_not_fall_back_to_service_role(self):
        from pm_scraper.investment.report import private_portfolio

        variables = {'INVESTMENT_SUPABASE_URL': 'https://fixture.supabase.co',
                     'INVESTMENT_SUPABASE_SERVICE_KEY': 'fixture', 'INVESTMENT_OWNER_ID': 'fixture',
                     'INVESTMENT_REPORTER_EMAIL': 'fixture@example.com'}
        with patch.dict(os.environ, variables, clear=True), patch('pm_scraper.investment.report.read_url') as request:
            with self.assertRaisesRegex(ValueError, 'Incomplete portfolio reporter'):
                private_portfolio(TODAY)
        request.assert_not_called()

    def test_select_effective_document_and_isolate_share_tables(self):
        index = '''<a href="/past.pdf">Instrumentos de Mercado Organizado – OMI<span>24.11.2026</span></a>
                   <a href="/future.pdf">Instrumentos de Mercado Organizado – OMI<span>24.12.2026</span></a>'''
        self.assertEqual(current_document(index, TODAY),
                         (date(2026, 11, 24), 'https://www.xtb.com/past.pdf'))
        rows = parse_catalog(CATALOG)
        self.assertEqual(set(rows), {'AAPL.US', 'HALT.US'})
        self.assertEqual(rows['AAPL.US'].fraction_step, Decimal('.0001'))
        self.assertEqual(rows['AAPL.US'].fraction_minimum, Decimal(5))
        self.assertTrue(rows['HALT.US'].close_only)
        self.assertEqual(rows['HALT.US'].restriction, 'close_only')

    def test_compare_verified_catalogues_and_detect_identity_changes(self):
        from dataclasses import replace
        from pm_scraper.investment.catalog import catalogue_changes

        updated = CATALOG.replace(
            'HALT.US* Closed Inc US0378331005 USD 1 USD -',
            'PAUSE.US Negociação suspensa Mock Inc US0000000003 USD 1 USD -',
        )
        current = parse_catalog(updated)
        previous = parse_catalog(CATALOG)
        self.assertEqual(current['PAUSE.US'].restriction, 'suspended')
        current['AAPL.US'] = replace(current['AAPL.US'], isin='US0000000004')
        self.assertEqual(catalogue_changes({'instruments': current, 'previous': {'instruments': previous}}),
                         {'added': {'PAUSE.US'}, 'absent': {'HALT.US'}, 'changed': {'AAPL.US'},
                          'identity_changed': {'AAPL.US'}})

    def test_unavailable_previous_catalogue_does_not_discard_current_catalogue(self):
        from pm_scraper.investment.catalog import fetch_catalog

        index = b'''<a href="/past.pdf">Instrumentos de Mercado Organizado - OMI 24.11.2026</a>
                     <a href="/current.pdf">Instrumentos de Mercado Organizado - OMI 30.11.2026</a>'''

        def read(effective, url):
            if url.endswith('past.pdf'):
                raise ValueError('fixture')
            return {'effective': effective, 'instruments': parse_catalog(CATALOG)}

        with patch('pm_scraper.investment.catalog.read_url', return_value=index), \
             patch('pm_scraper.investment.catalog.read_catalog', side_effect=read):
            result = fetch_catalog(TODAY)
        self.assertEqual(result['effective'], date(2026, 11, 30))
        self.assertTrue(result['previous_unavailable'])

    def test_catalogue_restrictions_keep_date_reminders_and_allow_verified_close_only_quotes(self):
        from dataclasses import replace
        from pm_scraper.investment.report import collect

        shares = parse_catalog(CATALOG)
        previous = dict(shares)
        base = shares['AAPL.US']
        shares.update({
            'AAPL.US': replace(base, isin='US0000000004'),
            'PAUSE.US': replace(base, symbol='PAUSE.US', close_only=True, restriction='suspended'),
            'FEED.US': replace(base, symbol='FEED.US'),
        })
        accounts = [dict(portfolio_member='cucu', latest_as_of='2026-11-30', complete_as_of=None,
                         holdings=[dict(symbol=symbol, quantity='1.5', as_of='2026-11-30', upload_id=symbol,
                                        currency='USD', target='90', exit_on='2026-12-01')
                                   for symbol in shares])]
        statuses = {'HALT.US': 'close_only', 'FEED.US': 'suspended'}
        feed = [dict(xtb_symbol=symbol, currency='USD', isin=instrument.isin, exchange='XNYS',
                     provider_symbol=symbol, broker_status=statuses.get(symbol, 'active'),
                     broker_checked_at='2026-11-30T21:00:00Z', quoted_at='2026-11-30T20:00:00Z',
                     price='100', fx_eur='.9') for symbol, instrument in shares.items()]
        catalogue = dict(instruments=shares, excluded=[], effective='2026-11-30',
                         previous=dict(instruments=previous, effective='2026-11-24'))
        with patch('pm_scraper.investment.report.fetch_catalog', return_value=catalogue), \
             patch('pm_scraper.investment.report.private_portfolio', return_value=(accounts, [], 7, [], None)), \
             patch('pm_scraper.investment.report.market_rows', return_value=dict(rows=feed)), \
             patch('pm_scraper.investment.report.confirmed_terms', return_value={'source': 'fixture'}), \
             patch('pm_scraper.investment.report.market_recommendations', return_value=[]) as recommend:
            _, sells, _, _, _, _, notes, _ = collect(ROOT, NOW.isoformat())
        self.assertEqual(recommend.call_args.args[0], feed)
        self.assertEqual({row['lot'].symbol: row['price'] for row in sells},
                         {'AAPL.US': None, 'FEED.US': None, 'HALT.US': Decimal('100'), 'PAUSE.US': None})
        self.assertIn('AAPL.US changed ISIN or currency in the XTB catalogue. Verify the holding.', notes)
        self.assertIn('PAUSE.US is listed as suspended by XTB.', notes)
        self.assertIn('FEED.US is reported as suspended by the verified broker feed.', notes)

    def test_existing_etfs_are_marked_and_monitored_but_excluded_from_buys(self):
        from pm_scraper.investment.report import collect, markdown

        funds = {}
        shares = parse_catalog(CATALOG, monitored_etfs=funds)
        self.assertEqual(set(funds), {'ETF.US'})
        accounts = [dict(portfolio_member='cucu', latest_as_of='2026-11-30', complete_as_of=None,
                         holdings=[dict(symbol='ETF.US', quantity='1.5', as_of='2026-11-30',
                                        upload_id='fund-upload', currency='USD', target='90')])]
        quote = dict(xtb_symbol='ETF.US', currency='USD', isin=funds['ETF.US'].isin,
                     exchange='XNYS', provider_symbol='FIXTURE', broker_status='active',
                     broker_checked_at='2026-11-30T21:00:00Z', quoted_at='2026-11-30T20:00:00Z',
                     price='100', fx_eur='.9')
        with patch('pm_scraper.investment.report.fetch_catalog',
                   return_value=dict(instruments=shares, monitored_etfs=funds, excluded=[])), \
             patch('pm_scraper.investment.report.private_portfolio', return_value=(accounts, [], 7, [], None)), \
             patch('pm_scraper.investment.report.market_rows', return_value=dict(rows=[quote])), \
             patch('pm_scraper.investment.report.confirmed_terms', return_value={'source': 'fixture'}), \
             patch('pm_scraper.investment.report.market_recommendations', return_value=[]) as recommend:
            snapshot = collect(ROOT, NOW.isoformat())
        self.assertEqual(recommend.call_args.args[0], [quote])
        self.assertEqual(snapshot[1][0]['reason'], 'Recorded target reached')
        self.assertEqual(snapshot[4], Decimal('135.00'))
        self.assertIn('Market value of confirmed holdings €135.00', markdown(snapshot))

    def test_xetra_reference_prices_a_holding_without_triggering_a_trade(self):
        from dataclasses import replace
        from pm_scraper.investment.report import collect, markdown

        share = replace(parse_catalog(CATALOG)['AAPL.US'], symbol='TEST.DE', currency='EUR')
        catalog = dict(instruments={share.symbol: share}, excluded=[])
        accounts = [dict(portfolio_member='corrida', latest_as_of='2026-11-30', complete_as_of=None,
                         holdings=[dict(symbol=share.symbol, quantity='2', as_of='2026-11-30',
                                        upload_id='test-upload', currency='EUR', target='90')])]
        references = {share.isin: {'price_eur': Decimal('100'), 'quoted_at': '2026-11-30T16:30:00Z'}}
        with (patch('pm_scraper.investment.report.fetch_catalog', return_value=catalog),
              patch('pm_scraper.investment.report.private_portfolio', return_value=(accounts, [], 7, [], None)),
              patch('pm_scraper.investment.report.market_rows', return_value=None),
              patch('pm_scraper.investment.report.confirmed_terms', return_value=None),
              patch('pm_scraper.investment.report.fetch_references', return_value=references)):
            snapshot = collect(ROOT, NOW.isoformat())
        buys, sells, _, _, value, _, _, _ = snapshot
        self.assertEqual((buys, sells, value), ([], [], None))
        self.assertIn('delayed Xetra reference €200.00 (2026-11-30 16:30 UTC)', markdown(snapshot))

    def test_partial_sale_then_exit_and_close(self):
        buy = dict(id=1, kind='buy', occurred_at='2026-11-16T08:00:00Z', symbol='AAPL.US',
                   quantity='0.5', price='100', currency='USD', fx_eur='.9', fee_eur='1',
                   exit_on='2026-12-01', thesis='Fixture thesis')
        sale = dict(buy, id=2, kind='sell', occurred_at='2026-11-29T08:00:00Z', quantity='0.2',
                    price='120', fee_eur='.5')
        result = replay([sale, buy], TODAY)
        self.assertEqual(result.realised, Decimal('2.7'))
        alerts, upcoming = exits(result, TODAY, {})
        self.assertEqual(alerts[0]['lot'].quantity, Decimal('.3'))
        self.assertTrue(alerts[0]['due'])
        self.assertFalse(upcoming)
        closed = replay([buy, sale, dict(sale, id=3, quantity='0.3')], TODAY)
        self.assertFalse(exits(closed, TODAY, {})[0])
        with self.assertRaises(ValueError):
            replay([buy, dict(sale, quantity='1')], TODAY)

    def test_cost_threshold_and_unpromoted_scores(self):
        fee = {'zero_turnover_eur': '100000', 'commission': '.002', 'minimum_eur': '10', 'conversion': '.005',
               'commission_basis': 'excess_only'}
        legs = {'half_spread': '.001', 'slippage': '.001', 'transaction_tax': '.001', 'exchange_fee_eur': '1'}
        self.assertEqual(trading_cost(1000, 99000, 'USD', fee, legs), Decimal(9))
        self.assertEqual(trading_cost(1000, 99001, 'USD', fee, legs), Decimal(19))
        self.assertEqual(trading_cost(10000, 95000, 'EUR', fee, legs), Decimal(41))
        self.assertEqual(trading_cost(10000, 100000, 'EUR', fee, legs), Decimal(51))
        self.assertEqual(trading_cost(10000, 95000, 'EUR', dict(fee, commission_basis='full_order'), legs), Decimal(51))
        rows = [dict(xtb_symbol=f'T{i}.US', sector='Industrials', region='US', fcf_yield=i,
                     roic=i, momentum_126=i, revenue_growth=i, interest_coverage=i) for i in range(5)]
        self.assertEqual(scores(rows)[0][1]['xtb_symbol'], 'T4.US')
        self.assertEqual(recommendations(rows, {}, NOW, {'promotion': None}), [])

    def test_forward_execution_and_holdout_boundary(self):
        cost = {'half_spread': 0, 'slippage': 0, 'transaction_tax': 0, 'exchange_fee_eur': 0}
        schedule = {'zero_turnover_eur': 100000, 'commission': 0, 'minimum_eur': 0, 'conversion': 0,
                    'commission_basis': 'excess_only'}
        def point(day, price):
            return {'open_at': f'2026-03-{day:02d}T14:00:00Z', 'open': price, 'fx_eur': 1,
                    'liquidity_ok': True, 'cumulative_net_cash_eur': 0, 'fee_schedule': 'fixture',
                    'prior_monthly_turnover_eur': 0, 'costs': cost}
        candidates = [
            {'xtb_symbol': f'T{i}.DE', 'provider_symbol': f'T{i}', 'sector': 'Industrials',
             'region': 'EU', 'tradable_at_cutoff': True, 'available_at': '2026-03-01T10:00:00Z',
             'currency': 'EUR', 'fcf_yield': i, 'quantity_step': '1', 'minimum': '1',
             'execution_type': 'fully_paid_cash_equity', 'additional_liability': False}
            for i in range(5)
        ]
        candidates.append(dict(candidates[0], fcf_yield=100, available_at='2026-03-02T10:00:00Z'))
        candidates.append(dict(candidates[0], fcf_yield=101, additional_liability=True))
        data = {
            'research_through': '2026-02-28',
            'benchmark': {'name': 'Fixture EUR TR', 'total_return_eur': True,
                          'levels': {'2026-02-27': 100, '2026-03-02': 100, '2026-03-09': 101, '2026-03-30': 104}},
            'fees': {'fixture': schedule},
            'signals': [{'cutoff': '2026-03-01T16:00:00Z', 'rows': candidates}],
            'bars': {'T4': [point(9, 110), point(1, 25), point(2, 100)]},
        }
        import json
        from hashlib import sha256
        from pm_scraper.investment.backtest import evaluate_frozen

        data['holdout_plan'] = {'version': 'value-v1', 'horizon_days': 7, 'budget_eur': '250',
                                'minimum_score': '0.5', 'test_start': '2026-03-01', 'test_end': '2026-03-30'}
        raw = json.dumps(data).encode()
        digest = sha256(raw).hexdigest()
        frozen = evaluate_frozen(raw, expected_sha256=digest, start=date(2026, 3, 1), end=date(2026, 3, 30))
        self.assertEqual(frozen['mode'], 'frozen_holdout')
        self.assertEqual(frozen['version'], 'value-v1')
        self.assertEqual(frozen['minimum_score'], '0.5')
        self.assertEqual(frozen['metrics']['observations'], 1)
        with self.assertRaisesRegex(ValueError, 'digest'):
            evaluate_frozen(raw + b' ', expected_sha256=digest, start=date(2026, 3, 1), end=date(2026, 3, 30))
        with self.assertRaisesRegex(ValueError, 'dates'):
            evaluate_frozen(raw, expected_sha256=digest, start=date(2026, 3, 2), end=date(2026, 3, 30))
        result = evaluate(data, horizon=7, start=date(2026, 3, 1),
                          end=date(2026, 3, 30), version='value-v1')
        self.assertEqual(result['metrics']['observations'], 1)
        self.assertEqual(result['metrics']['average_holding_days'], 7)
        self.assertFalse(result['eligible_for_promotion'])
        self.assertFalse(result['issues'])
        self.assertAlmostEqual(result['metrics']['annualised_return'], (1.08 ** (365 / 29)) - 1)
        self.assertAlmostEqual(result['metrics']['benchmark_annualised_return'], (1.04 ** (365 / 29)) - 1)
        self.assertAlmostEqual(result['metrics']['gross_notional_turnover_in_cohorts'], 1.68)
        self.assertEqual(result['metrics']['modeled_execution_costs_eur'], 0)
        del data['benchmark']['levels']['2026-03-30']
        missing = evaluate(data, horizon=7, start=date(2026, 3, 1),
                           end=date(2026, 3, 30), version='value-v1')
        self.assertIn('Missing benchmark levels at test window boundaries', missing['issues'])
        self.assertIsNone(missing['metrics']['excess_return'])
        data['benchmark']['levels']['2026-03-30'] = 104
        data['bars']['T4'] = [point(2, 100), dict(point(4, 0), delisting_settlement=True,
                                                 net_settlement_eur_per_share=0)]
        data['benchmark']['levels']['2026-03-04'] = 99
        delisted = evaluate(data, horizon=7, start=date(2026, 3, 1),
                            end=date(2026, 3, 30), version='value-v1', size=Decimal('200'))
        self.assertEqual(delisted['metrics']['annualised_return'], -1)
        self.assertEqual(delisted['metrics']['max_drawdown_at_cohort_exits'], -1)
        self.assertEqual(delisted['metrics']['average_holding_days'], 2)
        self.assertFalse(delisted['issues'])
        with self.assertRaises(ValueError):
            evaluate(data, horizon=7, start=date(2026, 2, 28), end=date(2026, 3, 30))

    def test_walk_forward_freezes_training_selection_and_preserves_a_losing_test(self):
        from pm_scraper.investment.backtest import evaluate_walk_forward, research_results

        costs = {'half_spread': 0, 'slippage': 0, 'transaction_tax': 0, 'exchange_fee_eur': 0}
        fees = {'zero_turnover_eur': 100000, 'commission': 0, 'minimum_eur': 0, 'conversion': 0,
                'commission_basis': 'excess_only'}
        prices = {2: 100, 9: 110, 11: 100, 18: 125, 22: 100, 29: 90}
        rows = [dict(xtb_symbol=f'T{i}.DE', provider_symbol=f'T{i}', sector='Industrials', region='EU',
                     tradable_at_cutoff=True, execution_type='fully_paid_cash_equity', additional_liability=False,
                     available_at='2026-03-01T10:00:00Z', currency='EUR', fcf_yield=i, quantity_step=1, minimum=1)
                for i in range(5)]
        fold = dict(train_start='2026-03-01', train_end='2026-03-20',
                    test_start='2026-03-21', test_end='2026-03-31')
        data = {
            'research_through': '2026-02-26',
            'benchmark': {'name': 'Fixture EUR TR', 'total_return_eur': True, 'levels': {
                '2026-02-27': 100, **{f'2026-03-{day:02d}': 100 for day in (*prices, 20, 31)},
            }},
            'fees': {'fixture': fees},
            'signals': [dict(cutoff=f'2026-03-{day:02d}T16:00:00Z', rows=rows) for day in (1, 10, 21)],
            'bars': {'T4': [dict(open_at=f'2026-03-{day:02d}T14:00:00Z', open=price, fx_eur=1, liquidity_ok=True,
                                 cumulative_net_cash_eur=0, fee_schedule='fixture', prior_monthly_turnover_eur=0,
                                 costs=costs) for day, price in prices.items()]},
            'walk_forward': {'minimum_train_observations': 2, 'folds': [fold]},
            'holdout_plan': {'test_start': '2026-04-02'},
        }
        start, end = date(2026, 3, 1), date(2026, 3, 31)
        result = evaluate_walk_forward(data, start=start, end=end)
        current = result['folds'][0]
        self.assertEqual(len(current['training']), 25)
        self.assertEqual(current['out_of_sample']['version'], 'value-v1')
        self.assertEqual(current['out_of_sample']['horizon_days'], 7)
        self.assertLess(current['out_of_sample']['metrics']['excess_return'], 0)
        self.assertFalse(result['eligible_for_promotion'])
        later = dict(data['bars']['T4'][-1], open_at='2026-04-03T14:00:00Z')
        data['bars']['T4'].extend([later, later])
        self.assertEqual(evaluate_walk_forward(data, start=start, end=end), result)
        data['walk_forward']['minimum_train_observations'] = 3
        self.assertIsNone(evaluate_walk_forward(data, start=start, end=end)['folds'][0]['out_of_sample'])
        data['walk_forward']['folds'].append(dict(fold, test_start='2026-03-30'))
        with self.assertRaisesRegex(ValueError, 'disjoint'):
            evaluate_walk_forward(data, start=start, end=end)
        data['walk_forward']['folds'].pop()
        with self.assertRaisesRegex(ValueError, 'frozen holdout'):
            evaluate_walk_forward(data, start=start, end=date(2026, 4, 3))
        with self.assertRaisesRegex(ValueError, 'frozen holdout'):
            research_results(data, start, date(2026, 4, 2))

    def test_timeout_keeps_remaining_report(self):
        draft = {'body_markdown': 'Jobs\n# Run notes\n\n- Saving: pending'}
        with patch('pm_scraper.investment.report.subprocess.run',
                   side_effect=subprocess.TimeoutExpired('fixture', 48)):
            attach(draft, ROOT, NOW.isoformat())
        body = draft['body_markdown']
        self.assertIn('Investment analysis was unavailable', body)
        self.assertLess(body.index('Jobs'), body.index('Daily Investment Report'))
        self.assertLess(body.index('Daily Investment Report'), body.index('Run notes'))

    def test_portfolio_access_notice_does_not_log_provider_output(self):
        draft = {'body_markdown': 'Jobs\n# Run notes\n'}
        report = '# Daily Investment Report\n\nNo portfolio upload on file.\n'
        result = subprocess.CompletedProcess([], 0, report, 'provider details\nportfolio-read-ok\n')
        with (patch('pm_scraper.investment.report.subprocess.run', return_value=result),
              patch('builtins.print') as log):
            attach(draft, ROOT, NOW.isoformat())
        log.assert_called_once_with(
            '::notice title=Investment portfolio access::The configured reporter could read the portfolio.')
        self.assertIn(report, draft['body_markdown'])

    def test_empty_buy_section_puts_validation_status_next_to_picks(self):
        from pm_scraper.investment.report import BUY_STRATEGY_PENDING, markdown

        warmup = 'Momentum data warm-up · 1 of 127 consecutive Xetra sessions.'
        report = markdown(([], [], [], None, None, {}, [BUY_STRATEGY_PENDING, warmup], None))
        buy_section = report.split('## Today’s buy recommendations', 1)[1].split('## Corrida’s portfolio', 1)[0]
        self.assertIn(BUY_STRATEGY_PENDING, buy_section)
        self.assertIn(warmup, buy_section)
        self.assertEqual(report.count(warmup), 1)

    def test_calendar_skips_us_market_holiday(self):
        from pm_scraper.investment.calendar import next_session

        self.assertEqual(next_session('XNYS', date(2026, 12, 25)), date(2026, 12, 28))
        self.assertIsNone(next_session('NOT-A-MIC', TODAY))

    def test_paper_respects_entry_band_and_does_not_change_actual_portfolio(self):
        from pm_scraper.investment.paper import simulate

        recommendation = {'symbol': 'AAPL.US', 'isin': 'US0378331005', 'currency': 'USD',
                          'cutoff': '2026-11-16T08:00:00Z', 'entry_low': '99', 'entry_high': '101',
                          'exit_on': '2026-11-20', 'quantity_step': '.0001', 'minimum': '1'}
        bar = {'open_at': '2026-11-16T13:00:00Z', 'price': '100', 'fx_eur': '1',
               'isin': recommendation['isin'], 'currency': 'USD', 'liquidity_ok': True,
               'buy_cost_eur': '1', 'sell_cost_eur': '1', 'net_distributions_eur_per_share': '0'}
        series = {'AAPL.US': [bar, dict(bar, open_at='2026-11-20T13:00:00Z', price='110')]}
        archive = [('2026-11-16', [recommendation])]
        paper = simulate(archive, series, NOW, '50')
        self.assertEqual(Decimal(paper['pnl_eur']), Decimal('2.90'))
        self.assertTrue(paper['positions'][0]['closed_at'])
        self.assertFalse(replay([], TODAY).lots)
        self.assertFalse(simulate(archive, {'AAPL.US': [dict(bar, price='105')]}, NOW, '50')['positions'])

    def test_fee_text_requires_both_commission_and_conversion(self):
        from pm_scraper.investment.fees import parse_terms

        html = ('<p>Em volumes de negociação mensal até 100.000 EUR (após, com. 0,2%, mín.10 EUR)</p>'
                '<p>Taxa de conversão de moeda</p><p>0,5%</p>')
        fees = parse_terms(html)
        self.assertEqual(fees['zero_turnover_eur'], Decimal(100000))
        self.assertEqual(fees['commission'], Decimal('.002'))
        self.assertEqual(fees['conversion'], Decimal('.005'))
        with self.assertRaises(ValueError):
            parse_terms('<p>0,5%</p>')
        with self.assertRaises(ValueError):
            parse_terms(html + '<p>Taxa de conversão de moeda 0,7%</p>')

    def test_fee_verification_requires_matching_effective_table_and_public_terms(self):
        from pm_scraper.investment.fees import confirmed_terms, current_fee_document, parse_commissions

        html = (b'<a href="/past.pdf">Tabela de taxas e comiss\xc3\xb5es a partir 20.10.2026</a>'
                b'<a href="/future.pdf">Tabela de taxas e comiss\xc3\xb5es a partir de 20.12.2026</a>'
                b'<p>Em volumes de negocia\xc3\xa7\xc3\xa3o mensal at\xc3\xa9 100.000 EUR (ap\xc3\xb3s, com. 0,2%, m\xc3\xadn.10 EUR)</p>'
                b'<p>Taxa de convers\xc3\xa3o de moeda 0,5%</p>')
        text = b"""Tabela de taxas e comissoes de 20 de outubro de 2026
        Instrumentos de mercados organizados (OMI) e Direitos Fracionados
        Comissoes sobre transacoes
        acumulado de 100.000 EUR 100.000 EUR de volume de negocios acumulado
        0%, minimo 0 EUR 0.2%, minimo 10 EUR 0,5%
        Valor acumulado das primeiras 4 transacoes e igual a 95.000 EUR. O valor nominal da
        quinta transacao de compra e de 7,500 EUR. Comissao [2,500 EUR x 0.2%]
        Taxas e impostos impostos pelas autoridades locais"""
        effective = date(2026, 10, 20)
        self.assertEqual(current_fee_document(html.decode(), TODAY), (effective, 'https://www.xtb.com/past.pdf'))
        self.assertEqual(parse_commissions(text.decode(), effective)['commission_basis'], 'excess_only')
        self.assertEqual(parse_commissions(text.replace(b'2,500 EUR x', b'7,500 EUR x').decode(),
                                           effective)['commission_basis'], 'full_order')
        with self.assertRaisesRegex(ValueError, 'cover'):
            parse_commissions(text.decode(), TODAY)
        with patch('pm_scraper.investment.fees.read_url', side_effect=[html, b'%PDF-fixture']), \
             patch('pm_scraper.investment.fees.subprocess.run', return_value=subprocess.CompletedProcess([], 0, text)):
            self.assertEqual(confirmed_terms(TODAY)['effective'], '2026-10-20')
        with patch('pm_scraper.investment.fees.read_url', side_effect=[html, b'%PDF-fixture']), \
             patch('pm_scraper.investment.fees.subprocess.run',
                   return_value=subprocess.CompletedProcess([], 0, text.replace(b'0,5%', b'0,6%'))):
            with self.assertRaisesRegex(ValueError, 'disagree'):
                confirmed_terms(TODAY)

    def test_unavailable_fee_table_keeps_confirmed_exit_reminders(self):
        from pm_scraper.investment.report import collect

        accounts = [dict(portfolio_member='cucu', latest_as_of='2026-11-30', complete_as_of=None,
                         holdings=[dict(symbol='TEST.US', quantity='1.5', as_of='2026-11-30',
                                        upload_id='test-upload', exit_on='2026-12-01')])]
        with patch('pm_scraper.investment.report.fetch_catalog', return_value=None), \
             patch('pm_scraper.investment.report.market_rows', return_value={'rows': []}), \
             patch('pm_scraper.investment.report.private_portfolio', return_value=(accounts, [], 7, [], None)), \
             patch('pm_scraper.investment.report.confirmed_terms', side_effect=ValueError('fixture')):
            buys, sells, _, _, _, _, notes, _ = collect(ROOT, NOW.isoformat())
        self.assertFalse(buys)
        self.assertEqual(sells[0]['reason'], 'Planned exit date reached')
        self.assertIsNone(sells[0]['proceeds_eur'])
        self.assertIn('XTB fees unavailable because the official document did not pass validation.', notes)
        self.assertIn('The configured market feed provided no market data rows.', notes)

    def test_promoted_fixture_can_produce_a_cost_adjusted_recommendation(self):
        from dataclasses import replace
        from pm_scraper.investment.research import EVALUATION_VERSION, VERSION

        template = parse_catalog(CATALOG)['AAPL.US']
        instruments = {}
        rows = []
        costs = {'half_spread': '.001', 'slippage': '.001', 'transaction_tax': '0', 'exchange_fee_eur': '0'}
        for i in range(6):
            symbol = f'T{i}.US'
            instruments[symbol] = replace(template, symbol=symbol, close_only=i == 5)
            rows.append(dict(xtb_symbol=symbol, currency='USD', isin=template.isin,
                             exchange='XNYS', provider_symbol=f'STK_{i}', broker_status='active',
                             broker_checked_at='2026-11-30T21:00:00Z', quoted_at='2026-11-30T20:00:00Z',
                             price='100', fx_eur='.9', sector='Industrials', region='US',
                             fundamentals_available_at='2026-11-02T00:00:00Z', fcf_yield=i,
                             roic=i, momentum_126=i, revenue_growth=i, interest_coverage=i,
                             expense_verified=True, execution_type='fully_paid_cash_equity', additional_liability=False,
                             sources=['synthetic fixture'], thesis='Test thesis',
                             estimated_fair_value='120', exit_fx_scenario='.9', monthly_turnover_eur=0,
                             buy_costs=costs, sell_costs=costs, early_exit='Test exit',
                             downside='Test downside', risks='Test risks'))
        policy = {
            'order_size_eur': '250',
            'promotion': {
                'version': VERSION, 'holding_days': 30, 'minimum_score': '.5',
                'independent_test_report': 'synthetic fixture',
                'evidence': {'point_in_time': True,
                             'survivorship_controlled': True, 'execution_costs_validated': True,
                             'independently_reviewed': True,
                             'evaluation': {
                                 'dataset_sha256': 'a' * 64, 'evaluator_commit': 'b' * 40,
                                 'mode': 'frozen_holdout', 'evaluation_version': EVALUATION_VERSION,
                                 'version': VERSION, 'horizon_days': 30,
                                 'budget_eur': '250', 'minimum_score': '.5',
                                 'test_start': '2024-01-01', 'test_end': '2026-11-01',
                                 'issues': [], 'metrics': {'observations': 20, 'excess_return': '.1'},
                             },
                             'research_cutoff': '2023-01-01T00:00:00Z',
                             'holdout_start': '2024-01-01T00:00:00Z',
                             'holdout_end': '2026-11-01T00:00:00Z'},
            },
            'fees': {'effective': '2026-10-20', 'source': 'fixture',
                     'zero_turnover_eur': 100000, 'commission': '.002', 'minimum_eur': 10, 'conversion': '.005',
                     'commission_basis': 'excess_only'},
        }
        result = recommendations(rows, instruments, NOW, policy, limit=1)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['symbol'], 'T4.US')
        self.assertGreater(Decimal(result[0]['net_eur']), 0)
        self.assertLessEqual(Decimal(result[0]['max_entry_cost_eur']), Decimal(250))
        self.assertEqual(result[0]['financial_metrics']['roic'], '4')
        self.assertEqual(result[0]['fundamentals_available_at'], '2026-11-02T00:00:00Z')
        self.assertEqual(result[0]['entry_fx_eur'], '0.9')
        self.assertGreater(Decimal(result[0]['entry_fees_eur']), 0)
        self.assertFalse(recommendations(rows, instruments, NOW, dict(policy, order_size_eur='251')))
        evidence = policy['promotion']['evidence']['evaluation']
        for field, rejected in [('mode', 'research'), ('evaluation_version', 2), ('version', 'value-v1'), ('horizon_days', 90),
                                ('minimum_score', '.51'), ('test_end', '2026-10-01'),
                                ('issues', ['Missing execution price'])]:
            with self.subTest(field=field):
                original = evidence[field]
                evidence[field] = rejected
                self.assertFalse(recommendations(rows, instruments, NOW, policy))
                evidence[field] = original
        from pm_scraper.investment.research import market_recommendations

        market_rows = []
        for i, row in enumerate(rows):
            neutral = {key: value for key, value in row.items() if key not in {
                'xtb_symbol', 'broker_status', 'broker_checked_at',
            }}
            market_rows.append(dict(neutral, ticker=f'T{i}', name=f'Test Equity {i}',
                                    isin=f'US00000000{i:02d}', security_type='common_stock', listing_status='active',
                                    listing_checked_at=NOW.isoformat(), fee_schedule=policy['fees'],
                                    lot_size='1', minimum_notional='0'))
        self.assertFalse(market_recommendations(market_rows, NOW, policy))
        evidence['universe'] = 'market'
        selected = market_recommendations(market_rows, NOW, policy, limit=1)
        self.assertEqual(selected[0]['symbol'], 'XNYS:T5')
        self.assertLessEqual(Decimal(selected[0]['max_entry_cost_eur']), Decimal(250))
        from pm_scraper.investment.report import collect

        with (patch('pm_scraper.investment.report.Path.read_text', return_value=json.dumps({
                    **policy, 'max_buys': 1, 'reconciliation_days': 7,
                })),
              patch('pm_scraper.investment.report.fetch_catalog', side_effect=ValueError('fixture unavailable')),
              patch('pm_scraper.investment.report.confirmed_terms', side_effect=ValueError('fixture unavailable')),
              patch('pm_scraper.investment.report.private_portfolio', return_value=([], [], None, [], None)),
              patch('pm_scraper.investment.report.market_rows', return_value={'rows': market_rows})):
            report = collect(ROOT, NOW.isoformat())
        self.assertEqual(report[0][0]['symbol'], 'XNYS:T5')
        market_rows[-1]['additional_liability'] = True
        self.assertEqual(market_recommendations(market_rows, NOW, policy, limit=1)[0]['symbol'], 'XNYS:T4')
        ambiguous = dict(market_rows[4], provider_symbol='duplicate')
        self.assertEqual(market_recommendations(market_rows + [ambiguous], NOW, policy), [])
        del evidence['universe']
        rows[4]['additional_liability'] = True
        self.assertFalse(any(row['symbol'] == 'T4.US' for row in recommendations(rows, instruments, NOW, policy)))
        for row in rows:
            row.pop('execution_type')
        self.assertFalse(recommendations(rows, instruments, NOW, policy, limit=1))
        self.assertEqual(result[0]['exit_on'], '2026-12-31')

    def test_benchmark_uses_the_same_confirmed_holding_intervals(self):
        from pm_scraper.investment.benchmark import compare

        buy = dict(id=1, kind='buy', occurred_at='2026-11-16T08:00:00Z', symbol='AAPL.US',
                   quantity='0.5', price='100', currency='USD', fx_eur='.9', fee_eur='1')
        sale = dict(buy, id=2, kind='sell', occurred_at='2026-11-27T08:00:00Z', quantity='0.25')
        benchmark = {'name': 'Fixture', 'total_return_eur': True, 'source': 'fixture',
                     'as_of': '2026-12-01',
                     'levels': {'2026-11-16': 100, '2026-11-27': 110, '2026-12-01': 120}}
        result = compare([buy, sale], TODAY, benchmark)
        self.assertEqual(result['pnl_eur'], Decimal('6.9'))
        self.assertEqual(result['gross_purchase_return_pct'], Decimal(15))

    def test_sell_signals_use_the_combined_confirmed_quantity(self):
        from pm_scraper.investment.holdings import review, totals
        from pm_scraper.investment.report import markdown

        snapshot = dict(latest_as_of='2026-11-30', complete_as_of='2026-11-30')
        base = dict(symbol='AAPL.US', currency='USD', as_of='2026-11-30')
        accounts = [
            dict(snapshot, portfolio_member='tiny', holdings=[dict(base, quantity='0.5', target='110', upload_id='tiny-upload')]),
            dict(snapshot, portfolio_member='cucu', holdings=[
                dict(base, quantity='0.25', upload_id='cucu-upload', scope='open_positions'),
                dict(base, quantity='1', upload_id='plan-upload', scope='plan:retirement'),
            ]),
        ]
        portfolio, coverage, sells, upcoming, notes = review(
            accounts, TODAY, {'AAPL.US': {'currency': 'USD', 'price': '120'}}, None, 7)
        self.assertEqual(totals(portfolio), {'AAPL.US': Decimal('1.75')})
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]['lot'].quantity, Decimal('1.75'))
        self.assertEqual(sells[0]['lot'].upload_ids, ('cucu-upload', 'plan-upload', 'tiny-upload'))
        for row in sells:
            row.update(as_of=TODAY, urgency='Review', proceeds_eur=None)
        report = markdown(([], sells, upcoming, portfolio, None, coverage, notes, None))
        self.assertIn('### AAPL.US', report)
        self.assertIn('**Quantity** · 1.75 · **Oldest holding date** · 2026-11-30', report)
        self.assertIn('AAPL.US · 1.75 confirmed shares', report)
        accounts[1]['holdings'][0]['target'] = '150'
        _, _, conflicting_sells, _, conflicts = review(
            accounts, TODAY, {'AAPL.US': {'currency': 'USD', 'price': '120'}}, None, 7)
        self.assertFalse(conflicting_sells)
        self.assertIn('AAPL.US has conflicting target values in its uploads.', conflicts)

    def test_missing_account_remains_unknown_and_dated_exit_works_without_prices(self):
        from pm_scraper.investment.holdings import review

        accounts = [{'portfolio_member': 'cucu', 'latest_as_of': '2026-11-24', 'complete_as_of': None,
                     'holdings': [{'symbol': 'V.US', 'quantity': '2', 'as_of': '2026-11-24',
                                   'upload_id': 'test-upload', 'exit_on': '2026-12-01'}]}]
        _, coverage, sells, _, notes = review(accounts, TODAY, {}, None, 7)
        self.assertNotIn('tiny', coverage)
        self.assertIsNone(coverage['cucu']['complete_as_of'])
        self.assertEqual(sells[0]['lot'].quantity, Decimal('2'))
        self.assertTrue(sells[0]['due'])
        self.assertIn('Tiny has no confirmed portfolio upload.', notes)

    def test_unresolved_price_alerts_are_carried_with_current_confirmed_holdings(self):
        from pm_scraper.investment.holdings import keep_open_price_alerts, review

        old_upload = {'symbol': 'V.US', 'quantity': '2', 'currency': 'USD', 'target': '100',
                      'as_of': '2026-11-24', 'upload_id': 'old'}
        latest = dict(old_upload, quantity='1.25', upload_id='new')
        previous = [{'lot': dict(old_upload, upload_ids=['old']),
                     'reason': 'Recorded target reached', 'triggered_on': '2026-11-30'}]
        marks = {'V.US': {'currency': 'USD', 'price': '95'}}

        def recheck(rows, prices):
            accounts = [{'portfolio_member': 'cucu', 'latest_as_of': '2026-11-30', 'complete_as_of': None,
                         'holdings': rows}]
            portfolio, _, fresh, _, _ = review(accounts, TODAY, prices, None, 7)
            return keep_open_price_alerts(portfolio, fresh, previous, prices, lambda *_: TODAY, TODAY)

        carries = recheck([latest], marks)
        self.assertTrue(carries[0]['carried'])
        self.assertEqual(carries[0]['lot'].quantity, Decimal('1.25'))
        self.assertEqual(carries[0]['lot'].upload_ids, ('new',))
        self.assertEqual(carries[0]['price'], Decimal('95'))
        self.assertEqual(carries[0]['triggered_on'], date(2026, 11, 30))
        self.assertIsNone(recheck([latest], {})[0]['price'])
        self.assertFalse(recheck([], marks))
        self.assertFalse(recheck([dict(latest, target='105')], marks))
        self.assertFalse(recheck([dict(latest, quantity='3')], marks))
        self.assertEqual(recheck([latest], {'V.US': {'currency': 'USD', 'price': '110'}})[0]['triggered_on'],
                         date(2026, 11, 30))

    def test_original_exit_date_remains_visible_after_a_revision(self):
        from pm_scraper.investment.holdings import review
        from pm_scraper.investment.report import markdown

        accounts = [{'portfolio_member': 'cucu', 'latest_as_of': '2026-11-30', 'complete_as_of': None,
                     'holdings': [dict(symbol='V.US', quantity='2', as_of='2026-11-30', upload_id='new',
                                       exit_on='2026-12-05', original_exit_on='2026-12-01')]}]
        portfolio, coverage, sells, upcoming, notes = review(accounts, TODAY, {}, None, 7)
        self.assertFalse(sells)
        self.assertEqual(upcoming[0]['lot'].original_exit_dates, (TODAY,))
        self.assertEqual(upcoming[0]['lot'].exit_on, date(2026, 12, 5))
        report = markdown(([], sells, upcoming, portfolio, None, coverage, notes, None))
        self.assertIn('Original exit date reached 2026-12-01. Current planned exit 2026-12-05.', report)

    def test_reported_eur_values_sum_only_for_the_same_holdings_date(self):
        from pm_scraper.investment.holdings import review
        from pm_scraper.investment.report import markdown

        base = dict(symbol='MOCK.US', quantity='1.5', as_of='2026-11-30')
        accounts = [
            dict(portfolio_member='tiny', latest_as_of='2026-11-30', complete_as_of=None,
                 holdings=[dict(base, upload_id='tiny', market_value_eur='100.15', open_profit_eur='1.25')]),
            dict(portfolio_member='cucu', latest_as_of='2026-11-30', complete_as_of=None,
                 holdings=[dict(base, upload_id='cucu', market_value_eur='120.25', open_profit_eur='-2.50')]),
        ]
        portfolio, coverage, sells, upcoming, notes = review(accounts, TODAY, {}, None, 7)
        lot, = portfolio.lots['MOCK.US']
        self.assertEqual(lot.reported_value_eur, Decimal('220.40'))
        self.assertEqual(lot.reported_open_profit_eur, Decimal('-1.25'))
        report = markdown(([], sells, upcoming, portfolio, None, coverage, notes, None))
        self.assertIn('XTB upload 2026-11-30 · reported value €220.40 · reported open P/L €-1.25', report)
        self.assertIn('Reported value of confirmed holdings on 2026-11-30 €220.40', report)
        accounts[1]['holdings'][0]['as_of'] = '2026-11-29'
        portfolio, coverage, sells, upcoming, notes = review(accounts, TODAY, {}, None, 7)
        self.assertIsNone(portfolio.lots['MOCK.US'][0].reported_value_eur)
        self.assertNotIn('Reported value of confirmed holdings',
                         markdown(([], sells, upcoming, portfolio, None, coverage, notes, None)))

    def test_sell_section_is_suspended_until_any_upload_is_confirmed(self):
        from pm_scraper.investment.report import markdown

        no_upload = markdown(([], [], [], None, None, {}, [], None))
        self.assertNotIn('## Sell recommendations', no_upload)
        self.assertNotIn('## Upcoming exits', no_upload)
        self.assertIn('## Today’s buy recommendations', no_upload)
        coverage = {'tiny': {'latest_as_of': '2026-11-30', 'complete_as_of': '2026-11-30'}}
        confirmed_empty = markdown(([], [], [], None, None, coverage, [], None))
        self.assertIn('## Sell recommendations', confirmed_empty)
        self.assertIn('No confirmed sell signals.', confirmed_empty)

    def test_single_corrida_view_combines_uploads_and_keeps_one_sell_quantity(self):
        from pm_scraper.investment.holdings import review
        from pm_scraper.investment.report import markdown

        base = dict(symbol='MOCK.US', as_of='2026-11-30', exit_on='2026-12-01')
        accounts = [dict(portfolio_member='corrida', latest_as_of='2026-11-30', complete_as_of=None,
                         holdings=[dict(base, quantity='0.5', upload_id='one'),
                                   dict(base, quantity='1.25', upload_id='two')])]
        portfolio, coverage, sells, upcoming, notes = review(accounts, TODAY, {}, None, 7)
        self.assertEqual(list(coverage), ['corrida'])
        self.assertEqual(sells[0]['lot'].quantity, Decimal('1.75'))
        for sell in sells:
            sell.update(as_of=TODAY, urgency='Review', proceeds_eur=None)
        text = markdown(([], sells, upcoming, portfolio, None, coverage, notes, None))
        self.assertIn('1.75 confirmed shares', text)
        self.assertNotIn('Tiny', text)
        self.assertNotIn('Cucu', text)
