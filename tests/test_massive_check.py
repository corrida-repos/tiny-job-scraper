from datetime import date
import json
import unittest
from unittest.mock import patch

from pm_scraper.investment.massive_check import verify_daily_bar


class MassiveCheckTests(unittest.TestCase):
    @patch('pm_scraper.investment.massive_check.read_url')
    def test_requests_a_dated_unadjusted_bar_with_header_authentication(self, read_url):
        read_url.return_value = json.dumps({
            'status': 'OK', 'from': '2026-11-30', 'symbol': 'AAPL',
            'low': 30, 'open': 32, 'close': 31.7, 'high': 33, 'volume': 150,
        }).encode()
        verify_daily_bar('fixture-token', date(2026, 11, 30))
        url, = read_url.call_args.args
        self.assertEqual(url, 'https://api.massive.com/v1/open-close/AAPL/2026-11-30?adjusted=false')
        self.assertEqual(read_url.call_args.kwargs['headers']['Authorization'], 'Bearer fixture-token')

    @patch('pm_scraper.investment.massive_check.read_url')
    def test_rejects_a_bar_for_a_different_date(self, read_url):
        read_url.return_value = b'{"status":"OK","from":"2026-11-27","symbol":"AAPL"}'
        with self.assertRaises(ValueError):
            verify_daily_bar('fixture-token', date(2026, 11, 30))
