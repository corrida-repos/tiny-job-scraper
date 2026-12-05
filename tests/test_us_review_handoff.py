import unittest

from pm_scraper.investment.us_review_handoff import open_from_dispatch, recipient_public, seal_for_actions


class UsReviewHandoffTests(unittest.TestCase):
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
