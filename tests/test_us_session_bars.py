from datetime import date, datetime, timezone
from decimal import Decimal
import unittest

from pm_scraper.investment.us_session_bars import boundary_start, conservative_print
from pm_scraper.investment.us_weekly_execution import ExecutionPrint


class SessionBarTests(unittest.TestCase):
    def test_short_session_uses_last_regular_minute(self):
        self.assertEqual(boundary_start(date(2025, 11, 28), 'sell'),
                         datetime(2025, 11, 28, 17, 59, tzinfo=timezone.utc))

    def test_uses_adverse_edges_and_ignores_surrounding_minutes(self):
        moment = datetime(2025, 1, 3, 14, 30, tzinfo=timezone.utc)
        stamp = int(moment.timestamp() * 1000)
        bar = {'t': stamp, 'l': 10, 'h': 12, 'o': 11, 'c': 11, 'v': 80}
        report = {'adjusted': False, 'ticker': 'FIXTURE',
                  'results': [dict(bar, t=stamp - 60_000), bar]}
        self.assertEqual(conservative_print(report, 'FIXTURE', moment, 'buy'),
                         ExecutionPrint(Decimal(12), Decimal(80)))
        self.assertEqual(conservative_print(report, 'FIXTURE', moment, 'sell'),
                         ExecutionPrint(Decimal(10), Decimal(80)))
        report['results'].pop()
        with self.assertRaises(ValueError):
            conservative_print(report, 'FIXTURE', moment, 'buy')
