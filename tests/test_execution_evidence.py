from datetime import datetime, timedelta, timezone
from decimal import Decimal
import gzip
import copy
import json
import unittest
from unittest.mock import patch

from pm_scraper.investment.calendar import last_sessions, session_bounds
from pm_scraper.investment.execution_evidence import book_file, decision_order_terms, direct_routing_fees, parse_books
from pm_scraper.investment.transport import read_url

MINUTE = datetime(2026, 12, 1, 16, 29, tzinfo=timezone.utc)
ISIN = 'DE0007164600'
BOOK = dict(instrumentIdentificationCode=ISIN, venue='XETA', priceCurrency='EUR',
            priceNotation='MONE', tradingSystem='CLOB', tradingSystemPhase='COTR',
            publicationDateAndTime=MINUTE.isoformat(),
            side={'BUYI': [{'price': '98', 'quantity': '20'}, {'price': '99', 'quantity': '5'}],
                  'SELL': [{'price': '102', 'quantity': '10'}, {'price': '101', 'quantity': '3'}]})
FEE = b'''<h3>Germany</h3><div><table>
<tr><th>Monthly Trade Value (EUR)</th><th>Fixed - Direct Routing6</th><th>Fixed - Direct Routing (SWB)6</th></tr>
<tr><td>Limit</td><td>0.10% of Trade Value</td><td>0.12% of Trade Value</td></tr>
<tr><td>Minimum per order (shares)</td><td>EUR 4.00</td><td>EUR 6.00</td></tr>
<tr><td>Maximum per order (shares)</td><td>None</td><td>None</td></tr>
<tr><td>Third Party Fees2</td><td>None</td><td>None</td></tr></table></div>'''


class ExecutionEvidenceTests(unittest.TestCase):
    def test_select_latest_regular_order_book_before_close(self):
        names = ['DETR-pretrade-2026-12-01T16_29.json.gz', 'DETR-pretrade-2026-12-01T21_59.json.gz',
                 'DETR-pretrade-2026-12-02T16_29.json.gz']
        index = {'SourcePrefix': 'DETR-pretrade', 'CurrentFiles': names}
        self.assertEqual(book_file(index, MINUTE.date(), MINUTE + timedelta(minutes=1)), (MINUTE, names[0]))

    def test_spread_uses_best_prices_and_excludes_wrong_segment_or_future_book(self):
        def read(*rows):
            payload = gzip.compress('\n'.join(map(json.dumps, rows)).encode())
            return parse_books(payload, MINUTE, MINUTE + timedelta(minutes=16), {ISIN: 'XETA'})
        row = read(BOOK)[ISIN]
        self.assertEqual(row['half_spread'], Decimal('.01'))
        self.assertEqual(row['bid_quantity'], Decimal(5))
        self.assertEqual(row['ask_quantity'], Decimal(3))
        self.assertEqual(read(BOOK, dict(BOOK, venue='XETB')), {ISIN: row})
        self.assertFalse(read(dict(BOOK, venue='XETB')))
        self.assertFalse(read(dict(BOOK, publicationDateAndTime=(MINUTE + timedelta(minutes=2)).isoformat())))

    def test_streams_gzip_members_and_ignores_unfinished_records(self):
        other = 'DE0005557508'
        encoded = json.dumps(BOOK).encode() + b'\n'
        first = gzip.compress(encoded)
        later = gzip.compress(json.dumps(dict(BOOK, instrumentIdentificationCode=other)).encode() + b'\n')
        cutoff = MINUTE + timedelta(minutes=16)
        segments = {ISIN: 'XETA', other: 'XETA'}
        self.assertEqual(set(parse_books(first + later, MINUTE, cutoff, segments)), {ISIN, other})
        self.assertEqual(set(parse_books(first + later[:20], MINUTE, cutoff, segments)), {ISIN})
        covered = parse_books(first + later, MINUTE, cutoff, segments, uncompressed_limit=len(encoded))
        self.assertEqual(set(covered), {ISIN})

    def test_commission_uses_direct_routing_column_and_does_not_assume_additional_fees(self):
        terms = direct_routing_fees(FEE)
        self.assertEqual(Decimal(terms['commission']), Decimal('.001'))
        self.assertEqual(terms['minimum_eur'], '4.00')
        with self.assertRaisesRegex(ValueError, 'Unsupported'):
            direct_routing_fees(FEE.replace(b'Third Party Fees2</td><td>None', b'Third Party Fees2</td><td>Other'))

    def test_https_prefix_retains_downloaded_bytes_when_the_next_read_times_out(self):
        with patch('pm_scraper.investment.transport.build_opener') as build:
            stream = build.return_value.open.return_value.__enter__.return_value
            stream.read1.side_effect = [b'data', TimeoutError()]
            prefix = read_url('https://example.test/books', hosts={'example.test'}, prefix=True, limit=8)
        self.assertEqual(prefix, b'data')
        self.assertEqual([call.args for call in stream.read1.call_args_list], [(8,), (4,)])

    def test_decision_cost_floor_uses_only_consecutive_openings_available_by_cutoff(self):
        cutoff = datetime(2026, 12, 3, 5, tzinfo=timezone.utc)
        days = last_sessions('XETR', cutoff.date() - timedelta(days=1), 5)
        snapshots = {}
        for day in days:
            opened, closed = session_bounds('XETR', day)
            quote = (opened + timedelta(minutes=4)).isoformat()
            snapshots[day] = {
                'recorded_at': closed.isoformat(), 'price_cutoff': closed.isoformat(),
                'listings': {ISIN: {'segment': 'XETA'}},
                'prices': {ISIN: {'open_price_eur': '100', 'venue': 'XETA', 'opened_at': opened.isoformat()}},
                'execution_evidence': {'order_book': {'opening': {'source': 'https://example.test/quote',
                                        'minute': quote, 'books': {ISIN: {
                                            'quoted_at': quote, 'venue': 'XETA', 'bid_eur': '99',
                                            'ask_eur': '103', 'bid_quantity': '9', 'ask_quantity': '5',
                                        }}}}},
            }
        buy = {'half_spread': '0', 'slippage': '0.015', 'transaction_tax': '.001', 'exchange_fee_eur': '0'}
        sell = {**buy, 'slippage': '0'}
        terms = {'available_at': cutoff.isoformat(), 'buy_costs': buy, 'sell_costs': sell}
        output = decision_order_terms(terms, snapshots, ISIN, cutoff)
        self.assertEqual(Decimal(output['buy_costs']['half_spread']), Decimal(4) / 202)
        self.assertEqual(Decimal(output['buy_costs']['slippage']), Decimal('.015'))
        self.assertEqual(Decimal(output['sell_costs']['slippage']), Decimal('.01'))
        self.assertEqual(output['sell_costs']['transaction_tax'], '.001')
        self.assertEqual(output['opening_cost_sessions'], [str(day) for day in days])
        too_late = copy.deepcopy(snapshots)
        too_late[days[-1]]['recorded_at'] = (cutoff + timedelta(seconds=1)).isoformat()
        with self.assertRaisesRegex(ValueError, 'after the decision cutoff'):
            decision_order_terms(terms, too_late, ISIN, cutoff)
        del snapshots[days[0]]
        with self.assertRaises(KeyError):
            decision_order_terms(terms, snapshots, ISIN, cutoff)
