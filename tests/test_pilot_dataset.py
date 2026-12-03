import base64
from contextlib import redirect_stdout
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
import os
import sqlite3
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_benchmark_workbook import XML

from pm_scraper.actions_runner import seal
from pm_scraper.state import State

from pm_scraper.investment.backtest import evaluate_frozen
from pm_scraper.investment.execution_evidence import NEWS_HOST
from pm_scraper.investment.holdout_transport import DOMAIN, MAX_DATASET_BYTES, evaluate_configured_holdout
from pm_scraper.investment.envelope import decrypt_payload
from pm_scraper.investment.research_build import build_dataset, pack_inputs
from pm_scraper.investment.observations import BENCHMARK_ISIN
from pm_scraper.investment.pilot_dataset import compile_dataset, main, required_sessions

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
        costs['half_spread'] = '.00002'
        for date_value in required_sessions(FIRST, END):
            day = date_value.isoformat()
            raw_price = '100' if day < EXIT else '55'
            factor = '1' if day < EXIT else '2'
            self.snapshots.append({'schema_version': 2, 'exchange': 'XETR', 'price_session': day,
                                   'benchmark': {'isin': BENCHMARK_ISIN, 'listing': {'segment': 'XETA'},
                                                 'observed_price_bar': {'open_price_eur': '200', 'venue': 'XETA'}},
                                   'prices': {SYMBOL: {'open_price_eur': raw_price, 'opened_at': day + 'T08:01:00Z', 'venue': 'XETA'}},
                                   'price_cutoff': day + 'T18:00:00Z',
                                   'listings': {SYMBOL: {'segment': 'XETA'}},
                                   'execution_evidence': {'order_book': {'opening': {
                                       'source': SOURCE, 'minute': day + 'T08:04:00Z',
                                       'books': {SYMBOL: {
                                           'venue': 'XETA', 'quoted_at': day + 'T08:04:15Z',
                                           'bid_eur': str(Decimal(raw_price) - Decimal('.001')),
                                           'ask_eur': str(Decimal(raw_price) + Decimal('.001')),
                                           'ask_quantity': '10', 'bid_quantity': '10',
                                       }},
                                   }}}})
            self.evidence['benchmark'][day] = {'source': SOURCE, 'isin': BENCHMARK_ISIN, 'raw_open_eur': '200',
                                               'total_return_level_eur': '200'}
            self.evidence['executions'][SYMBOL][day] = {
                'isin': SYMBOL, 'source': SOURCE, 'open_eur': raw_price, 'share_factor': factor,
                'prior_monthly_turnover_eur': '0', 'cumulative_net_cash_eur': '0', 'fee_schedule': 'fixture',
                'liquidity_ok': True, 'costs': costs,
                'corporate_action_review': {'start': str(FIRST), 'through': day, 'source': SOURCE,
                                            'resolved_leads': {}, 'outcome_source': SOURCE},
            }
        self.signals = [{'cutoff': ENTRY + 'T04:30:00Z', 'rows': [
            dict(market_symbol=f'XETR:STOCK{i}', provider_symbol=SYMBOL if i == 4 else f'fixture{i}',
                 currency='EUR', minimum='1', quantity_step='1', momentum_126=i, region='Germany',
                 sector='Technology', execution_type='fully_paid_cash_equity', additional_liability=False,
                 tradable_at_cutoff=True, available_at=ENTRY + 'T04:00:00Z') for i in range(5)
        ]}]

    def record_decisions(self):
        decisions = {str(day): {'cutoff': str(day) + 'T04:30:00Z', 'source': SOURCE, 'eligible_isins': []}
                     for day in required_sessions(START, END)}
        for event in self.signals:
            decisions[event['cutoff'][:10]].update(
                cutoff=event['cutoff'], eligible_isins=[row['provider_symbol'] for row in event['rows']])
        self.evidence['decision_days'] = decisions

    def compile(self):
        if 'decision_days' not in self.evidence:
            self.record_decisions()
        with patch('pm_scraper.investment.pilot_dataset.build_signals', return_value=self.signals):
            return compile_dataset(self.snapshots, {}, self.evidence)

    def evaluate(self):
        dataset = self.compile()
        payload = json.dumps(dataset).encode()
        return evaluate_frozen(payload, expected_sha256=sha256(payload).hexdigest(), start=START, end=END)

    def test_sizes_raw_entry_and_reconciles_split_on_exit(self):
        result = self.evaluate()
        self.assertEqual(result['issues'], [])
        self.assertEqual(result['metrics']['observations'], 1)
        self.assertAlmostEqual(result['metrics']['annualised_return'], ((1.08 - .0084 / 250) ** (365 / 11)) - 1)
        trade, = result['execution_ledger']
        self.assertEqual((trade['entry_quantity'], trade['exit_quantity']), ('2', '4'))
        self.assertEqual((trade['scheduled_exit'], trade['outcome']), (EXIT, 'scheduled_sale'))
        self.assertEqual(Decimal(trade['net_pnl_eur']), Decimal('19.9916'))
        self.assertEqual(Decimal(trade['idle_cash_eur']), Decimal('49.996'))
        self.assertEqual(trade['benchmark_return'], '0')
        expected_digest = sha256(json.dumps(result['execution_ledger'], sort_keys=True,
                                            separators=(',', ':')).encode()).hexdigest()
        self.assertEqual(result['execution_ledger_sha256'], expected_digest)
        self.assertFalse(result['eligible_for_promotion'])

    def test_missing_intended_open_and_wrong_benchmark_do_not_pass(self):
        del self.evidence['executions'][SYMBOL][ENTRY]
        self.evidence['benchmark'][EXIT]['raw_open_eur'] = '201'
        result = self.evaluate()
        self.assertEqual(result['metrics']['observations'], 0)
        self.assertIn('Missing the scheduled Xetra entry session', result['issues'])
        self.assertIn(EXIT + ' · Missing or unmatched EUR total-return benchmark level', result['issues'])

    def set_forecast(self, *, modeled_return='0.12'):
        model = {'method': 'median-gross-price-return-v1', 'strategy': 'momentum-v1', 'training_sha256': 'a' * 64,
                 'training_start': '2026-01-02', 'training_end': '2026-11-06', 'holding_days': 7,
                 'budget_eur': '250', 'minimum_score': '0.5', 'observations': 25, 'gross_price_return': modeled_return}
        self.evidence['holdout_plan']['forecast'] = model
        top = self.signals[0]['rows'][-1]
        top['reference_price_eur'] = '100'
        costs = self.evidence['executions'][SYMBOL][ENTRY]['costs']
        top['order_terms'] = {'available_at': ENTRY + 'T04:00:00Z', 'fee_schedule': 'fixture',
                              'monthly_turnover_eur': '0', 'buy_costs': costs, 'sell_costs': costs,
                              'opening_cost_sessions': ['2026-11-02', '2026-11-03', '2026-11-04',
                                                        '2026-11-05', '2026-11-06']}
        return model, top

    def test_frozen_forecast_requires_costs_known_at_decision_moment(self):
        from pm_scraper.investment.research import research_digest

        model, top = self.set_forecast()
        terms = top.pop('order_terms')
        self.assertTrue(self.evaluate()['issues'])
        top['order_terms'] = terms
        result = self.evaluate()
        self.assertEqual(result['forecast_sha256'], research_digest(model))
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
            'corporate_action_review': self.evidence['executions'][SYMBOL][settlement]['corporate_action_review'],
        }
        for day in list(self.evidence['executions'][SYMBOL]):
            if day > settlement:
                del self.evidence['executions'][SYMBOL][day]
        self.assertTrue(self.evaluate()['issues'])
        self.evidence['executions'][SYMBOL][settlement]['settlement_documented'] = True
        result = self.evaluate()
        self.assertEqual(result['issues'], [])
        self.assertEqual(result['metrics']['observations'], 1)
        self.assertAlmostEqual(result['metrics']['annualised_return'], ((.2 - .004 / 250) ** (365 / 11)) - 1)
        trade, = result['execution_ledger']
        self.assertEqual(trade['outcome'], 'delisting_settlement')
        self.assertIsNone(trade['raw_exit_price'])
        self.assertEqual(Decimal(trade['net_exit_proceeds_eur']), 0)

    def test_scoped_notice_requires_resolution_and_keeps_market_wide_lead(self):
        news = f'https://{NEWS_HOST}/cash-en/Stay-Informed/newsroom/Xetra-Frankfurt-Newsboard'
        rows = [
            {'title': f'XETR: DIVIDEND/INTEREST INFORMATION - 16.11.2026 - {SYMBOL}',
             'source': news + '/cash-distribution', 'published_at': '2026-11-12T12:00:00Z'},
            {'title': 'XETR: Deletion of Instruments from XETRA - 16.11.2026',
             'source': news + '/market-deletion', 'published_at': '2026-11-12T12:00:00Z'},
            {'title': 'XETR: DIVIDEND/INTEREST INFORMATION - 16.11.2026 - US46982L1089',
             'source': news + '/unrelated', 'published_at': '2026-11-12T12:00:00Z'},
            {'title': f'XETR: SPLIT - 16.11.2026 - {SYMBOL}',
             'source': news + '/future', 'published_at': '2026-11-20T12:00:00Z'},
        ]
        for snapshot in self.snapshots[-2:]:
            snapshot['execution_evidence']['notices'] = {'observed_at': '2026-11-19T13:00:00Z',
                                                         'notices': rows}
        dataset = self.compile()
        self.assertEqual(len(dataset['corporate_action_leads']), 2)
        scoped, = (lead for lead in dataset['corporate_action_leads'] if lead['isin'] == SYMBOL)
        self.assertEqual(scoped['date'], EXIT)
        self.assertIn(EXIT + ' · Incomplete corporate-action review for ' + SYMBOL, self.evaluate()['issues'])
        self.evidence['executions'][SYMBOL][EXIT]['corporate_action_review']['resolved_leads'][scoped['id']] = {
            'outcome': 'no_position_effect', 'source': SOURCE,
        }
        self.assertEqual(self.evaluate()['issues'], [])

    def test_listing_disappearance_requires_review_and_does_not_invent_proceeds(self):
        for snapshot in self.snapshots:
            day = snapshot['price_session']
            snapshot.update(listing_source=SOURCE, listing_effective_date=day,
                            listings={SYMBOL: {'active': True}} if day < EXIT else {})
        dataset = self.compile()
        change, = dataset['corporate_action_leads']
        self.assertEqual((change['kind'], change['date']), ('listing_change', EXIT))
        self.assertTrue(any(gap['date'] == EXIT for gap in dataset['evidence_issues']))
        self.assertFalse(any(bar.get('delisting_settlement') for bar in dataset['bars'][SYMBOL]))

    def test_split_requires_dated_review_and_outcome_source(self):
        review = self.evidence['executions'][SYMBOL][EXIT]['corporate_action_review']
        del review['outcome_source']
        self.assertIn(EXIT + ' · Incomplete corporate-action review for ' + SYMBOL, self.evaluate()['issues'])
        review['outcome_source'] = SOURCE
        review['through'] = ENTRY
        self.assertIn(EXIT + ' · Incomplete corporate-action review for ' + SYMBOL, self.evaluate()['issues'])

    def test_workbook_benchmark_gaps_do_not_fall_back_to_manual_prices(self):
        snapshot = self.snapshots[0]
        snapshot['benchmark']['observed_price_bar']['opened_at'] = str(FIRST) + 'T08:01:00Z'
        workbook = XML.replace(b'31.Juli2026', b'06.Nov.2026').replace(b'Fr., 31 Juli 2026', b'Fr., 06 Nov. 2026')
        with patch('pm_scraper.investment.pilot_dataset.build_signals', return_value=self.signals):
            dataset = compile_dataset(self.snapshots, {}, self.evidence, benchmark_workbook=workbook)
        self.assertEqual(float(dataset['benchmark']['levels'][str(FIRST)]), 40000)
        self.assertNotIn(EXIT, dataset['benchmark']['levels'])
        self.assertEqual(dataset['benchmark']['workbook_sha256'], sha256(workbook).hexdigest())

    def test_missing_exit_near_holdout_end_blocks_evaluation(self):
        for day in list(self.evidence['executions'][SYMBOL]):
            if day >= EXIT:
                del self.evidence['executions'][SYMBOL][day]
        result = self.evaluate()
        self.assertEqual(result['metrics']['observations'], 0)
        self.assertIn('Missing the scheduled Xetra exit session', result['issues'])

    def test_late_signal_is_excluded_before_checking_execution_or_settlement(self):
        late_entry = '2026-11-17'
        self.signals[0]['cutoff'] = late_entry + 'T04:30:00Z'
        self.evidence['executions'][SYMBOL][late_entry] = {
            'isin': SYMBOL, 'source': SOURCE, 'share_factor': '2', 'cumulative_net_cash_eur': '0',
            'settled_at': late_entry + 'T12:00:00Z', 'delisting_settlement': True,
            'settlement_documented': True, 'net_settlement_eur_per_share': '0',
            'corporate_action_review': self.evidence['executions'][SYMBOL][late_entry]['corporate_action_review'],
        }
        for day in list(self.evidence['executions'][SYMBOL]):
            if day > late_entry:
                del self.evidence['executions'][SYMBOL][day]
        result = self.evaluate()
        self.assertEqual(result['metrics']['observations'], 0)
        self.assertEqual(result['issues'], [])

    def test_full_window_benchmark_uses_exact_first_and_last_opening_sessions(self):
        self.evidence['benchmark'][str(FIRST)]['total_return_level_eur'] = '100'
        self.evidence['benchmark'][str(END)]['total_return_level_eur'] = '220'
        result = self.evaluate()
        self.assertAlmostEqual(result['metrics']['benchmark_annualised_return'], (1.1 ** (365 / 11)) - 1)
        del self.evidence['benchmark'][str(END)]
        result = self.evaluate()
        self.assertIsNone(result['metrics']['excess_return'])
        self.assertIn('Missing benchmark levels at test window boundaries', result['issues'])

    def test_unresolved_position_cannot_free_cash_for_a_later_signal(self):
        other = 'DE0005557508'
        self.evidence['executions'][other] = {
            day: {**row, 'isin': other}
            for day, row in self.evidence['executions'][SYMBOL].items()
        }
        for snapshot in self.snapshots:
            snapshot['prices'][other] = snapshot['prices'][SYMBOL]
            snapshot['listings'][other] = snapshot['listings'][SYMBOL]
            books = snapshot['execution_evidence']['order_book']['opening']['books']
            books[other] = books[SYMBOL]
        rows = [dict(row, provider_symbol=other) if row['provider_symbol'] == SYMBOL else row
                for row in self.signals[0]['rows']]
        later = {'cutoff': '2026-11-11T04:30:00Z', 'rows': rows}
        del self.evidence['executions'][SYMBOL][EXIT]
        self.signals.append(later)
        blocked = self.evaluate()
        self.assertIn('Missing the scheduled Xetra exit session', blocked['issues'])
        self.assertEqual(blocked['metrics']['observations'], 0)
        self.signals = [later]
        self.record_decisions()
        self.assertEqual(self.evaluate()['metrics']['observations'], 1)

    def test_missing_screen_is_not_a_reviewed_no_trade_day(self):
        late_entry = '2026-11-11'
        self.signals[0]['cutoff'] = late_entry + 'T04:30:00Z'
        self.record_decisions()
        no_trade = self.evaluate()
        self.assertEqual(no_trade['issues'], [])
        self.assertEqual(no_trade['metrics']['observations'], 1)
        del self.evidence['decision_days'][ENTRY]
        missing = self.evaluate()
        self.assertIn(ENTRY + ' · Missing reviewed Xetra screening results', missing['issues'])
        self.assertEqual(missing['metrics']['observations'], 0)

    def test_omitted_candidate_or_after_delivery_cutoff_blocks_screen(self):
        self.record_decisions()
        self.evidence['decision_days'][ENTRY]['eligible_isins'].append('missing-from-signal')
        result = self.evaluate()
        self.assertIn(ENTRY + ' · Missing reviewed Xetra screening results', result['issues'])
        self.signals[0]['cutoff'] = ENTRY + 'T06:01:00Z'
        self.record_decisions()
        result = self.evaluate()
        self.assertIn(ENTRY + ' · Missing reviewed Xetra screening results', result['issues'])

    def test_reference_cum_ex_flags_identify_one_adjustment_across_a_weekend(self):
        for snapshot in self.snapshots:
            day = snapshot['price_session']
            indicator = {'2026-11-13': 'C', EXIT: 'E'}.get(day, '')
            snapshot.update(listing_source=SOURCE, listing_effective_date=day,
                            listings={SYMBOL: {'active': True, 'cum_ex_indicator': indicator, 'segment': 'XETA'}})
        dataset = self.compile()
        lead, = dataset['corporate_action_leads']
        self.assertEqual((lead['kind'], lead['date']), ('cum_ex', EXIT))
        self.assertIn(EXIT + ' · Incomplete corporate-action review for ' + SYMBOL, self.evaluate()['issues'])

    def opening_book(self, day):
        snapshot = next(item for item in self.snapshots if item['price_session'] == day)
        return snapshot['execution_evidence']['order_book']['opening']['books'][SYMBOL]

    def test_execution_requires_opening_spread_and_price_dislocation_floors(self):
        book = self.opening_book(EXIT)
        book.update(bid_eur='55.039', ask_eur='55.041')
        result = self.evaluate()
        self.assertIn(EXIT + ' · Unverified execution evidence for ' + SYMBOL, result['issues'])
        costs = self.evidence['executions'][SYMBOL][EXIT]['costs']
        self.evidence['executions'][SYMBOL][EXIT]['costs'] = {**costs, 'slippage': '.001'}
        self.assertEqual(self.evaluate()['issues'], [])

    def test_entry_without_size_does_not_fill_and_exit_without_size_stops_evaluation(self):
        entry = self.opening_book(ENTRY)
        entry['ask_quantity'] = '1'
        exit_row = self.evidence['executions'][SYMBOL].pop(EXIT)
        result = self.evaluate()
        self.assertEqual(result['issues'], [])
        self.assertEqual(result['metrics']['observations'], 0)
        self.evidence['executions'][SYMBOL][EXIT] = exit_row
        entry['ask_quantity'] = '2'
        self.opening_book(EXIT)['bid_quantity'] = '3'
        self.assertIn('The sampled opening bid could not cover the planned exit', self.evaluate()['issues'])

    def test_compiles_an_encrypted_dataset_and_evaluates_only_the_pinned_plaintext(self):
        self.record_decisions()
        secret = base64.b64encode(bytes(range(32))).decode()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            snapshots = root / 'snapshots.jsonl'
            snapshots.write_text(''.join(json.dumps(row) + '\n' for row in self.snapshots))
            reviews = root / 'reviews.json'
            reviews.write_text('{}')
            evidence = root / 'evidence.json'
            evidence.write_text(json.dumps(self.evidence))
            output = root / 'holdout.enc'
            opts = ['pilot_dataset', str(snapshots), '--reviews', str(reviews), '--execution-evidence',
                    str(evidence), '--output', str(output), '--encrypt']
            with (patch('sys.argv', opts),
                  patch('pm_scraper.investment.pilot_dataset.build_signals', return_value=self.signals),
                  patch.dict(os.environ, {'INVESTMENT_HOLDOUT_ENCRYPTION_KEY': secret}),
                  redirect_stdout(StringIO()) as log):
                main()
            self.assertNotIn(SYMBOL.encode(), output.read_bytes())
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            digest = log.getvalue().split()[2]
            env = {'DATASET_SHA256': digest, 'GITHUB_SHA': 'a' * 40, 'HOLDOUT_START': str(START),
                   'HOLDOUT_END': str(END), 'INVESTMENT_HOLDOUT_ENCRYPTION_KEY': secret,
                   'DATASET': 'https://example.test/holdout.enc', 'TOKEN': 'fixture-only',
                   'GITHUB_REPOSITORY': 'example/test', 'HOLDOUT_REGISTRATION_RUN_ID': '123',
                   'GITHUB_TOKEN': 'fixture-workflow-token'}
            with (patch.dict(os.environ, env),
                  patch('pm_scraper.investment.holdout_transport.read_url', return_value=output.read_bytes()) as load,
                  patch('pm_scraper.investment.holdout_transport.verify_registration',
                        return_value={'run_id': '123'}) as registration):
                result = evaluate_configured_holdout()
                self.assertEqual(result['dataset_sha256'], digest)
                self.assertEqual(result['evaluator_commit'], 'a' * 40)
                self.assertEqual(result['registration']['run_id'], '123')
                self.assertEqual(registration.call_args.args[1], '123')
                self.assertEqual(result['metrics']['observations'], 1)
                self.assertFalse(result['eligible_for_promotion'])
                self.assertEqual(load.call_args.kwargs['headers'], {'Authorization': 'Bearer fixture-only'})
                with patch.dict(os.environ, {'DATASET_SHA256': '0' * 64}):
                    with self.assertRaisesRegex(ValueError, 'digest mismatch'):
                        evaluate_configured_holdout()
                load.return_value = b'{"signals":[]}'
                with self.assertRaisesRegex(ValueError, 'Invalid encrypted research envelope'):
                    evaluate_configured_holdout()

    def test_build_uses_encrypted_checkpoint_and_pinned_research_inputs(self):
        self.record_decisions()
        state_key = bytes(range(32))
        holdout_key = bytes(reversed(range(32)))
        with TemporaryDirectory() as folder:
            root = Path(folder)
            database = root / 'state.sqlite3'
            State(database).close()
            (root / 'meta.json').write_text('{}')
            with sqlite3.connect(database) as db:
                db.execute('CREATE TABLE research_market_observations (exchange, session_date, payload)')
                for row in self.snapshots:
                    db.execute('INSERT INTO research_market_observations VALUES (?, ?, ?)',
                               ('XETR', row['price_session'], zlib.compress(json.dumps(row).encode())))
            checkpoint = seal(root, state_key)
        packet = pack_inputs({}, self.evidence, None, holdout_key)
        digest = sha256(packet).hexdigest()
        opts = {'expected': digest, 'archive_commit': 'b' * 40, 'compiler_commit': 'a' * 40,
                'state_key': state_key, 'holdout_key': holdout_key}
        with patch('pm_scraper.investment.pilot_dataset.build_signals', return_value=self.signals):
            encrypted, result_sha = build_dataset(checkpoint, packet, **opts)
        raw = decrypt_payload(encrypted, holdout_key, DOMAIN, MAX_DATASET_BYTES)
        self.assertEqual(sha256(raw).hexdigest(), result_sha)
        self.assertEqual(json.loads(raw)['provenance']['archive_commit'], 'b' * 40)
        self.assertEqual(json.loads(raw)['provenance']['encrypted_review_sha256'], digest)
        result = evaluate_frozen(raw, expected_sha256=result_sha, start=START, end=END)
        self.assertEqual(result['metrics']['observations'], 1)
        self.assertFalse(result['eligible_for_promotion'])
        with self.assertRaisesRegex(ValueError, 'match their pins'):
            build_dataset(checkpoint, packet, **{**opts, 'expected': '0' * 64})
        tampered = packet[:-1] + bytes([packet[-1] ^ 1])
        with self.assertRaisesRegex(ValueError, 'authentication failed'):
            build_dataset(checkpoint, tampered, **{**opts, 'expected': sha256(tampered).hexdigest()})

    def test_frozen_order_rejects_spread_or_slippage_outside_the_entry_limit(self):
        self.set_forecast()
        entry = self.evidence['executions'][SYMBOL][ENTRY]
        entry['costs'] = {**entry['costs'], 'slippage': '.02'}
        result = self.evaluate()
        self.assertEqual(result['issues'], [])
        self.assertEqual(result['metrics']['observations'], 0)

    def test_frozen_order_does_not_resize_to_a_smaller_share_count_after_costs_change(self):
        self.set_forecast()
        entry = self.evidence['executions'][SYMBOL][ENTRY]
        entry['costs'] = {**entry['costs'], 'exchange_fee_eur': '55'}
        result = self.evaluate()
        self.assertEqual(result['issues'], [])
        self.assertEqual(result['metrics']['observations'], 0)

    def test_unprofitable_decision_is_skipped_before_opening_evidence_is_required(self):
        self.set_forecast(modeled_return='.002')
        del self.evidence['executions'][SYMBOL][ENTRY]
        result = self.evaluate()
        self.assertEqual(result['issues'], [])
        self.assertEqual(result['metrics']['observations'], 0)
