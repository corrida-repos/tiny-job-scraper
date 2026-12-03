from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from test_firds import LEI, classification_fixture
from unittest.mock import patch
import zlib

from pm_scraper.investment.calendar import last_sessions, session_bounds
from pm_scraper.investment.observations import MOMENTUM_LOOKBACK
from pm_scraper.investment.xetra_live import reviewed_market_rows, store_review

SOURCE = 'https://example.test/review'
NOW = datetime.fromisoformat('2026-12-03T05:30:00Z')
OBSERVED = '2026-12-03T04:30:00Z'
ISIN = 'DE0007164600'
COSTS = dict.fromkeys(('half_spread', 'slippage', 'transaction_tax', 'exchange_fee_eur'), '0')


class LocalXetraScreenTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.database = Path(self.folder.name) / 'state.sqlite3'
        self.reviews = {}
        self.evidence = {
            'decision': {'cutoff': OBSERVED, 'eligible_isins': [ISIN], 'source': SOURCE},
            'returns': {ISIN: self.reviews},
            'fees': {'dated': {'effective': '2026-11-01', 'verified_through': '2026-12-31',
                               'zero_turnover_eur': '0', 'commission': '0', 'minimum_eur': '0',
                               'conversion': '0', 'commission_basis': 'full_order', 'source': SOURCE}},
        }
        sessions = last_sessions('XETR', NOW.date() - timedelta(days=1), MOMENTUM_LOOKBACK + 1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('CREATE TABLE research_market_observations (exchange, session_date, payload)')
            for index, day in enumerate(sessions):
                opened, closed = session_bounds('XETR', day)
                close = closed.isoformat()
                quote_minute = (opened + timedelta(minutes=4)).isoformat()
                observed = OBSERVED if day == sessions[-1] else close
                price = str(100 + index)
                self.reviews[str(day)] = self.review_row(price, observed)
                snapshot = {'schema_version': 2, 'exchange': 'XETR', 'price_session': str(day),
                            'listing_observed_at': close, 'recorded_at': observed,
                            'regular_session': ['', close], 'listing_source': SOURCE, 'price_source': SOURCE,
                            'listings': {ISIN: {'ticker': 'SAP', 'name': 'Fixture', 'active': True,
                                                'instrument_type': 'CS', 'segment': 'XETA'}},
                            'price_cutoff': observed,
                            'execution_evidence': {
                                'classifications': classification_fixture(ISIN, observed, str(day)),
                                'order_book': {'opening': {'source': SOURCE, 'minute': quote_minute, 'books': {
                                    ISIN: {'venue': 'XETA', 'quoted_at': quote_minute,
                                           'bid_eur': str(Decimal(price) - 1), 'ask_eur': str(Decimal(price) + 1),
                                           'bid_quantity': '10', 'ask_quantity': '10'},
                                }}},
                            },
                            'prices': {ISIN: {'price_eur': price, 'quoted_at': close, 'venue': 'XETA',
                                             'open_price_eur': price, 'opened_at': opened.isoformat()}}}
                db.execute('INSERT INTO research_market_observations VALUES (?, ?, ?)',
                           ('XETR', str(day), zlib.compress(json.dumps(snapshot).encode())))
        self.reviews[str(sessions[-1])]['order_terms'] = {
            'available_at': OBSERVED, 'fee_schedule': 'dated', 'source': SOURCE,
            'monthly_turnover_eur': '0', 'buy_costs': COSTS, 'sell_costs': COSTS,
        }

    @staticmethod
    def review_row(price, observed):
        return {'source': SOURCE, 'available_at': observed, 'close_eur': price, 'total_return_level': price,
                'common_stock': True, 'issuer_country': 'DE', 'fully_paid_cash_equity': True,
                'additional_liability': False, 'issuer_lei': LEI, 'sector': 'Technology', 'minimum_notional_eur': '1'}

    def store(self, receipt=OBSERVED, *, checked=False):
        with patch('pm_scraper.investment.xetra_live.datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime.fromisoformat(receipt)
            store_review(self.database, json.dumps(self.evidence).encode(), order_size="250" if checked else None)

    def test_builds_actionable_rows_from_archive_and_dated_review(self):
        self.assertIsNone(reviewed_market_rows(self.database, NOW, '250'))
        self.store(checked=True)
        [row] = reviewed_market_rows(self.database, NOW, '250')
        self.assertEqual((row['ticker'], row['momentum_126'], row['price']), ('SAP', '1.26', '226'))
        self.assertEqual(row['signal_available_at'], '2026-12-03T04:30:00+00:00')
        self.assertEqual(row['execution_type'], 'fully_paid_cash_equity')
        self.assertGreater(Decimal(row['buy_costs']['half_spread']), 0)
        self.assertEqual(row['order_terms']['opening_cost_sessions'][-1], '2026-12-02')
        self.store()
        self.evidence['decision']['eligible_isins'] = []
        with self.assertRaisesRegex(ValueError, 'different review'):
            self.store()

    def test_rejects_late_receipt_and_missing_classification_evidence(self):
        self.store(receipt='2026-12-03T05:45:00Z')
        self.assertIsNone(reviewed_market_rows(self.database, NOW, '250'))
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('DELETE FROM research_market_observations WHERE session_date = ?', ('2026-12-02',))
        with self.assertRaisesRegex(ValueError, 'missing consecutive'):
            reviewed_market_rows(self.database, datetime.fromisoformat('2026-12-03T05:50:00Z'), '250')

    def test_checked_intake_leaves_no_review_on_unmatched_rows_or_late_arrival(self):
        self.evidence['decision']['eligible_isins'] = []
        with self.assertRaisesRegex(ValueError, 'differs from the reviewed candidates'):
            self.store(checked=True)
        self.evidence['decision']['eligible_isins'] = [ISIN]
        with self.assertRaisesRegex(ValueError, 'report deadline'):
            self.store(receipt='2026-12-03T06:01:00Z', checked=True)
        self.assertIsNone(reviewed_market_rows(self.database, NOW, '250'))
