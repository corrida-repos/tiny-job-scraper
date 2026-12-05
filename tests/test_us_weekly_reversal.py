from datetime import date
from decimal import Decimal
import unittest

from pm_scraper.investment.us_weekly_reversal import Close, ShareEffect, decision_weeks, rank_candidates


class WeeklyReversalTests(unittest.TestCase):
    def test_calendar_keeps_the_early_close_and_rejects_an_incomplete_week(self):
        start, end = date(2025, 11, 24), date(2025, 12, 4)
        week, = decision_weeks(start, end)
        self.assertEqual(week.entry, start)
        self.assertEqual(week.exit, date(2025, 11, 28))
        self.assertEqual(week.cutoff.hour, 6)
        self.assertEqual(week.lookback[-1], date(2025, 11, 21))
        self.assertEqual(len(week.lookback), 20)
        self.assertEqual(week.signal_start, date(2025, 11, 14))

    def test_signal_ranks_declines_after_actions_and_filters_reused_tickers(self):
        week, = decision_weeks(date(2025, 12, 1), date(2025, 12, 5))
        observations = {
            day: {ticker: Close(Decimal(100), Decimal(10), Decimal(1000)) for ticker in ('A', 'B', 'C', 'D')}
            for day in week.lookback
        }
        snapshot = {'A': 'alpha', 'B': 'beta', 'C': 'split', 'D': 'reuse'}
        effective = week.lookback[-1]
        for ticker, price in (('A', 80), ('B', 92), ('C', 50), ('D', 60)):
            observations[effective][ticker] = Close(Decimal(price), Decimal(10), Decimal(1000))
        refs = {day: snapshot.copy() for day in week.lookback}
        refs[week.signal_start]['D'] = 'previous-class'
        effects = {
            (effective, 'beta'): ShareEffect(Decimal(1), Decimal(3)),
            (effective, 'split'): ShareEffect(Decimal(2), Decimal(0)),
            (week.entry, 'alpha'): ShareEffect(Decimal(10), Decimal(0)),
        }
        candidates = rank_candidates(week, observations, refs, lambda _, day, _ticker, share: effects.get((day, share)))
        self.assertEqual([(row.ticker, row.signal_return) for row in candidates],
                         [('A', Decimal('-.20')), ('B', Decimal('-.05'))])

        calls = set()

        def action_between(_, day, ticker, share):
            calls.add(ticker)
            return effects.get((day, share))

        candidates = rank_candidates(week, observations, refs, action_between,
                                     can_rank=lambda ticker, share: ticker == 'B' and share == 'beta')
        self.assertEqual([row.ticker for row in candidates], ['B'])
        self.assertEqual(calls, {'B'})

    def test_missing_market_session_fails_the_ranking(self):
        week, = decision_weeks(date(2025, 12, 1), date(2025, 12, 5))
        with self.assertRaises(KeyError):
            rank_candidates(week, {}, {}, lambda *_: None)
