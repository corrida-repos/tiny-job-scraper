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
