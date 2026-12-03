from datetime import date, datetime
import json
import unittest
from unittest.mock import patch

from pm_scraper.investment.massive_check import (
    HISTORY_SESSION, NEW_YORK, verify_daily_bar, verify_grouped_history, verify_listing_history,
)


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

    @patch('pm_scraper.investment.massive_check.request_json')
    def test_grouped_sample_requires_the_original_session_and_the_delisted_stock(self, request_json):
        bar_time = datetime.combine(HISTORY_SESSION, datetime.min.time(), NEW_YORK)
        row = {'o': 10, 'c': 11, 'v': 20, 't': int(bar_time.timestamp() * 1000)}
        request_json.return_value = {
            'adjusted': False, 'resultsCount': 2, 'results': [dict(row, T='AAPL'), dict(row, T='DFS')],
        }
        verify_grouped_history('fixture-token')
        request_json.return_value['results'][1]['T'] = 'OTHER'
        with self.assertRaises(ValueError):
            verify_grouped_history('fixture-token')

    @patch('pm_scraper.investment.massive_check.request_json')
    def test_dated_issuer_history_rejects_a_reused_symbol(self, request_json):
        earlier = {'ticker': 'DFS', 'type': 'CS', 'active': True,
                   'cik': '0001393612', 'share_class_figi': 'fixture'}
        inactive = dict(earlier, active=False, delisted_utc='2025-05-19T00:00:00Z')
        request_json.side_effect = [{'results': [earlier]}, {'results': [inactive]}]
        verify_listing_history('fixture-token', date(2026, 11, 30))
        request_json.side_effect = [
            {'results': [earlier]}, {'results': [dict(inactive, share_class_figi='reused')]},
        ]
        with self.assertRaises(ValueError):
            verify_listing_history('fixture-token', date(2026, 11, 30))
