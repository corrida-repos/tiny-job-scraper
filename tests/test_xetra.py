import gzip
import json
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from pm_scraper.investment.xetra import fetch_references, parse_trades

DAY = date(2026, 12, 1)
CUTOFF = datetime(2026, 12, 2, 4, 33, tzinfo=timezone.utc)
ISIN = 'DE0007164600'
ROW = dict(instrumentIdentificationCode=ISIN, price=120.5, priceCurrency='EUR',
           venueOfExecution='XETA', priceNotation='MONE', tradingSystem='CLOB',
           quantity=10, tradingDateAndTime='2026-12-01T16:30:00.235Z',
           publicationDateAndTime='2026-12-01T16:30:00.240Z', transactionIdentificationCode='old')


def trades(*rows):
    return gzip.compress('\n'.join(map(json.dumps, rows)).encode())


class XetraTests(unittest.TestCase):
    def test_select_latest_on_book_eur_trade_and_ignore_cancellations(self):
        newest = dict(ROW, price=121.25, transactionIdentificationCode='new',
                      tradingDateAndTime='2026-12-01T16:34:20.359Z',
                      publicationDateAndTime='2026-12-01T16:34:20.360Z')
        payload = trades(
            dict(newest, flags='CANC'), newest, ROW,
            dict(newest, priceCurrency='USD', transactionIdentificationCode='usd'),
            dict(newest, venueOfExecution='XEMA', transactionIdentificationCode='midpoint'),
            dict(newest, instrumentIdentificationCode='US0378331005'),
            dict(newest, publicationDateAndTime='2026-12-02T04:30:00Z', transactionIdentificationCode='late'),
        )
        self.assertEqual(parse_trades(payload, DAY, CUTOFF, {ISIN}),
                         {ISIN: {'price_eur': Decimal('120.5'), 'quoted_at': ROW['tradingDateAndTime']}})

    def test_latest_completed_file_uses_fixed_official_download_origin(self):
        index = json.dumps({
            'SourcePrefix': 'DETR-posttrade',
            'CurrentFiles': ['DETR-posttrade-daily-2026-12-02.json.gz',
                             '../DETR-posttrade-daily-2026-12-01.json.gz',
                             'DETR-posttrade-daily-2026-11-30.json.gz',
                             'DETR-posttrade-daily-2026-12-01.json.gz'],
        }).encode()
        with patch('pm_scraper.investment.xetra.read_url', side_effect=[index, trades(ROW)]) as read:
            self.assertIn(ISIN, fetch_references(CUTOFF, {ISIN}))
        self.assertEqual(read.call_args.args[0],
                         'https://mfs.deutsche-boerse.com/api/download/DETR-posttrade-daily-2026-12-01.json.gz')

    def test_year_first_index_filename_is_translated_for_the_download_endpoint(self):
        index = json.dumps({
            'SourcePrefix': 'DETR-posttrade',
            'CurrentFiles': ['DETR-posttrade-2026-daily-12-01.json.gz',
                             'DETR-posttrade-2026-daily-13-01.json.gz',
                             'DETR-posttrade-daily-2026-11-30.json.gz'],
        }).encode()
        with patch('pm_scraper.investment.xetra.read_url', side_effect=[index, trades(ROW)]) as read:
            self.assertIn(ISIN, fetch_references(CUTOFF, {ISIN}))
        self.assertEqual(read.call_args.args[0],
                         'https://mfs.deutsche-boerse.com/api/download/DETR-posttrade-daily-2026-12-01.json.gz')

    def test_exact_segment_keeps_other_venues_and_cancellations_out_of_session_bars(self):
        earlier = dict(ROW, venueOfExecution='XETB', price='99',
                       tradingDateAndTime='2026-12-01T08:00:00Z',
                       publicationDateAndTime='2026-12-01T08:00:00Z')
        cancelled_elsewhere = dict(ROW, venueOfExecution='XETB', flags='CANC')
        rows = parse_trades(trades(earlier, ROW, cancelled_elsewhere, ROW), DAY, CUTOFF, {ISIN},
                            session_bars=True, segments={ISIN: 'XETA'})
        self.assertEqual(rows[ISIN]['open_price_eur'], Decimal('120.5'))
        self.assertEqual(rows[ISIN]['venue'], 'XETA')
        self.assertEqual(rows[ISIN]['opening_volume'], 10)

    def test_disagreeing_trades_at_same_open_timestamp_are_unresolved(self):
        same_open = dict(ROW, price='105', transactionIdentificationCode='other')
        rows = parse_trades(trades(ROW, same_open), DAY, CUTOFF, {ISIN},
                            session_bars=True, segments={ISIN: 'XETA'})
        self.assertNotIn(ISIN, rows)
