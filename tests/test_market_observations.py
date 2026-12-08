from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import json
import zlib

from test_xetra import ROW as TRADE, trades

from pm_scraper.investment.observations import BENCHMARK_ISIN, archive_coverage, archive_session, read_listings

NOW = datetime(2026, 12, 2, 4, 33, tzinfo=timezone.utc)
ISIN = 'DE0007164600'
HEADER = ('ISIN;Currency;Instrument;Mnemonic;Instrument Type;MIC Code;Product Status;Instrument Status;'
          'DisableOnBookTrading;First Trading Date;Last Trading Date;Reporting Market;Primary Market MIC Code\n')
ROW = f'{ISIN};EUR;Fixture;TEST;CS;XETR;Active;Active;N;2015-01-01;;XETA;XFRA\n'
LISTINGS = ('Market:;XETR\nDate Last Update:;02.12.2026\n' + HEADER + ROW).encode()


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('pm_scraper.investment.observations.fetch_classifications', return_value=None))

    def test_listing_date_status_and_ambiguity(self):
        _, listings = read_listings(LISTINGS, NOW)
        self.assertTrue(listings[ISIN]['active'])
        _, inactive = read_listings(LISTINGS.replace(b'Active;Active', b'Active;PendingDeletion'), NOW)
        self.assertFalse(inactive[ISIN]['active'])
        _, ambiguous = read_listings(LISTINGS + ROW.replace('TEST', 'OTHER').encode(), NOW)
        self.assertFalse(ambiguous)
        with self.assertRaisesRegex(ValueError, 'future'):
            read_listings(LISTINGS.replace(b'02.12.2026', b'03.12.2026'), NOW)

    def test_preserves_exchange_cum_ex_indicator(self):
        payload = ('Market:;XETR\nDate Last Update:;02.12.2026\n' +
                   HEADER.rstrip('\n') + ';CUM/EX Indicator\n' + ROW.rstrip('\n') + ';C\n').encode()
        _, listings = read_listings(payload, NOW)
        self.assertEqual(listings[ISIN]['cum_ex_indicator'], 'C')

    def test_archive_refuses_an_older_file_when_the_latest_session_is_missing(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'state.sqlite3'
            with (patch('pm_scraper.investment.observations.datetime', wraps=datetime) as clock,
                  patch('pm_scraper.investment.observations.fetch_listings',
                        return_value=('https://example.test/listings.csv', LISTINGS)),
                  patch('pm_scraper.investment.observations.session_file',
                        return_value=(date(2026, 11, 30), 'https://example.test/stale.gz', b'fixture'))):
                clock.now.return_value = NOW
                with self.assertRaisesRegex(ValueError, 'latest regular Xetra session'):
                    archive_session(path, NOW)
            self.assertFalse(path.exists())

    def test_archive_preserves_first_observation_for_a_session(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'state.sqlite3'
            with patch('pm_scraper.investment.observations.fetch_books', return_value={'books': {}}), \
                 patch('pm_scraper.investment.observations.fetch_routing_fees', side_effect=ValueError), \
                 patch('pm_scraper.investment.observations.fetch_notices', return_value={'notices': []}), \
                 patch('pm_scraper.investment.observations.datetime', wraps=datetime) as clock, \
                 patch('pm_scraper.investment.observations.fetch_listings',
                       return_value=('https://example.test/listings.csv', LISTINGS)) as fetch, \
                 patch('pm_scraper.investment.observations.session_file',
                       return_value=(date(2026, 12, 1), 'https://example.test/prices.gz', b'fixture')), \
                 patch('pm_scraper.investment.observations.parse_trades',
                       side_effect=[{ISIN: {'price_eur': '100'}}, {ISIN: {'price_eur': '101'}}]):
                clock.now.return_value = NOW
                self.assertEqual(archive_session(path, NOW), (1, {'order_book', 'notices'}))
                self.assertEqual(archive_session(path, NOW), (1, {'order_book', 'notices'}))
                fetch.assert_called_once()
            with closing(sqlite3.connect(path)) as database:
                payload, = database.execute('SELECT payload FROM research_market_observations').fetchone()
            observed = json.loads(zlib.decompress(payload))
            self.assertEqual(observed['prices'][ISIN]['price_eur'], '100')
            self.assertEqual(observed['price_session'], '2026-12-01')
            self.assertEqual(observed['listing_effective_date'], '2026-12-02')

    def test_archives_regular_benchmark_separately_and_counts_as_one_session(self):
        benchmark_row = (ROW.replace(ISIN, BENCHMARK_ISIN)
                         .replace(';TEST;CS;', ';DAXEX;ETF;').encode())
        market = dict(TRADE, instrumentIdentificationCode=ISIN,
                      tradingDateAndTime='2026-12-01T16:20:00Z', publicationDateAndTime='2026-12-01T16:20:01Z')
        benchmark = dict(market, instrumentIdentificationCode=BENCHMARK_ISIN, price=210,
                         tradingDateAndTime='2026-12-01T08:02:00Z', publicationDateAndTime='2026-12-01T08:02:01Z')
        late = dict(benchmark, price=219, tradingDateAndTime='2026-12-01T17:10:00Z',
                    publicationDateAndTime='2026-12-01T17:10:01Z', transactionIdentificationCode='extended')
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'state.sqlite3'
            with (patch('pm_scraper.investment.observations.fetch_books', return_value=None),
                  patch('pm_scraper.investment.observations.fetch_routing_fees', return_value=None),
                  patch('pm_scraper.investment.observations.fetch_notices', return_value=None),
                  patch('pm_scraper.investment.observations.datetime', wraps=datetime) as clock,
                  patch('pm_scraper.investment.observations.fetch_listings',
                        return_value=('https://example.test/listings.csv', LISTINGS + benchmark_row)),
                  patch('pm_scraper.investment.observations.session_file',
                        return_value=(date(2026, 12, 1), 'https://example.test/prices.gz', trades(market, benchmark, late)))):
                clock.now.return_value = NOW
                self.assertEqual(archive_session(path, NOW), (1, set()))
            with closing(sqlite3.connect(path)) as database:
                payload, = database.execute('SELECT payload FROM research_market_observations').fetchone()
            observed = json.loads(zlib.decompress(payload))
            self.assertNotIn(BENCHMARK_ISIN, observed['listings'])
            self.assertNotIn(BENCHMARK_ISIN, observed['prices'])
            self.assertEqual(observed['benchmark']['observed_price_bar']['price_eur'], '210')
            coverage = archive_coverage(path, NOW.date())
            self.assertEqual(coverage['consecutive_benchmark_opens'], 1)
            self.assertEqual(coverage['available']['benchmark_open'], 1)
            self.assertIn('opening_book', coverage['gaps']['2026-12-01'])
            later = archive_coverage(path, date(2026, 12, 3))
            self.assertEqual(later['consecutive_benchmark_opens'], 0)
            self.assertEqual(later['latest_expected'], '2026-12-02')
            self.assertEqual(later['gaps']['2026-12-02'], ['missing_session'])
            self.assertEqual(later['available']['benchmark_open'], 1)

    def test_existing_database_without_research_table_has_explicit_missing_sessions(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'state.sqlite3'
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE unrelated (id INTEGER)')
            coverage = archive_coverage(path, NOW.date())
            self.assertEqual(coverage['archived_sessions'], 0)
            self.assertEqual(coverage['consecutive_benchmark_opens'], 0)
            self.assertEqual(coverage['gaps'][coverage['latest_expected']], ['missing_session'])
