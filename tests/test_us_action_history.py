from datetime import date
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pm_scraper.investment.massive_actions import collect_actions
from pm_scraper.investment.us_action_history import ActionHistory, load_actions
from pm_scraper.investment.us_weekly_reversal import ShareEffect


START, END = date(2025, 1, 2), date(2025, 1, 31)
DAY = date(2025, 1, 15)
SPLIT = {'id': 'split-1', 'ticker': 'SPLIT', 'execution_date': str(DAY),
         'split_from': 1, 'split_to': 2, 'historical_adjustment_factor': 0.1}
CASH = {'id': 'cash-1', 'ticker': 'CASH', 'ex_dividend_date': str(DAY), 'cash_amount': 0.25,
        'currency': 'USD', 'declaration_date': '2025-01-03', 'pay_date': '2025-01-30',
        'historical_adjustment_factor': 0.2}


class UsActionHistoryTests(unittest.TestCase):
    @patch('pm_scraper.investment.massive_actions.sleep')
    @patch('pm_scraper.investment.massive_actions.fetch_session')
    def test_round_trip_uses_raw_effects_and_requires_the_entire_date_range(self, fetch_session, _sleep):
        fetch_session.side_effect = [
            json.dumps({'status': 'OK', 'results': [row]}).encode() for row in (SPLIT, CASH)
        ]
        key = bytes(32)
        with TemporaryDirectory() as temp:
            path = Path(temp, 'archive.enc')
            collect_actions('fixture-token', key, START, END, path)
            history = load_actions(path, key, START, END)
            self.assertEqual(history.effect(DAY, 'SPLIT'), ShareEffect(Decimal(2), Decimal(0)))
            self.assertEqual(history.effect(DAY, 'CASH'), ShareEffect(Decimal(1), Decimal('.25')))
            self.assertEqual(history.effect(DAY, 'NONE'), ShareEffect(Decimal(1), Decimal(0)))
            with self.assertRaises(ValueError):
                load_actions(path, key, date(2025, 1, 1), END)

    def test_unresolved_instrument_events_cannot_adjust_a_return(self):
        for rows in ([CASH, SPLIT], [dict(CASH, currency='CAD')], [dict(CASH, pay_date=None)],
                     [dict(CASH, declaration_date=str(DAY))]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                ActionHistory(START, END, {(DAY, 'FIXTURE'): rows}).effect(DAY, 'FIXTURE')

    def test_event_between_scheduled_sessions_needs_manual_resolution(self):
        friday, saturday, monday = date(2025, 1, 10), date(2025, 1, 11), date(2025, 1, 13)
        history = ActionHistory(START, END, {(saturday, 'FIXTURE'): [SPLIT]})
        with self.assertRaises(ValueError):
            history.close_interval(friday, monday, 'FIXTURE')
