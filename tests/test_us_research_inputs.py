from decimal import Decimal
import unittest

from pm_scraper.investment.us_research_inputs import read_closes, read_common_shares
from pm_scraper.investment.us_weekly_reversal import Close


class ResearchInputTests(unittest.TestCase):
    def test_turnover_uses_unadjusted_vwap_and_volume(self):
        body = b'{"results":[{"T":"FIXTURE","c":10.25,"v":100,"vw":10.10},{"T":"NO_VWAP","c":5,"v":1}]}'
        self.assertEqual(read_closes(body), {
            'FIXTURE': Close(Decimal('10.25'), Decimal(100), Decimal(1010)),
        })

    def test_only_unique_usd_listings_supply_identities(self):
        row = {'primary_exchange': 'XNYS', 'currency_name': 'usd'}
        alias = 'BBG000000001'
        unique = 'BBG000000002'
        inputs = [
            dict(row, ticker='A', share_class_figi=alias), dict(row, ticker='B', share_class_figi=alias),
            dict(row, ticker='C', share_class_figi=unique),
            dict(row, ticker='D', share_class_figi='BBG000000003', currency_name='CAD'),
            dict(row, ticker='E', share_class_figi=None),
        ]
        self.assertEqual(read_common_shares(inputs), {'C': unique})
