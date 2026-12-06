from datetime import datetime, timezone
import unittest

from pm_scraper.investment.sec_us_share import (
    confirms_listed_class, incorporated_share_exhibits, listed_common_share_title, prior_filing_indexes,
    prior_registration_documents,
    securities_exhibits,
    verifies_common_shares,
)


class SecShareTests(unittest.TestCase):
    def test_registration_lookup_excludes_future_and_non_registration_filings(self):
        body = {
            'form': ['S-3', '8-A12B', '8-K'],
            'acceptanceDateTime': ['2026-03-01T10:00:00Z', '2025-03-01T10:00:00Z', '2025-04-01T10:00:00Z'],
            'accessionNumber': ['0000012345-26-000001', '0000012345-25-000001', '0000012345-25-000002'],
            'primaryDocument': ['future.htm', 'registration.htm', 'update.htm'],
        }
        result, = prior_registration_documents('0000012345', datetime(2026, 2, 1, tzinfo=timezone.utc), body)
        self.assertTrue(result[1].endswith('/000001234525000001/registration.htm'))

    def test_incorporated_exhibit_is_limited_to_explicit_same_issuer_sec_links(self):
        prefix = 'https://www.sec.gov/Archives/edgar/data/12345'
        earlier = '/Archives/edgar/data/12345/000001234524000001/stock.htm'
        cover = f'''<a href="{earlier}">Description of Common Stock</a>
        <a href="{earlier}">Description of Common Stock</a>
        <a href="https://example.test{earlier}">Description of Common Stock</a>
        <a href="{earlier.replace('/12345/', '/54321/')}">Description of Common Stock</a>
        <a href="{earlier.replace('stock', 'debt')}">Indenture</a>'''.encode()
        self.assertEqual(list(incorporated_share_exhibits(
            cover, f'{prefix}/000001234525000001/report.htm', '0000012345',
        )), [f'https://www.sec.gov{earlier}'])

    def test_finds_stock_description_even_when_not_exhibit_4_1(self):
        index = b'''<table>
        <tr><td>2</td><td>DESCRIPTION OF CAPITAL STOCK</td>
          <td><a href="shares.htm">description</a></td><td>EX-4.9</td></tr>
        <tr><td>3</td><td>Supplemental indenture</td>
          <td><a href="debt.htm">indenture</a></td><td>EX-4.10</td></tr>
        </table>'''
        self.assertEqual(list(securities_exhibits(index, 'https://www.sec.gov/fixture')),
                         ['https://www.sec.gov/fixture/shares.htm'])

    def test_links_plain_common_class_to_exact_ticker_on_cover(self):
        cover = b'''<ix:nonnumeric name="dei:Security12bTitle" contextRef="c1">Common Stock</ix:nonnumeric>
        <ix:nonnumeric name="dei:TradingSymbol" contextRef="c1">FIXTURE</ix:nonnumeric>
        <ix:nonnumeric name="dei:SecurityExchangeName" contextRef="c1">The Nasdaq Stock Market LLC</ix:nonnumeric>
        <ix:nonnumeric name="dei:Security12bTitle" contextRef="c2">Senior notes</ix:nonnumeric>
        <ix:nonnumeric name="dei:TradingSymbol" contextRef="c2">NOTES</ix:nonnumeric>'''
        self.assertEqual(listed_common_share_title(cover, 'FIXTURE'), 'Common Stock')
        self.assertEqual(listed_common_share_title(cover, 'FIXTURE', 'XNAS'), 'Common Stock')
        self.assertIsNone(listed_common_share_title(cover, 'FIXTURE', 'XNYS'))
        self.assertIsNone(listed_common_share_title(cover, 'NOTES'))
        self.assertIsNone(listed_common_share_title(cover.replace(b'Senior notes', b'Class B common stock'), 'FIXTURE'))
        self.assertEqual(listed_common_share_title(cover.replace(b'>Common Stock', b'>Class A Common Stock'),
                                                  'FIXTURE'), 'Class A Common Stock')
        multi = cover.replace(b'>Common Stock', b'>Class A Common Stock').replace(b'Senior notes',
                                                                                b'Class B Common Stock')
        self.assertEqual(listed_common_share_title(multi, 'FIXTURE', 'XNAS'), 'Class A Common Stock')
        self.assertEqual(listed_common_share_title(multi, 'NOTES'), 'Class B Common Stock')

    def test_paid_clause_must_match_the_class_on_the_cover(self):
        exhibit = b'<p>The outstanding shares of Class A Common Stock are fully paid and nonassessable.</p>'
        self.assertTrue(confirms_listed_class(exhibit, 'Class A Common Stock'))
        self.assertFalse(confirms_listed_class(exhibit, 'Class B Common Stock'))
        self.assertFalse(confirms_listed_class(exhibit, 'Common Stock'))
        self.assertFalse(confirms_listed_class(exhibit.replace(b'Class A ', b''), 'Class A Common Stock'))

    def test_only_uses_filings_accepted_by_the_cutoff(self):
        body = {'cik': '12345', 'filings': {'recent': {
            'form': ['10-K', '10-K'], 'acceptanceDateTime': ['2026-03-01T10:00:00Z', '2025-03-01T10:00:00Z'],
            'accessionNumber': ['0000012345-26-000001', '0000012345-25-000001'],
        }}}
        cutoff = datetime(2026, 2, 1, tzinfo=timezone.utc)
        older, = prior_filing_indexes('0000012345', cutoff, body)
        self.assertIn('0000012345-25-000001-index.htm', older[2])

    def test_future_issue_language_does_not_confirm_existing_paid_shares(self):
        current = b'<p>FIXTURE. All outstanding shares of common stock are fully paid and nonassessable.</p>'
        future = b'<p>FIXTURE. Shares of common stock will be fully paid and nonassessable when issued.</p>'
        self.assertTrue(verifies_common_shares(current, 'FIXTURE'))
        self.assertFalse(verifies_common_shares(future, 'FIXTURE'))
        self.assertFalse(verifies_common_shares(current, 'OTHER'))
