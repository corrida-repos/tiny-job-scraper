from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import unittest

from test_firds import LEI, classification_fixture

from pm_scraper.investment.calendar import last_sessions
from pm_scraper.investment.momentum_inputs import build_signals
from pm_scraper.investment.observations import MOMENTUM_LOOKBACK


class MomentumInputsTests(unittest.TestCase):
    def test_uses_only_complete_reviewed_history_available_at_signal_cutoff(self):
        sessions = last_sessions('XETR', date(2026, 12, 1), MOMENTUM_LOOKBACK + 1)
        self.assertEqual(len(sessions), 127)
        isin = 'DE0007164600'
        snapshots, reviews = [], {isin: {}}
        for index, day in enumerate(sessions):
            close = datetime.combine(day, time(16, 0), timezone.utc)
            recorded = close + timedelta(hours=4)
            day_key = day.isoformat()
            snapshots.append({
                'schema_version': 2, 'exchange': 'XETR', 'price_session': day_key,
                'regular_session': [(close - timedelta(hours=8)).isoformat(), close.isoformat()],
                'recorded_at': recorded.isoformat(), 'listing_observed_at': recorded.isoformat(),
                'listings': {isin: {'active': True, 'instrument_type': 'CS', 'ticker': 'SAP', 'segment': 'XETA'}},
                'execution_evidence': {'classifications': classification_fixture(isin, recorded.isoformat(), day_key)},
                'prices': {isin: {'price_eur': '100', 'venue': 'XETA', 'quoted_at': close.isoformat()}},
            })
            reviews[isin][day_key] = {
                'source': 'https://example.test/review', 'available_at': recorded.isoformat(), 'close_eur': '100',
                'common_stock': True, 'issuer_country': 'DE', 'fully_paid_cash_equity': True,
                'additional_liability': False, 'issuer_lei': LEI, 'sector': 'Technology', 'minimum_notional_eur': '1',
                'total_return_level': str(100 + index),
            }
        [event] = build_signals(snapshots, reviews)
        [signal] = event['rows']
        self.assertEqual((signal['market_symbol'], Decimal(signal['momentum_126'])), ('XETR:SAP', Decimal('1.26')))
        self.assertFalse(build_signals(snapshots[1:], reviews))
        reviews[isin][sessions[0].isoformat()]['close_eur'] = '99'
        self.assertFalse(build_signals(snapshots, reviews))
        reviews[isin][sessions[0].isoformat()]['close_eur'] = '100'
        reviews[isin][sessions[-1].isoformat()]['available_at'] = '2026-12-02T00:00:00Z'
        self.assertFalse(build_signals(snapshots, reviews))
