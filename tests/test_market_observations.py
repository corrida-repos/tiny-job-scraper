from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import json
import zlib

from pm_scraper.investment.observations import archive_session, read_listings

NOW = datetime(2026, 12, 2, 4, 33, tzinfo=timezone.utc)
ISIN = 'DE0007164600'
HEADER = ('ISIN;Currency;Instrument;Mnemonic;Instrument Type;MIC Code;Product Status;Instrument Status;'
          'DisableOnBookTrading;First Trading Date;Last Trading Date;Reporting Market;Primary Market MIC Code\n')
ROW = f'{ISIN};EUR;Fixture;TEST;CS;XETR;Active;Active;N;2015-01-01;;XETA;XFRA\n'
LISTINGS = ('Market:;XETR\nDate Last Update:;02.12.2026\n' + HEADER + ROW).encode()


class ObservationTests(unittest.TestCase):
    def test_listing_date_status_and_ambiguity(self):
        _, listings = read_listings(LISTINGS, NOW)
        self.assertTrue(listings[ISIN]['active'])
        _, inactive = read_listings(LISTINGS.replace(b'Active;Active', b'Active;PendingDeletion'), NOW)
        self.assertFalse(inactive[ISIN]['active'])
        _, ambiguous = read_listings(LISTINGS + ROW.replace('TEST', 'OTHER').encode(), NOW)
        self.assertFalse(ambiguous)
        with self.assertRaisesRegex(ValueError, 'future'):
            read_listings(LISTINGS.replace(b'02.12.2026', b'03.12.2026'), NOW)

    def test_archive_preserves_first_observation_for_a_session(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'state.sqlite3'
            with patch('pm_scraper.investment.observations.fetch_books', return_value={'books': {}}), \
                 patch('pm_scraper.investment.observations.fetch_routing_fees', side_effect=ValueError), \
                 patch('pm_scraper.investment.observations.fetch_notices', return_value={'notices': []}), \
                 patch('pm_scraper.investment.observations.datetime', wraps=datetime) as clock, \
                 patch('pm_scraper.investment.observations.fetch_listings',
                       return_value=('https://example.test/listings.csv', LISTINGS)), \
                 patch('pm_scraper.investment.observations.session_file',
                       return_value=(date(2026, 12, 1), 'https://example.test/prices.gz', b'fixture')), \
                 patch('pm_scraper.investment.observations.parse_trades',
                       side_effect=[{ISIN: {'price_eur': '100'}}, {ISIN: {'price_eur': '101'}}]):
                clock.now.return_value = NOW
                self.assertEqual(archive_session(path, NOW), (1, {'order_book', 'notices'}))
                self.assertEqual(archive_session(path, NOW), (1, {'order_book', 'notices'}))
            with closing(sqlite3.connect(path)) as database:
                payload, = database.execute('SELECT payload FROM research_market_observations').fetchone()
            observed = json.loads(zlib.decompress(payload))
            self.assertEqual(observed['prices'][ISIN]['price_eur'], '100')
            self.assertEqual(observed['price_session'], '2026-12-01')
            self.assertEqual(observed['listing_effective_date'], '2026-12-02')
