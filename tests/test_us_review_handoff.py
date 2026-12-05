import unittest
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from pm_scraper.investment.us_review_handoff import open_from_dispatch, recipient_public, seal_for_actions
from pm_scraper.investment.us_review_evidence import load_review, provisional_liquidity_review, seal_review
from pm_scraper.investment.us_weekly_plan import load_plan


class UsReviewHandoffTests(unittest.TestCase):
    def test_provisional_coverage_cannot_be_imported_or_opened_as_strategy_eligibility(self):
        config = Path(__file__).resolve().parents[1] / 'config' / 'us-weekly-reversal-opening-minute.json'
        plan = load_plan(config)
        row = {'entry_session': '2025-12-01', 'ticker': 'FIXTURE', 'share_class': 'class-a',
               'available_at': '2025-11-28T15:00:00Z', 'cutoff': '2025-12-01T06:00:00Z',
               'cover_status': 'matched', 'cover_exchange': 'XNYS', 'primary_exchange': 'XNYS',
               'source': 'https://www.sec.gov/exhibit', 'cover_source': 'https://www.sec.gov/cover',
               'sec_opening_restrictions': []}
        packet = {'plan_sha256': plan.digest, 'scope': 'liquidity-only-coverage',
                  'rows': [row, row | {'ticker': 'BLOCKED', 'sec_opening_restrictions': [{'known_at_cutoff': True}]}]}
        review = provisional_liquidity_review(packet, plan.digest)
        self.assertEqual([item['ticker'] for item in review['rows']], ['FIXTURE'])
        key = b'a' * 32
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'review.enc'
            payload = json.dumps(review).encode()
            with self.assertRaisesRegex(ValueError, 'this purpose'):
                seal_review(payload, plan, 'eligibility', key, path)
            seal_review(payload, plan, 'liquidity-coverage', key, path)
            self.assertEqual(load_review(path, key, plan.digest, 'liquidity-coverage'), review['rows'])
            with self.assertRaises(ValueError):
                load_review(path, key, plan.digest, 'eligibility')

    def test_round_trip_requires_the_matching_actions_key(self):
        state_key = b'a' * 32
        review = b'{"rows":[{"ticker":"PRIVATEFIXTURE"}]}'
        public = recipient_public(state_key)
        first = seal_for_actions(review, public)
        self.assertNotEqual(first, seal_for_actions(review, public))
        self.assertNotIn('PRIVATEFIXTURE', first)
        self.assertEqual(open_from_dispatch(first, state_key), review)
        with self.assertRaises(ValueError):
            open_from_dispatch(first, b'b' * 32)
        with self.assertRaises(ValueError):
            open_from_dispatch(first[:-8] + 'AAAAAAAA', state_key)
