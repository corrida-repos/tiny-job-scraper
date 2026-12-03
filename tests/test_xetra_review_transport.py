from hashlib import sha256
import os
import unittest
from unittest.mock import patch

from pm_scraper.investment.review_transport import encrypt_review, fetch_review


class XetraReviewTransportTests(unittest.TestCase):
    def test_download_is_private_pinned_and_authenticated(self):
        payload = b'{"fixture":true}'
        key = bytes(32)
        encrypted = encrypt_review(payload, key)
        digest = sha256(encrypted).hexdigest()
        self.assertNotIn(payload, encrypted)
        with (patch.dict(os.environ, {'INVESTMENT_XETRA_REVIEW_URL': 'https://example.test/review.enc',
                                     'INVESTMENT_XETRA_REVIEW_TOKEN': 'test-token'}),
              patch('pm_scraper.investment.review_transport.read_url', return_value=encrypted) as read):
            self.assertEqual(fetch_review(digest, key), payload)
            self.assertEqual(read.call_args.kwargs['headers'], {'Authorization': 'Bearer test-token'})
            with self.assertRaisesRegex(ValueError, 'digest does not match'):
                fetch_review('f' * 64, key)
            with self.assertRaisesRegex(ValueError, 'authentication failed'):
                fetch_review(digest, bytes([1]) * 32)
            read.return_value = encrypted[:-1] + bytes([encrypted[-1] ^ 1])
            with self.assertRaisesRegex(ValueError, 'authentication failed'):
                fetch_review(sha256(read.return_value).hexdigest(), key)

    def test_malformed_digest_never_accesses_the_network(self):
        with patch('pm_scraper.investment.review_transport.read_url') as read:
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                fetch_review('bad', bytes(32))
        read.assert_not_called()
