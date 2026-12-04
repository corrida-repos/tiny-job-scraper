from datetime import date
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pm_scraper.investment.us_execution_archive import Window, archive_execution, load_execution, seal_order_windows
from pm_scraper.investment.us_session_bars import boundary_start
from pm_scraper.investment.us_weekly_execution import ExecutionPrint


DAY = date(2025, 1, 3)


class UsExecutionArchiveTests(unittest.TestCase):
    @patch('pm_scraper.investment.us_execution_archive.sleep')
    @patch('pm_scraper.investment.us_execution_archive.fetch_session')
    def test_round_trip_distinguishes_an_observed_minute_from_no_qualifying_print(self, fetch, _sleep):
        buy, sale = Window(DAY, 'FIXTURE', 'buy'), Window(DAY, 'FIXTURE', 'sell')
        minute = int(boundary_start(DAY, 'buy').timestamp() * 1000)
        fetch.side_effect = [
            json.dumps({'status': 'OK', 'ticker': 'FIXTURE', 'adjusted': False,
                        'results': [{'t': minute, 'l': 10, 'h': 12, 'o': 10, 'c': 11, 'v': 80}]}).encode(),
            b'{"status":"OK","ticker":"FIXTURE","resultsCount":0}',
        ]
        plan = SimpleNamespace(start=DAY, end=DAY, digest='registered')
        with TemporaryDirectory() as temp:
            request, archive = Path(temp, 'requests.enc'), Path(temp, 'execution.enc')
            key = bytes(32)
            seal_order_windows(plan, {buy, sale}, key, request)
            self.assertEqual(archive_execution(plan, request, key, 'fixture-token', archive), 2)
            self.assertEqual(load_execution(plan, archive, key),
                             {buy: ExecutionPrint(Decimal(12), Decimal(80)), sale: None})
            changed = SimpleNamespace(start=DAY, end=DAY, digest='changed')
            with self.assertRaises(ValueError):
                load_execution(changed, archive, key)
