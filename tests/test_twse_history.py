from datetime import date
from decimal import Decimal
import unittest

from pm_scraper.investment.twse_history import OddLotTrades, read_intraday_odd_lots


SESSION = date(2021, 1, 4)


class TWSEHistoryTests(unittest.TestCase):
    def setUp(self):
        self.report = {
            'stat': 'OK',
            'date': '20210104',
            'fields': ['Security Code', 'Trade Volume', 'Transaction', 'The first Price', 'The last Price'],
            'total': 2,
            'data': [['1234', '1,250', '23', '1,031.05', '1,031.15'], ['00012', '0', '0', '-', '-']],
        }

    def test_selects_odd_lot_prices_and_preserves_no_trade_rows(self):
        self.assertEqual(read_intraday_odd_lots(self.report, SESSION), {
            '1234': OddLotTrades(Decimal('1031.05'), Decimal('1031.15'), 1250, 23),
            '00012': None,
        })

    def test_rejects_latest_report_fallback_and_partial_response(self):
        for changes in ({'date': '20210105'}, {'total': 3}, {'stat': 'Unavailable'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                read_intraday_odd_lots(self.report | changes, SESSION)

    def test_rejects_regular_market_price_fields(self):
        self.report['fields'][3] = 'Opening Price'
        with self.assertRaises(ValueError):
            read_intraday_odd_lots(self.report, SESSION)

    def test_checks_report_footer_against_trade_rows(self):
        self.report['total'] = 3
        self.report['data'].append(['Total', '1,250', '23', '--', '--'])
        self.assertNotIn('Total', read_intraday_odd_lots(self.report, SESSION))
        self.report['data'][-1][2] = '22'
        with self.assertRaises(ValueError):
            read_intraday_odd_lots(self.report, SESSION)

    def test_rejects_duplicate_rows_and_missing_prices_for_trades(self):
        for bad_row in (['1234', '1', '1', '30.20', '30.20'], ['00012', '1', '1', '--', '--']):
            with self.subTest(row=bad_row), self.assertRaises(ValueError):
                read_intraday_odd_lots(self.report | {'data': [self.report['data'][0], bad_row]}, SESSION)
