from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import unittest

from pm_scraper.investment.ecb_fx import UsdEurReferences
from pm_scraper.investment.us_execution_archive import Window
from pm_scraper.investment.us_holdout_runner import (
    affordable_liquidity_coverage, annotate_issuer_covers, compile_reviewed_universe, eligibility_inventory,
    export_age_packet,
    issuer_lead_coverage, issuer_proof_digest,
    issuer_leads, liquidity_inventory, order_windows,
    reuse_issuer_leads, reviewed_universe_member, scan_issuer_groups, validate_universe_scan,
)
from pm_scraper.investment.us_review_evidence import EligibilityReview, MissingEligibilityEvidence
from pm_scraper.investment.us_weekly_plan import load_plan
from pm_scraper.investment.us_weekly_reversal import Candidate, Close, decision_weeks


ROOT = Path(__file__).resolve().parents[1]


class UsHoldoutRunnerTests(unittest.TestCase):
    def test_age_export_preserves_exact_decimal_corporate_action_values(self):
        import json
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        with TemporaryDirectory() as directory:
            path = Path(directory) / 'fixture.age'
            with patch('pm_scraper.investment.us_holdout_runner.run',
                       return_value=SimpleNamespace(returncode=0, stdout=b'encrypted')) as encrypt:
                export_age_packet({'rows': [{'cash_amount': Decimal('0.07500000001')}]}, 'recipient', path)
            self.assertEqual(json.loads(encrypt.call_args.kwargs['input'])['rows'][0]['cash_amount'], '0.07500000001')
            self.assertEqual(path.read_bytes(), b'encrypted')

    def test_universe_compiler_rejects_unreviewed_proofs_and_keeps_restrictions(self):
        basic = {'entry_session': '2025-12-01', 'exit_session': '2025-12-05', 'listing_session': '2025-11-28',
                 'cutoff': '2025-12-01T06:00:00Z', 'ticker': 'A', 'share_class': 'class-a',
                 'cik': '0000012345', 'primary_exchange': 'XNAS'}
        inventory = {'scope': 'liquidity-only-coverage', 'plan_sha256': 'previous-plan', 'rows': [basic]}
        match = basic | {'filing_status': 'lead', 'cover_status': 'matched', 'cover_exchange': 'XNAS',
                         'cover_title': 'Common Stock', 'source': 'https://www.sec.gov/exhibit',
                         'cover_source': 'https://www.sec.gov/report', 'sec_opening_restrictions': [],
                         'available_at': '2025-11-28T15:00:00Z'}
        scan = inventory | {'rows': [match]}
        with self.assertRaisesRegex(ValueError, 'explicit review decision'):
            compile_reviewed_universe(inventory, scan, {}, 'new-plan')
        approved = compile_reviewed_universe(inventory, scan, {issuer_proof_digest(match): True}, 'new-plan')
        self.assertEqual(approved['universe_scan']['decisions'], 'A')
        self.assertEqual(approved['rows'][0]['listing_status'], 'unknown')
        blocked = match | {'sec_opening_restrictions': [{'known_at_cutoff': True}]}
        self.assertEqual(compile_reviewed_universe(
            inventory, scan | {'rows': [blocked]}, {}, 'new-plan')['universe_scan']['decisions'], 'R')

    def test_registered_universe_rejects_an_incomplete_scan_or_unreviewed_approval(self):
        from pm_scraper.investment.research import research_digest

        rows = [{'entry_session': '2025-12-01', 'share_class': 'class-a'},
                {'entry_session': '2025-12-01', 'share_class': 'class-b'}]
        empty = EligibilityReview.from_rows([])
        manifest = {'inventory_sha256': research_digest(rows), 'decisions': 'MU'}
        validate_universe_scan(rows, manifest, empty)
        with self.assertRaisesRegex(ValueError, 'every liquidity record'):
            validate_universe_scan(rows, manifest | {'decisions': 'M'}, empty)
        with self.assertRaisesRegex(ValueError, 'do not match'):
            validate_universe_scan(rows, manifest | {'decisions': 'AU'}, empty)

    def test_reviewed_universe_requires_identity_from_the_original_listing_day(self):
        week, = decision_weeks(date(2025, 12, 1), date(2025, 12, 5))
        day = week.lookback[-1]
        inputs = SimpleNamespace(issuers={day: {'A': '0000012345'}},
                                 primary_exchanges={day: {'A': 'XNAS'}})
        row = {'entry_session': str(week.entry), 'listing_session': str(day), 'ticker': 'A',
               'share_class': 'class-a', 'cik': '0000012345', 'primary_exchange': 'XNAS',
               'available_at': '2025-11-28T15:00:00Z', 'source': 'https://example.test/issuer',
               'listing_status': 'unknown', 'execution_type': 'fully_paid_cash_equity',
               'security_type': 'common_stock', 'currency': 'USD', 'additional_liability': False}
        reviewed = EligibilityReview.from_rows([row], opening_minute=True)
        self.assertTrue(reviewed_universe_member(inputs, reviewed, week, 'A', 'class-a'))
        self.assertFalse(reviewed_universe_member(inputs, reviewed, week, 'B', 'class-b'))
        inputs.primary_exchanges[day]['A'] = 'XNYS'
        with self.assertRaisesRegex(ValueError, 'does not match'):
            reviewed_universe_member(inputs, reviewed, week, 'A', 'class-a')
        dividend = row | {'ordinary_us_source_dividends': True, 'dividend_source': 'https://www.sec.gov/filing',
                          'dividend_source_available_at': '2025-12-01T10:00:00Z'}
        reviewed = EligibilityReview.from_rows([dividend], opening_minute=True)
        candidate = Candidate('A', 'class-a', Decimal(90), Decimal('-.08'))
        with self.assertRaisesRegex(ValueError, 'unavailable at the decision cutoff'):
            reviewed.ordinary_us_source(week, candidate)

    def test_local_issuer_scan_resumes_only_for_matching_rows_and_settings(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        rows = [{'ticker': 'A', 'cik': '0000012345', 'cutoff': '2025-12-01T06:00:00Z'}]
        leads = [rows[0] | {'filing_status': 'missing'}]
        with TemporaryDirectory() as directory:
            checkpoint = Path(directory) / 'private'
            with patch('pm_scraper.investment.us_holdout_runner.issuer_leads', return_value=leads) as fetch:
                self.assertEqual(scan_issuer_groups(rows, checkpoint, check_registrations=False,
                                                    check_covers=False), leads)
                self.assertEqual(scan_issuer_groups(rows, checkpoint, check_registrations=False,
                                                    check_covers=False), leads)
                fetch.assert_called_once()
                scan_issuer_groups(rows, checkpoint, check_registrations=True, check_covers=False)
                self.assertEqual(fetch.call_count, 2)

    def test_refreshed_inventory_never_reuses_a_cover_decision_or_a_different_identity(self):
        row = {'entry_session': '2025-12-01', 'share_class': 'class-a', 'ticker': 'A',
               'cik': '0000012345', 'primary_exchange': 'XNYS'}
        packet = {'plan_sha256': 'fixture', 'scope': 'liquidity-only-coverage', 'rows': [row]}
        lead = row | {'filing_status': 'lead', 'cover_status': 'matched', 'source': 'https://www.sec.gov/example'}
        prior = packet | {'rows': [lead]}
        refreshed, = reuse_issuer_leads(packet, prior)
        self.assertEqual(refreshed['source'], lead['source'])
        self.assertNotIn('cover_status', refreshed)
        with self.assertRaisesRegex(ValueError, 'inventory identity'):
            reuse_issuer_leads(packet, prior | {'rows': [lead | {'cik': '0000054321'}]})

    def test_issuer_collection_groups_requests_without_reordering_candidates(self):
        from unittest.mock import patch

        rows = [{'ticker': ticker, 'cik': cik, 'cutoff': '2025-12-01T06:00:00Z'}
                for ticker, cik in [('A', '0000000002'), ('B', '0000000001'), ('C', '0000000002')]]
        with patch('pm_scraper.investment.sec_us_share.find_share_filing', return_value=None) as fetch:
            results = issuer_leads(rows)
        self.assertEqual([call.args[1] for call in fetch.call_args_list], ['B', 'A', 'C'])
        self.assertEqual([row['ticker'] for row in results], ['A', 'B', 'C'])

    def test_liquidity_inventory_includes_stocks_even_without_a_reversal_signal(self):
        plan = load_plan(ROOT / 'config' / 'us-weekly-reversal.json')
        week, = decision_weeks(date(2025, 12, 1), date(2025, 12, 5))
        flat = Close(Decimal(90), Decimal(100), Decimal(9000))
        inputs = SimpleNamespace(
            closes={day: {'A': flat} for day in week.lookback},
            common_shares={day: {'A': 'class-a'} for day in week.lookback},
            issuers={week.lookback[-1]: {'A': '0000012345'}},
            primary_exchanges={week.lookback[-1]: {'A': 'XNYS'}},
        )
        inventory = liquidity_inventory(plan, inputs, [week])
        row, = inventory['rows']
        self.assertEqual(inventory['scope'], 'liquidity-only-coverage')
        self.assertEqual((row['ticker'], row['share_class'], row['cik']), ('A', 'class-a', '0000012345'))
        self.assertEqual(row['primary_exchange'], 'XNYS')
        self.assertNotIn('signal_return', row)

    def test_liquidity_coverage_requires_pre_cutoff_evidence_and_cash_affordability(self):
        plan = load_plan(ROOT / 'config' / 'us-weekly-reversal.json')
        week, = decision_weeks(date(2025, 12, 1), date(2025, 12, 5))
        refs = UsdEurReferences((date(2025, 11, 28),), (Decimal('1.10'),))
        prices = {'A': Close(Decimal(90), Decimal(100), Decimal(9000)),
                  'B': Close(Decimal(400), Decimal(100), Decimal(40000))}
        market = SimpleNamespace(closes={day: prices for day in week.lookback},
                                 common_shares={day: {'A': 'a', 'B': 'b'} for day in week.lookback})
        row = {'entry_session': str(week.entry), 'listing_status': 'active',
               'execution_type': 'fully_paid_cash_equity', 'security_type': 'common_stock',
               'currency': 'USD', 'additional_liability': False, 'source': 'https://example.test/issuer',
               'available_at': '2025-11-28T15:00:00Z'}
        review = EligibilityReview.from_rows([row | {'ticker': 'A', 'share_class': 'a'},
                                              row | {'ticker': 'B', 'share_class': 'b'}])
        report = affordable_liquidity_coverage(plan, market, refs, review, [week])
        self.assertEqual(report['median_verified_affordable_shares'], 1)
        self.assertEqual(report['distinct_verified_affordable_share_classes'], 1)
        late = EligibilityReview.from_rows([row | {'ticker': 'A', 'share_class': 'a',
                                                   'available_at': '2025-12-01T10:00:00Z'}])
        self.assertEqual(affordable_liquidity_coverage(
            plan, market, refs, late, [week])['weeks_with_verified_affordable_shares'], 0)

    def test_missing_eligibility_counts_blocked_weeks_without_selecting_orders(self):
        plan = load_plan(ROOT / 'config' / 'us-weekly-reversal.json')
        weeks = tuple(decision_weeks(date(2025, 12, 1), date(2025, 12, 12)))
        refs = UsdEurReferences((date(2025, 11, 28), date(2025, 12, 5)), (Decimal('1.10'), Decimal('1.10')))
        candidate = Candidate('FIXTURE', 'fixture-id', Decimal(90), Decimal('-.08'))
        ranked = {week.entry: [candidate] for week in weeks}
        with self.assertRaisesRegex(MissingEligibilityEvidence, '2 of 2 decision weeks'):
            order_windows(plan, refs, EligibilityReview.from_rows([]), weeks, ranked)

    def test_cover_review_preserves_exhibit_and_rejects_late_evidence(self):
        from unittest.mock import patch

        row = {'ticker': 'FIXTURE', 'filing_status': 'lead', 'source': 'https://www.sec.gov/exhibit',
               'available_at': '2025-11-28T15:00:00Z', 'cutoff': '2025-12-01T06:00:00Z'}
        cover = ('https://www.sec.gov/cover', 'Common Stock')
        with patch('pm_scraper.investment.sec_us_share.filing_cover_evidence', return_value=cover):
            matched, missing = annotate_issuer_covers([row, row | {'filing_status': 'missing'}])
            self.assertEqual(matched['cover_source'], cover[0])
            self.assertEqual(matched['source'], row['source'])
            self.assertEqual(missing['cover_status'], 'no_filing_lead')
            with self.assertRaisesRegex(ValueError, 'newer than'):
                annotate_issuer_covers([row | {'available_at': '2025-12-02T00:00:00Z'}])

    def test_lead_audit_distinguishes_top_candidates_and_unavailable_sources(self):
        rows = [{'entry_session': session, 'filing_status': status} for session, status in (
            ('2025-12-01', 'unavailable'), ('2025-12-01', 'lead'),
            ('2025-12-08', 'lead'), ('2025-12-15', 'missing'),
        )]
        self.assertEqual(issuer_lead_coverage(rows), {
            'candidate_rows_with_leads': 2, 'candidate_rows_without_leads': 1,
            'candidate_rows_source_unavailable': 1, 'sessions_with_candidates': 3,
            'sessions_with_any_lead': 2, 'sessions_with_top_candidate_lead': 1,
        })

    def test_cover_depth_counts_unique_classes_and_weeks_without_a_match(self):
        matched = {'entry_session': '2025-12-01', 'filing_status': 'lead',
                   'cover_status': 'matched', 'share_class': 'class-a'}
        uncovered = matched | {'entry_session': '2025-12-08', 'cover_status': 'manual_review'}
        coverage = issuer_lead_coverage([matched, matched.copy(), uncovered])
        self.assertEqual(coverage['sessions_with_cover_match'], 1)
        self.assertEqual(coverage['minimum_cover_matches_per_session'], 0)
        self.assertEqual(coverage['median_cover_matches_per_session'], 0.5)
        self.assertEqual(coverage['maximum_cover_matches_per_session'], 1)
        self.assertEqual(coverage['distinct_cover_matched_share_classes'], 1)

    def test_audit_counts_known_and_late_sec_restrictions_by_row(self):
        row = {'entry_session': '2025-12-01', 'filing_status': 'lead'}
        coverage = issuer_lead_coverage([
            row | {'sec_opening_restrictions': [{'known_at_cutoff': True}, {'known_at_cutoff': True}]},
            row | {'sec_opening_restrictions': [{'known_at_cutoff': False}]},
            row | {'sec_opening_restrictions': []},
        ])
        self.assertEqual(coverage['candidate_rows_with_sec_restriction_known_at_cutoff'], 1)
        self.assertEqual(coverage['candidate_rows_with_sec_restriction_published_after_cutoff'], 1)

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

    def test_inventory_lists_affordable_issuers_without_execution_evidence(self):
        plan = load_plan(ROOT / 'config' / 'us-weekly-reversal.json')
        week, = decision_weeks(date(2025, 12, 1), date(2025, 12, 5))
        refs = UsdEurReferences((date(2025, 11, 28),), (Decimal('1.10'),))
        a = Candidate('A', 'a', Decimal(90), Decimal('-.08'))
        b = Candidate('B', 'b', Decimal(400), Decimal('-.03'))
        inputs = SimpleNamespace(issuers={week.lookback[-1]: {'A': '0000012345'}})
        inventory = eligibility_inventory(plan, inputs, refs, [week], {week.entry: [a, b]})
        row, = inventory['rows']
        self.assertEqual((row['ticker'], row['cik'], row['entry_session']), ('A', '0000012345', str(week.entry)))

    def test_open_issuer_leads_writes_private_file_without_replacing_existing_output(self):
        import base64
        import contextlib
        import io
        import json
        import tempfile
        from unittest.mock import patch

        from pm_scraper.investment.envelope import encrypt_payload
        from pm_scraper.investment.us_holdout_runner import LEADS_DOMAIN, MAX_RESULT_BYTES, main

        config = ROOT / 'config' / 'us-weekly-reversal-opening-minute.json'
        digest = load_plan(config).digest
        key = bytes(32)
        packet = {'plan_sha256': digest, 'rows': [{'ticker': 'PRIVATEFIXTURE'}]}
        with tempfile.TemporaryDirectory() as directory:
            inputs = Path(directory)
            archive = inputs / 'issuer-leads' / 'leads.enc'
            archive.parent.mkdir()
            archive.write_bytes(encrypt_payload(json.dumps(packet).encode(), key, LEADS_DOMAIN, MAX_RESULT_BYTES))
            output = inputs / 'review.json'
            arguments = ['open-issuer-leads', '--plan', str(config), '--registered-plan', digest,
                         '--inputs', directory, '--output', str(output)]
            messages = io.StringIO()
            with (patch('sys.argv', ['runner', *arguments]),
                  patch.dict('os.environ', {'STATE_ENCRYPTION_KEY': base64.b64encode(key).decode()}),
                  contextlib.redirect_stdout(messages)):
                self.assertEqual(main(), 0)
                self.assertEqual(main(), 1)
            self.assertEqual(json.loads(output.read_text()), packet)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            self.assertNotIn('PRIVATEFIXTURE', messages.getvalue())
